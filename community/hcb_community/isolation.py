"""Robots on a member's own computer: what they may see, and that none of them outlives the app (DESIGN.md section 8).

On a workspace a robot may do anything, because the container holds nothing else. Here the same user account holds the
member's life. Two measures, for robots and for the scripts robots write (collectors, monitors, process steps, the exit
service):

* the environment: an allowlist of the app's own variables plus what the app adds for the run (`clean_env`);
* on Linux, where bubblewrap works, a jail (`jail_argv`): the system read-only, an empty $HOME of their own, an own
  /tmp, and of the app's home only what a robot needs. The vault, its key, the database and the gateway's secret stay
  out. The network stays the computer's.

The jail has its own user namespace but not its own process ids. `hcb ram run` tells the app the pid of the command it
started, and the app measures and stops exactly that pid: with other numbers inside, it would stop somebody else's
process. The user namespace alone is what closes /proc/<pid>/root, cwd and environ of the processes outside.

This file is also the program each jail runs under (`--run`): it takes the place of the robot in the app's eyes, so
stopping it stops everything the robot started, also what moved to a session of its own. And it is the watcher that
ends the robots of an app that was killed (`--guard`). Run that way it is a plain script: standard library only, and no
import from this package at the top."""
from __future__ import annotations

import ctypes
import errno
import json
import os
import pathlib
import re
import select
import shutil
import signal
import subprocess
import sys
import time

LINUX = sys.platform.startswith("linux")
MAC = sys.platform == "darwin"
PS = "/bin/ps"
MARK = "HCB_COMMUNITY_RUN"             # in the environment of everything we start for a robot: "<app pid>:<app's home>"
GRACE_S = 4.0                          # SIGTERM, then SIGKILL after this (the app itself waits 5 s, then kills the group)
AFTER_S = 1.0                          # what a robot left behind when it was stopped gets this long

# ---------------------------------------------------------------------------------------------------------------------
# the environment
# ---------------------------------------------------------------------------------------------------------------------

KEEP = frozenset((
    "PATH", "HOME", "USER", "LOGNAME", "SHELL", "TERM", "COLORTERM", "LANG", "LANGUAGE", "TZ", "TMPDIR", "TMP", "TEMP",
    "HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "NO_PROXY", "http_proxy", "https_proxy", "all_proxy", "no_proxy",
    "SSL_CERT_FILE", "SSL_CERT_DIR", "REQUESTS_CA_BUNDLE", "CURL_CA_BUNDLE", "NODE_EXTRA_CA_CERTS",
    "PLAYWRIGHT_BROWSERS_PATH", "RIPGREP_CONFIG_PATH", "VIRTUAL_ENV", "PYTHONPATH", "PYTHONUTF8", "PYTHONUNBUFFERED",
    "PYTHONDONTWRITEBYTECODE", "PYTHONIOENCODING", "MALLOC_ARENA_MAX", "ARROW_DEFAULT_MEMORY_POOL", "OMP_NUM_THREADS",
    "OPENBLAS_NUM_THREADS", "MKL_NUM_THREADS", "DISABLE_AUTOUPDATER",
    # Windows programs do not start without these
    "SYSTEMROOT", "SYSTEMDRIVE", "WINDIR", "COMSPEC", "PATHEXT", "USERPROFILE", "HOMEDRIVE", "HOMEPATH", "APPDATA",
    "LOCALAPPDATA", "PROGRAMDATA", "PROGRAMFILES", "PROGRAMFILES(X86)", "PROGRAMW6432", "COMMONPROGRAMFILES",
    "NUMBER_OF_PROCESSORS", "PROCESSOR_ARCHITECTURE", "OS", "USERNAME", "USERDOMAIN", "COMPUTERNAME"))
KEEP_PREFIXES = ("LC_", "HCB_", "P34_")
# (the data gateway's address is a key: robots ask through `hcb datagw`, where the app counts and refuses)
NEVER = ("HCB_STOP_ON_STDIN_EOF", "HCB_COMMUNITY_RUNTIME", "P34_WS_DATAGW_URL")
SECRETISH = re.compile(r"(KEY|SECRET|TOKEN|PASSW|CREDENTIAL)", re.I)
WIN = sys.platform == "win32"


def _kept(name: str) -> bool:
    n = name.upper() if WIN else name                 # (Windows: names are the same in any case)
    if n in NEVER:
        return False
    return n in KEEP or n.startswith(KEEP_PREFIXES) and not SECRETISH.search(n)


