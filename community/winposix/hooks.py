"""What is put right in other modules, each at the moment it is imported: a process that never starts a child never
loads the part that starts children. Also the names in `os`, which is there before us."""
import os
import sys

from . import Lazy, Over

_HERE = os.path.dirname(os.path.abspath(__file__))
procs, sigs = Lazy("procs"), Lazy("sigs")


# ---- modules Windows does not have. termios and pty are given to the app's terminal alone: other libraries take their
# presence as "this is POSIX" and then open /dev/tty (getpass) or change a terminal's mode.
_MODULES = {"fcntl", "pwd", "grp", "resource"}
_TERMINAL_ONLY = ("termios", "pty")


def _load(name):
    import importlib.util
    spec = importlib.util.spec_from_file_location(name, os.path.join(_HERE, "modules", name + ".py"))
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


# ---- after a module's own code has run

real = {}                                 # what procs.py and sigs.py call in the end


def _subprocess(module):
    """Popen, by thin functions: much is imported with subprocess in it that never starts a program."""
    popen = module.Popen
    real.update(init=popen.__init__, poll=popen._internal_poll, wait=popen._wait)

    def __init__(self, *a, **k):                               # noqa: N807
        procs.init(self, *a, **k)

    def _internal_poll(self, *a, **k):
        return procs.poll(self, *a, **k)

    def _wait(self, timeout):
        return procs.wait(self, timeout)
    popen.__init__, popen._internal_poll, popen._wait = __init__, _internal_poll, _wait


# the numbers Windows does not have (sigs.py)
SIGNALS = {"SIGHUP": 1, "SIGQUIT": 3, "SIGKILL": 9, "SIGUSR1": 10, "SIGUSR2": 12, "SIGPIPE": 13, "SIGALRM": 14,
           "SIGCHLD": 17, "SIGCONT": 18, "SIGWINCH": 28}


def _signal(module):
    real.update(signal=module.signal, getsignal=module.getsignal, raise_signal=module.raise_signal)
    for name, n in SIGNALS.items():
        setattr(module, name, n)
    module.ITIMER_REAL = 0
    module.signal = lambda n, handler: sigs.set_handler(n, handler)
    module.getsignal = lambda n: sigs.get_handler(n)
    module.raise_signal = lambda n: sigs.raise_signal(n)
    module.siginterrupt = lambda n, flag: None              # (a handler here never cuts a system call short)
    module.alarm = lambda seconds: sigs.alarm(seconds)
    module.setitimer = lambda which, seconds, interval=0.0: sigs.setitimer(which, seconds, interval)


def _shutil(module):
    from . import files
    files.patch_shutil(module)


def _socket(module):
    """SO_REUSEADDR means something else on Windows: a second program may take a port that is in use. What Linux does
    with it (a port just freed can be used again) is what Windows does without it."""
    real = module.socket.setsockopt

    def setsockopt(self, level, option, *value):
        if level == module.SOL_SOCKET and option == module.SO_REUSEADDR and self.type == module.SOCK_STREAM:
            return None
        return real(self, level, option, *value)
    module.socket.setsockopt = setsockopt


def _ssl(module):
    """Windows adds a root certificate only when one of its own programs first needs it, so Python may miss the one of a mail
    server. The list that comes with the app is added to what Windows has."""
    real_load = module.SSLContext.load_default_certs

    def load_default_certs(self, purpose=module.Purpose.SERVER_AUTH):
        real_load(self, purpose)
        if purpose is module.Purpose.SERVER_AUTH:
            try:
                import certifi
                self.load_verify_locations(cafile=certifi.where())
            except (ImportError, OSError):
                pass
    module.SSLContext.load_default_certs = load_default_certs


def _sqlite(module):
    """SQLite opens the file itself, so /tmp/x.db and a long path are translated here."""
    from .files import fix, new
    real = module.connect

    def connect(database, *a, **k):
        if isinstance(database, str) and database.startswith((":memory:", "file:")):
            return real(database, *a, **k)
        return real(new(fix(database)), *a, **k)
    module.connect = connect


def _parquet(module):
    """pyarrow opens a path itself and lets nobody replace the file meanwhile. Opened by Python (files.py) a robot can
    replace a table while a page reads it, as on Linux."""
    real = module.ParquetFile.__init__

    def __init__(self, source, *a, **k):                       # noqa: N807
        if isinstance(source, (str, os.PathLike)) and not k.get("filesystem") and os.path.isfile(source):
            source = open(source, "rb")                        # closed with the reader: pyarrow holds the last reference
        real(self, source, *a, **k)
    module.ParquetFile.__init__ = __init__


def _codex_runner(module):
    """The page shows the command a robot ran, not the shell around it. And the robot hears which shell it has: WAIT_RULE is
    the part of its instructions that every robot on Codex gets, and no other."""
    from . import pwsh
    real = module._strip_shell
    module._strip_shell = lambda cmd: pwsh.inner(cmd) or real(cmd)
    module.WAIT_RULE += " " + pwsh.RULE


def _bot_codex(module):
    """HyperC Bot has instructions of its own."""
    from . import pwsh
    module.DEVELOPER_INSTRUCTIONS += " " + pwsh.RULE


def _senior(module):
    """So has the senior robot: the common part while it fixes, its own while it reviews."""
    from . import pwsh
    module.REVIEW_DEVELOPER += " " + pwsh.RULE
    module.codex_runner = Over(module.codex_runner,
                               DEVELOPER_INSTRUCTIONS=module.codex_runner.DEVELOPER_INSTRUCTIONS + " " + pwsh.RULE)