def clean_env(env: dict[str, str], base: dict[str, str] | None = None) -> dict[str, str]:
    """`env` (what the app would start a robot with) without what it only inherited: a variable stays when the
    allowlist names it, or when the app set it for this run (it is not in the app's own environment, or differs)."""
    base = dict(os.environ) if base is None else base
    return {k: v for k, v in env.items() if _kept(k) or base.get(k) != v}


def marked(env: dict[str, str]) -> dict[str, str]:
    from . import shared
    return {**env, MARK: f"{os.getpid()}:{shared.home()}"}


# ---------------------------------------------------------------------------------------------------------------------
# the jail: what it shows
# ---------------------------------------------------------------------------------------------------------------------

# of the app's home, for robots: read and write (their conversations, their scratch folders, their reports) ...
HOME_RW = ("codex", "agents", "tmp", "reviews", "maintenance")
# ... and read only. Everything else there does not exist for them: vault.key, state.db, browser profiles, community/
HOME_RO = ("agent.token", "screenshots", "risk_calibration.json", "python3", "kits")
HIDE_DIRS = ("/tmp", "/var/tmp", "/run")
# What Linux itself keeps at the top of its folders. Any other folder there is somebody's own (/srv, /data, /mnt, a
# second disk), and is hidden.
SYSTEM = frozenset(("bin", "boot", "dev", "etc", "gnu", "lib", "lib32", "lib64", "libx32", "nix", "opt", "proc", "run", "sbin",
                    "snap", "sys", "tmp", "usr", "var"))
# sockets outside /run that hand out the whole computer to whoever may open them
HIDE_SOCKETS = ("/var/snap/lxd/common/lxd/unix.socket", "/var/lib/lxd/unix.socket", "/var/lib/incus/unix.socket",
                "/var/lib/incus/unix.socket.user")
CA_FILES = ("SSL_CERT_FILE", "SSL_CERT_DIR", "REQUESTS_CA_BUNDLE", "CURL_CA_BUNDLE", "NODE_EXTRA_CA_CERTS")


def user_home() -> pathlib.Path:
    return pathlib.Path(os.path.realpath(os.path.expanduser("~")))


def _homes() -> list[pathlib.Path]:
    """What is hidden for the members' sake: the folder all home folders are in, or this account's own one where it
    lies elsewhere. $HOME can be another folder than the account's: both are private."""
    out = {user_home()}
    try:
        import pwd
        out.add(_real(pwd.getpwuid(os.getuid()).pw_dir))
    except (ImportError, KeyError):
        pass
    tops = {h.parent if h.parent.name == "home" else h for h in out}
    return sorted((t for t in tops if len(t.parts) > 1 and t.is_dir()), key=lambda t: len(t.parts))


def _hidden() -> list[pathlib.Path]:
    """The folders that are covered, by their real names (/mnt can be a link to /var/mnt). A folder's kind is read from
    the list it is in, never from the disk behind it: a network disk that is gone would not answer."""
    out = [p for p in map(pathlib.Path, HIDE_DIRS) if p.is_dir() and not p.is_symlink()]
    with os.scandir("/") as top:
        for e in top:
            if e.name in SYSTEM or e.name == "lost+found" or e.name.endswith(".usr-is-merged"):
                continue
            if e.is_dir(follow_symlinks=False):
                out.append(pathlib.Path(e.path))
            elif e.is_symlink() and _real(e.path) != pathlib.Path("/") and _real(e.path).is_dir():
                out.append(_real(e.path))
    return list(dict.fromkeys(out))


def _under(p: pathlib.Path, tops) -> bool:
    return any(p == t or t in p.parents for t in tops)


def _real(p) -> pathlib.Path:
    return pathlib.Path(os.path.realpath(str(p)))


def _shows_too_much(p: pathlib.Path) -> bool:
    """`p` is the member's home, the app's home, or a folder that contains one: never shown to a robot."""
    from . import shared
    r = _real(p)
    return any(r == t or r in t.parents for t in (user_home(), *_homes(), _real(shared.home())))


def _codex() -> str | None:
    """The Codex the app starts (codex_runner.codex_bin), wherever it was installed."""
    from bizbuilder import codex_runner
    return shutil.which(codex_runner.codex_bin())


def _package(program: str) -> pathlib.Path:
    """What must be seen of a program: the folder of its package, where it keeps its own tools beside bin/. Else the file
    alone: ~/.local/bin holds more than this program, and ~/.codex holds the member's sign-in."""
    real = _real(program)
    top = real.parent.parent
    own = real.parent.name == "bin" and any((top / n).exists() for n in ("codex-resources", "codex-path", "package.json"))
    return top if own else real


def _program_dirs() -> list[pathlib.Path]:
    """Where the programs a robot runs live: this Python, the two packages, Codex, DSH, the browsers, the bundle."""
    import bizbuilder

    from . import env as envmod
    exe = pathlib.Path(sys.executable)
    out = [pathlib.Path(sys.prefix), pathlib.Path(sys.base_prefix), exe.parent, pathlib.Path(bizbuilder.__file__).parent,
           pathlib.Path(__file__).parent]
    hop = exe
    for _ in range(8):                                # a virtual environment's python is a chain of links
        out.append(hop.parent)
        if not hop.is_symlink():
            break
        hop = pathlib.Path(os.path.normpath(hop.parent / os.readlink(hop)))
        if hop.parent.name == "bin":
            out.append(hop.parent.parent)             # its lib/ is beside bin/
    root = envmod.runtime_root()
    if root is not None:
        out.append(root)
    codex = _codex()
    if codex:
        out += [pathlib.Path(codex), _package(codex)]
    for var in ("HCB_DSH_BIN", "HCB_CLAUDE_BIN"):
        named = (os.environ.get(var) or "").strip()
        found = named if os.path.isabs(named) else shutil.which(named) if named else None
        if found:
            out += [pathlib.Path(found).parent, _real(found).parent]
    if os.environ.get("PLAYWRIGHT_BROWSERS_PATH"):
        out.append(pathlib.Path(os.environ["PLAYWRIGHT_BROWSERS_PATH"]))
    out += [pathlib.Path(os.environ[v]) for v in CA_FILES if os.environ.get(v)]
    return out


def _business_folders() -> list[pathlib.Path]:
    """The businesses' folder, and the folders of businesses that live elsewhere."""
    from bizbuilder import config, db
    out = [pathlib.Path(config.WORKDIR)]
    try:
        out += [pathlib.Path(r["folder"]) for r in db.q("SELECT folder FROM businesses") if r["folder"]]
    except Exception:  # noqa: BLE001 - no database yet: the folder of all of them is enough
        pass
    return out


def _own_dir(name: str) -> pathlib.Path:
    from . import shared
    p = shared.base() / name
    p.mkdir(mode=0o700, exist_ok=True)
    return p


UNSEEN = "{name} is in {folder}, and robots cannot see that folder. Install it for all users of this computer, for " \
         "example in /usr/local/bin."