def _dsh_runner(module):
    """DSH gets its bash tool, and a bash that reads DSH's quoting (dsh/, native/launcher.c)."""
    folder, spawn = os.path.join(_HERE, "dsh"), module.codex_runner.spawn

    def with_bash(run, launch, cmd, *a, **k):
        from . import shell
        launch.env["PATH"] = ";".join([folder.replace("/", "\\"), *shell.tool_dirs(), os.environ.get("PATH", "")])
        at = cmd.index("--patch") + 2                          # (after the app's own: the last one wins)
        return spawn(run, launch, [*cmd[:at], "--patch", folder + "/bash.yml", *cmd[at:]], *a, **k)
    module.codex_runner = Over(module.codex_runner, spawn=with_bash)


def _terminal(module):
    from . import term
    term.patch(module)


_AFTER = {"subprocess": _subprocess, "signal": _signal, "shutil": _shutil, "socket": _socket, "ssl": _ssl, "sqlite3.dbapi2": _sqlite,
          "pyarrow.parquet.core": _parquet, "bizbuilder.codex_runner": _codex_runner, "bizbuilder.dsh_runner": _dsh_runner,
          "bizbuilder.terminal": _terminal, "bizbuilder.bot.codex": _bot_codex, "bizbuilder.senior": _senior}


class _Finder:
    """First in sys.meta_path. It answers for the names above only; everything else goes on to Python's own finders."""

    @staticmethod
    def find_spec(name, path=None, target=None):
        if name in _MODULES:
            import importlib.util
            return importlib.util.spec_from_file_location(name, os.path.join(_HERE, "modules", name + ".py"))
        then = _AFTER.get(name)
        if then is None:
            return None
        import importlib.machinery
        spec = importlib.machinery.PathFinder.find_spec(name, path)
        if spec is None or spec.loader is None:
            return spec
        run = spec.loader.exec_module

        def exec_module(module):
            lent = [n for n in _TERMINAL_ONLY if name == "bizbuilder.terminal" and n not in sys.modules]
            for n in lent:
                sys.modules[n] = _load(n)
            try:
                run(module)
            finally:
                for n in lent:
                    sys.modules.pop(n, None)
            then(module)
        spec.loader.exec_module = exec_module
        return spec


def _os():
    """os's process functions. Thin: the first call imports what does the work."""
    os.kill = lambda pid, sig: sigs.kill(pid, sig)
    os.killpg = lambda pgid, sig: procs.killpg(pgid, sig)
    os.getpgid = lambda pid: procs.getpgid(pid)
    os.getpgrp = lambda: procs.getpgid(0)
    os.wait4 = lambda pid, options: procs.wait4(pid, options)
    os.waitstatus_to_exitcode = lambda status: procs.exitcode(status)
    os.WNOHANG = 1
    os.nice = lambda n: procs.nice(n)
    os.system = lambda command: procs.system(command)
    os.execvp = lambda file, args: procs.execvp(file, args)
    # every file on Windows says it belongs to user 0, and the app compares a file's owner with its own user. Never 0 as
    # the effective user: some programs refuse to run as root
    os.getuid = os.getgid = os.getegid = lambda: 0
    os.geteuid = lambda: 1000
    os.sched_getaffinity = lambda pid=0: set(range(os.cpu_count() or 1))
    os.sysconf = lambda name: {"SC_CLK_TCK": 100, "SC_PAGE_SIZE": 4096, "SC_PAGESIZE": 4096,
                               "SC_NPROCESSORS_ONLN": os.cpu_count() or 1}[name]


def _time():
    """`%-d` (no leading zero) is `%#d` on Windows."""
    import time
    real = time.strftime

    def strftime(fmt, *a):
        if "%-" in fmt:
            fmt = fmt.replace("%%", "\0").replace("%-", "%#").replace("\0", "%%")
        return real(fmt, *a)
    time.strftime = strftime


def _script_operand():
    """`python3 /tmp/x.py`: python.exe opens its script itself, before anything here could translate the name. A path hook
    that knows this one name gives it the real file."""
    from . import files
    argv = getattr(sys, "orig_argv", None) or []
    i = 1
    while i < len(argv) and argv[i][:1] == "-":
        if argv[i] in ("-c", "-m", "-"):
            return
        i += 2 if argv[i] in ("-X", "-W", "--check-hash-based-pycs") else 1
    if i >= len(argv) or argv[i][:1] != "/":
        return
    named, real = argv[i], files.fix(argv[i])
    if real == named or not os.path.isfile(real):
        return

    class Script:
        @staticmethod
        def find_spec(name, target=None):
            if name != "__main__":
                return None
            import importlib.util
            sys.path[0] = os.path.dirname(real)
            return importlib.util.spec_from_file_location("__main__", real)

    def hook(entry):
        if entry.replace("\\", "/") != named and entry[1:].replace("\\", "/") != ":" + named:      # /tmp/x.py, C:\tmp\x.py
            raise ImportError
        return Script
    sys.path_hooks.insert(0, hook)


def _leader():
    """The app itself: whatever ends it, also a kill, ends all it started (procs.lead). Its children are not leaders: what
    a robot's helper leaves running goes on until the app ends."""
    argv = getattr(sys, "orig_argv", None) or []
    if any(argv[i:i + 2] == ["-m", "hcb_community"] for i in range(1, len(argv))) or \
            ("serve" in argv and any(argv[i:i + 2] == ["-m", "bizbuilder"] for i in range(1, len(argv)))):
        procs.lead()


def install():
    _os()
    _time()
    os.environ.setdefault("HCB_HEAP", "off")                 # bizbuilder/heap.py speaks to glibc
    sys.meta_path.insert(0, _Finder)
    for name, then in _AFTER.items():                        # imported before us (sitecustomize, PYTHONSTARTUP)
        if name in sys.modules:
            then(sys.modules[name])
    _script_operand()
    _leader()