def jail_argv(cmd: list[str], *, bwrap: str, also: tuple = ()) -> list[str]:
    """The bubblewrap command line that runs `cmd` in its caller's folder. Later mounts win, so: the system read-only,
    then what is covered, then what is shown again (`also`: folders to write in, for this command only). OSError when the
    program itself would be hidden."""
    from . import shared
    home, mine = user_home(), _real(shared.home())
    for name in HOME_RW:
        (mine / name).mkdir(mode=0o700, exist_ok=True)
    tmp = _own_dir("robot-tmp")
    argv = [bwrap, "--unshare-user", "--unshare-ipc", "--ro-bind", "/", "/", "--dev", "/dev", "--proc", "/proc"]
    covered = []
    homes = _homes()
    for p in _hidden():
        if p not in homes:
            argv += ["--bind", str(tmp), str(p)] if str(p) in ("/tmp", "/var/tmp") else ["--tmpfs", str(p)]
            covered.append(p)
    for s in HIDE_SOCKETS:
        if os.path.exists(s):
            argv += ["--ro-bind", "/dev/null", s]
    for p in homes:
        if p != home:
            argv += ["--tmpfs", str(p)]
            covered.append(p)
    argv += ["--bind", str(_own_dir("robot-home")), str(home), "--tmpfs", str(mine)]
    covered += [home, mine]
    shown: dict[str, bool] = {}                       # path -> writable
    # names are looked up through a file that often lives in /run (or, on WSL, in /mnt)
    resolv = _real("/etc/resolv.conf")
    if resolv.is_file() and _under(resolv, covered):
        shown[str(resolv.parent if resolv.parent.name in ("resolve", "NetworkManager", "resolvconf") else resolv)] = False
    by_link = []                                      # names that lead to a folder through a link
    for p in _program_dirs():
        r = _real(p)
        if not r.exists() or _shows_too_much(r):
            continue
        if _under(r, covered):
            shown.setdefault(str(r), False)
        if p != r and _under(p, covered):
            by_link.append((p, False))
    for name in HOME_RO:
        if (mine / name).exists():
            shown[str(mine / name)] = False
    for name in HOME_RW:
        shown[str(mine / name)] = True
    for p in _business_folders():
        if p.is_dir() and not _shows_too_much(p):
            shown[str(_real(p))] = True
            if p != _real(p) and _under(p, covered):
                by_link.append((p, True))
    for p in also:
        if not _shows_too_much(p):
            shown[str(_real(p))] = True
    order = sorted(shown.items(), key=lambda kv: (len(pathlib.Path(kv[0]).parts), kv[0]))
    for path, rw in order:
        argv += ["--bind" if rw else "--ro-bind", path, path]
    from bizbuilder import runtimes
    if cmd[0] != runtimes.claude_binary():            # Claude Code's folder holds the member's sign-in: for itself alone.
        claude = _real(runtimes.CLAUDE_DIR)           # (made here, so that a later sign-in is hidden from this robot too)
        claude.mkdir(mode=0o700, parents=True, exist_ok=True)
        argv += ["--tmpfs", str(claude)]
    # The link itself is gone with what was covered, unless it lies in a folder shown again: the folder it leads to is
    # shown under the link's name as well.
    tops = [pathlib.Path(path) for path in shown]
    for p, rw in sorted(set(by_link), key=lambda x: (len(x[0].parts), x[0])):
        if not _under(p, tops):
            argv += ["--bind" if rw else "--ro-bind", str(_real(p)), str(p)]
            tops.append(p)
    exe = pathlib.Path(cmd[0])
    if exe.is_absolute() and not _under(exe, tops) and (_under(exe, covered) or _under(_real(exe), covered)
                                                        and not _under(_real(exe), tops)):
        raise FileNotFoundError(UNSEEN.format(name=exe.name, folder=_real(exe).parent))
    for at in [i + 1 for i, a in enumerate(argv) if a == "--tmpfs"]:       # a write to a hidden place fails, instead of
        argv += ["--remount-ro", argv[at]]                                 # getting lost (and of filling the memory)
    return [*argv, "--", sys.executable, "-I", "-S", os.path.abspath(__file__), "--scoped", "--", *cmd]


# ---------------------------------------------------------------------------------------------------------------------
# does the jail work here?
# ---------------------------------------------------------------------------------------------------------------------

WORDS = {
    "jail": "Robots work in a closed space. They see your businesses' folder and the programs they need. The rest of "
            "your home folder is hidden from them. They can use your internet connection.",
    "missing": "Robots run with your user account, so they could read and change your own files. To separate them, "
               "install the package bubblewrap with your system's software manager and start the app again.",
    "refused": "Robots run with your user account, so they could read and change your own files. This Linux does not "
               "allow the app to separate them. If you keep private files here, run the app in a user account of its "
               "own.",
    "folder": "Robots run with your user account, so they could read and change your own files. The app cannot separate "
              "them, because the businesses' folder contains your whole home folder. Choose a folder inside it and "
              "start the app again.",
    "system": "Robots run with your user account, so they could read and change your own files. The app cannot separate "
              "them on this system. If you keep private files here, run the app in a user account of its own.",
}
_state: dict = {"mode": "none", "kind": "system", "bwrap": None, "detail": "not looked at yet"}

# Run inside the jail by the probe. Every line it cannot print "ok" for is a hole or a break.
PROBE = r"""
import os, socket, sys
canary, app_pid, home, work, tmp = sys.argv[1:6]
bad = []
if os.path.exists(canary): bad.append("a hidden file is visible")
for name in ("vault.key", "state.db", "community"):
    if os.path.lexists(os.path.join(home, name)): bad.append(name + " is visible")
def reach(p, how):
    try: how(p)
    except OSError: return
    bad.append(p + " can be reached")
proc = "/proc/%s/" % app_pid
reach(proc + "root", os.listdir)
reach(proc + "cwd", os.listdir)
reach(proc + "environ", lambda p: open(p, "rb").read(1))
reach(proc + "mem", lambda p: open(p, "rb"))
for n in range(8): reach(proc + "fd/%d" % n, os.stat)       # (the numbers can be listed; none can be opened)
for d in (work, os.path.join(home, "tmp"), os.path.expanduser("~"), "/tmp"):
    p = os.path.join(d, ".hcb-probe-%d" % os.getpid())
    try:
        open(p, "w").close(); os.unlink(p)
    except OSError as e: bad.append("cannot write in %s: %s" % (d, e))
if socket.gethostbyname("localhost") != "127.0.0.1": bad.append("localhost has no address")
print("; ".join(bad) or "ok")
"""


def _candidates() -> list[str]:
    """The bubblewrap programs to try: the one the app would take (the bundle's), then the system's. Some systems let
    only their own use user namespaces."""
    from bizbuilder import ugs
    first = ugs.bwrap_binary()
    if first is None and os.environ.get("HCB_UGS_BWRAP", "").strip().lower() in ("off", "none", "0"):
        return []
    out = [first, shutil.which("bwrap"), "/usr/bin/bwrap"]
    return list(dict.fromkeys(b for b in out if b and os.path.isfile(b) and os.access(b, os.X_OK)))


def probe() -> dict:
    """Look once, at the start: run a real process in the real jail and let it try. Keeps and returns the verdict."""
    from . import shared
    got: dict = {"mode": "none", "kind": "system", "bwrap": None, "detail": sys.platform}
    if LINUX:
        got = _probe_linux(shared)
    _state.clear()
    _state.update(got)
    return dict(got)


def _probe_linux(shared) -> dict:
    from bizbuilder import config
    if user_home() == pathlib.Path("/") or _shows_too_much(pathlib.Path(config.WORKDIR)):
        return {"mode": "none", "kind": "folder", "bwrap": None, "detail": "the home folder is inside the folders shown"}
    details, kind = [], "missing"
    canary = _own_dir("robot-home").parent / "canary"
    canary.write_text("a robot must not see this file\n", encoding="utf-8")
    for b in _candidates():
        kind = "refused"
        args = [str(canary), str(os.getpid()), str(_real(shared.home())), str(_real(config.WORKDIR)), "/tmp"]
        try:
            cmd = supervised(jail_argv([sys.executable, "-I", "-S", "-c", PROBE, *args], bwrap=b))
            r = subprocess.run(cmd, stdin=subprocess.DEVNULL, capture_output=True, text=True, errors="replace",
                               timeout=30, cwd=str(config.WORKDIR), start_new_session=True,
                               env=marked(clean_env(dict(os.environ))))
        except (OSError, subprocess.SubprocessError) as e:
            details.append(f"{b}: {type(e).__name__}: {e}")
            continue
        said = (r.stdout or "").strip()
        if r.returncode == 0 and said == "ok":
            return {"mode": "jail", "kind": "jail", "bwrap": b, "detail": ""}
        details.append(f"{b}: exit {r.returncode}: {(said or r.stderr or '').strip()[:400]}")
    return {"mode": "none", "kind": kind, "bwrap": None, "detail": "; ".join(details) or "no bwrap on this computer"}


def state() -> dict:
    """{mode: jail | none, words} for the page."""
    return {"mode": _state["mode"], "words": WORDS[_state["kind"]]}


def detail() -> str:
    """Why there is no jail, in the system's own words (for the log)."""
    return str(_state.get("detail") or "")


def jailed() -> bool:
    return _state["mode"] == "jail"


# ---------------------------------------------------------------------------------------------------------------------
# starting something in the jail
# ---------------------------------------------------------------------------------------------------------------------

def supervised(argv: list[str], grace: float = GRACE_S) -> list[str]:
    return [sys.executable, "-I", "-S", os.path.abspath(__file__), "--run", str(grace), "--", *argv]


def wrap(cmd: list[str], grace: float = GRACE_S) -> list[str]:
    """`cmd` as it is started for a robot: in the jail where there is one. A command that is a jail already (the
    Business chat, HyperC Bot, the service builder: the app builds a stricter one for them) stays as it is."""
    if not jailed() or not cmd:
        return list(cmd)
    if os.path.basename(str(cmd[0])) == "bwrap" or str(cmd[0]) == _state["bwrap"]:
        return list(cmd)
    if shutil.which(str(cmd[0])) is None:             # (Popen's own error then says what is missing)
        return list(cmd)
    return supervised(jail_argv(_by_real_name(cmd), bwrap=str(_state["bwrap"])), grace)


def _by_real_name(cmd: list[str]) -> list[str]:
    """Codex looks for its own tools beside the name it was started with: a link's name leads it astray."""
    out = [str(c) for c in cmd]
    if os.path.islink(out[0]) and out[0] == _codex():
        out[0] = str(_real(out[0]))
    return out


def tool(argv: list[str], folder: str | None = None, *, stays: bool = False) -> list[str]:
    """An agent's own program outside a robot's run: its version, its sign-in, its terminal. Robots can write where some
    of these programs live, so they run in the jail too. It ends with whoever waits for it, unless it `stays` (a
    terminal: its thread goes, and the app ends it by its process group). `folder`: an empty one of its own."""
    if not jailed():
        return list(argv)
    out = jail_argv(_by_real_name(argv), bwrap=str(_state["bwrap"]), also=(pathlib.Path(folder),) if folder else ())
    return out if stays else [out[0], "--die-with-parent", *out[1:]]


# ---------------------------------------------------------------------------------------------------------------------
# below: the program of its own (standard library only)
# ---------------------------------------------------------------------------------------------------------------------

def _stat(pid: int) -> tuple[int, int, str] | None:
    """(parent, process group, state) of a process, None when it is gone."""
    try:
        with open(f"/proc/{pid}/stat", "rb") as fh:
            f = fh.read().rpartition(b")")[2].split()
        return int(f[1]), int(f[2]), f[0].decode()
    except (OSError, ValueError, IndexError):
        return None


def _pids() -> list[int]:
    try:
        return [int(n) for n in os.listdir("/proc") if n.isdigit()]
    except OSError:
        return []


def _below(roots) -> dict[int, int]:
    """{pid: process group} of every live process below `roots`."""
    kids: dict[int, list[tuple[int, int]]] = {}
    for pid in _pids():
        st = _stat(pid)
        if st and st[2] not in ("Z", "X"):
            kids.setdefault(st[0], []).append((pid, st[1]))
    out: dict[int, int] = {}
    todo = list(roots)
    while todo:
        for pid, pg in kids.get(todo.pop(), ()):
            if pid not in out:
                out[pid] = pg
                todo.append(pid)
    return out


def _kill(pids, sig: int) -> None:
    for p in pids:
        try:
            os.kill(p, sig)
        except OSError:
            pass


def _started_with(it) -> set[int]:
    """The processes with a variable `it` says yes to in the environment they were started with, and all below them."""
    found = set()
    for pid in _pids():
        if pid == os.getpid():
            continue
        try:
            with open(f"/proc/{pid}/environ", "rb") as fh:
                env = fh.read().split(b"\0")
        except OSError:
            continue
        if any(it(e) for e in env):
            found.add(pid)
    return found | set(_below(found)) - {os.getpid()}


def strays(home: str, app_pid: int | None = None) -> set[int]:
    """What still runs for a robot of the app with this home (of that app process, when it is named)."""
    head, tail = f"{MARK}=".encode(), f":{home}".encode()
    if app_pid:
        return _started_with(lambda e: e == head + str(app_pid).encode() + tail)
    return _started_with(lambda e: e.startswith(head) and e.endswith(tail))


def sweep(home: str, app_pid: int | None = None, grace: float = 2.0) -> int:
    """End everything that still runs for the robots of the app with this home. How many there were."""
    if LINUX:
        return _end(lambda: strays(home, app_pid), grace)
    if not MAC:
        return 0
    # (the home may hold spaces, and one home may begin like another: the next variable or the end must follow)
    mark = re.compile(rf"(?:^|\s){MARK}={app_pid or '[0-9]+'}:{re.escape(home)}(?:\s+[^\s=]+=|\s*$)")
    return _end(lambda: _shown_with(mark), grace)


def end_run(run_id: str, grace: float = 2.0) -> int:
    """End what a stopped robot left running in sessions of its own. (On Windows a job holds all of it.)"""
    mark = f"HCB_RUN={run_id}"
    if LINUX:
        return _end(lambda: _started_with(lambda e: e == mark.encode()), grace)
    return _end(lambda: _shown_with(re.compile(rf"(?:^|\s){re.escape(mark)}(?:\s|$)")), grace) if MAC else 0


def _shown_with(mark: re.Pattern) -> set[int]:
    """On a Mac there is no /proc: `ps -E` shows the environment of this user's own programs after the command. macOS keeps
    that of its own programs (/bin/sleep) to itself, so whatever runs below a program that was found counts as well."""
    try:
        out = subprocess.run([PS, "-axwwE", "-o", "pid=,ppid=,command="], capture_output=True, timeout=10).stdout
    except (OSError, subprocess.SubprocessError):
        return set()
    rows = [line.split(None, 2) for line in out.decode("utf-8", "replace").splitlines()]
    rows = [(int(r[0]), int(r[1]), r[2]) for r in rows if len(r) == 3 and r[0].isdigit() and r[1].isdigit()]
    found = {pid for pid, _, said in rows if mark.search(said)} - {os.getpid()}
    more = found
    while more:
        more = {pid for pid, parent, _ in rows if parent in more} - found - {os.getpid()}
        found |= more
    return found


def _end(find, grace: float) -> int:
    """SIGTERM to all that `find` finds, then SIGKILL. How many there were."""
    seen: set[int] = set()
    end, sent = time.monotonic() + grace, False
    while True:
        now = find()
        seen |= now
        if not now:
            return len(seen)
        late = time.monotonic() > end
        if late or not sent:
            _kill(now, signal.SIGKILL if late else signal.SIGTERM)
            sent = True
        if time.monotonic() > end + 5:
            return len(seen)                          # (a process the kernel does not let go of)
        time.sleep(0.05)


def _prctl(op: int, value: int) -> bool:
    try:
        return ctypes.CDLL(None, use_errno=True).prctl(op, value, 0, 0, 0) == 0
    except (OSError, AttributeError):
        return False


def _scope() -> bool:
    """Landlock's scopes (Linux 6.12): no signal to a process outside the jail (the member's programs, the app, the
    one that stands in for this robot), no connection to an abstract socket made outside it (an X server's, a session
    bus's). Where the kernel has none, the jail is what it was."""
    try:
        libc = ctypes.CDLL(None, use_errno=True)
        create, restrict = 444, 446                   # the same numbers on every architecture we ship
        if libc.syscall(create, None, 0, 1) < 6:      # the version: scopes came with 6
            return False
        attr = (ctypes.c_uint64 * 3)(0, 0, 0b11)      # no file rules, no network rules; abstract sockets, signals
        fd = libc.syscall(create, ctypes.byref(attr), ctypes.sizeof(attr), 0)
        if fd < 0:
            return False
        try:
            return _prctl(38, 1) and libc.syscall(restrict, fd, 0) == 0      # PR_SET_NO_NEW_PRIVS first
        finally:
            os.close(fd)
    except (OSError, AttributeError, ValueError):
        return False


def _leave(status: int) -> None:
    """End the way the robot ended: the app reads a signal's exit differently from a code."""
    code = os.waitstatus_to_exitcode(status)
    if code in (128 + signal.SIGTERM, 128 + signal.SIGKILL):      # bubblewrap says a signal as 128 + its number
        code = 128 - code
    if code < 0:
        try:
            if -code not in (signal.SIGKILL, signal.SIGSTOP):
                signal.signal(-code, signal.SIG_DFL)
            os.kill(os.getpid(), -code)
            time.sleep(1)
        except (OSError, ValueError):
            pass
        code = 128 - code
    os._exit(code)


def _child_pid(fd: int) -> int | None:
    """The robot's pid from bubblewrap's --info-fd, None when bubblewrap could not make the jail."""
    data = b""
    while b"}" not in data:
        try:
            got = os.read(fd, 4096)
        except InterruptedError:
            continue
        if not got:
            return None
        data += got
    try:
        return int(json.loads(data)["child-pid"])
    except (ValueError, KeyError, TypeError):
        return None


def run(argv: list[str], grace: float) -> None:
    """Run bubblewrap's command line in this process's group and stand in for the robot. SIGTERM ends everything below
    this process within `grace`; SIGUSR1 (the app wakes the exit service with it) goes to the robot itself."""
    _prctl(36, 1)                                     # PR_SET_CHILD_SUBREAPER: whatever loses its parent becomes ours
    wake, wake_w = os.pipe()
    os.set_blocking(wake, False)
    os.set_blocking(wake_w, False)
    got: list[int] = []
    for s in (signal.SIGTERM, signal.SIGINT, signal.SIGHUP, signal.SIGUSR1, signal.SIGCHLD):
        signal.signal(s, lambda n, _f: got.append(n))
    signal.set_wakeup_fd(wake_w, warn_on_full_buffer=False)
    info, info_w = os.pipe()
    os.set_inheritable(info_w, True)
    try:
        jail = os.posix_spawn(argv[0], [argv[0], "--info-fd", str(info_w), *argv[1:]], os.environ, setsigdef=[
            signal.SIGPIPE, signal.SIGXFSZ, signal.SIGTERM, signal.SIGINT, signal.SIGHUP, signal.SIGUSR1])
    except OSError as e:
        print(f"the jail could not start: {e}", file=sys.stderr)
        os._exit(127)
    os.close(info_w)
    robot = _child_pid(info)
    os.close(info)
    ended: int | None = None                          # the robot's own exit status
    stop_at = kill_at = None
    while True:
        alone = False
        while True:
            try:
                pid, status = os.waitpid(-1, os.WNOHANG)
            except ChildProcessError:
                alone = True
                break
            if not pid:
                break
            if pid == robot:                          # (only when bubblewrap ended before it)
                ended = status
            elif pid == jail and (os.WIFEXITED(status) or robot is None):
                ended = status if ended is None else ended
        now = time.monotonic()
        while got:
            sig = got.pop(0)
            if sig == signal.SIGUSR1 and robot:
                _kill([robot], sig)
            elif sig in (signal.SIGTERM, signal.SIGINT, signal.SIGHUP) and stop_at is None:
                stop_at, kill_at = now, now + grace
        if ended is not None and stop_at is None:
            _leave(ended)                             # a normal end: what it left in the background goes on, as hosted
        if alone:
            _leave(ended if ended is not None else signal.SIGTERM)
        if stop_at is not None:
            if ended is not None:
                kill_at = min(kill_at, now + AFTER_S) if kill_at else now + AFTER_S
            left = _below([os.getpid()])
            if now >= kill_at:
                _kill(left, signal.SIGKILL)
                kill_at = now + 0.2
            elif now - stop_at >= 0.2:
                # our own group had the app's signal already; a second one would tell a robot to hurry
                mine = os.getpgid(0)
                late = now - stop_at >= 1.0
                _kill([p for p, pg in left.items() if (pg != mine or late) and p not in _told], signal.SIGTERM)
                _told.update(p for p, pg in left.items() if pg != mine or late)
        select.select([wake], [], [], 0.1 if stop_at is not None else 30)
        try:
            os.read(wake, 4096)
        except OSError as e:
            if e.errno not in (errno.EAGAIN, errno.EINTR):
                raise


_told: set[int] = set()


def guard(app_pid: int, home: str) -> None:
    """Wait until the app is gone, however it went, and end what it left running for robots."""
    for s in (signal.SIGTERM, signal.SIGINT, signal.SIGHUP):
        signal.signal(s, signal.SIG_IGN)              # a stop of the whole session reaches the app first; we end after it
    try:
        fd = os.pidfd_open(app_pid)
        if os.getppid() == app_pid:
            select.select([fd], [], [])
    except (OSError, AttributeError):
        while os.getppid() == app_pid:
            time.sleep(1)
    sweep(home, app_pid)


def start_guard() -> subprocess.Popen | None:
    from . import shared
    if not LINUX and not MAC:                         # (Windows closes the app's job, and with it all it started)
        return None
    try:
        return subprocess.Popen([sys.executable, "-I", "-S", os.path.abspath(__file__), "--guard", str(os.getpid()),
                                 str(shared.home())], stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                                stderr=subprocess.DEVNULL, start_new_session=True, cwd="/", env={"PATH": "/usr/bin:/bin"})
    except OSError:
        return None


if __name__ == "__main__":
    a = sys.argv[1:]
    if len(a) > 3 and a[0] == "--run" and a[2] == "--":
        run(a[3:], float(a[1]))
    elif len(a) > 2 and a[:2] == ["--scoped", "--"]:
        _scope()                                      # in the jail, then the robot takes this process's place
        try:
            os.execvp(a[2], a[2:])
        except OSError as e:
            sys.exit(f"{os.path.basename(a[2])} does not start in the robots' closed space: {e.strerror}.")
    elif len(a) == 3 and a[0] == "--guard":
        guard(int(a[1]), a[2])
    else:
        sys.exit("this file is started by the app")
