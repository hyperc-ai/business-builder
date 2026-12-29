"""Processes as POSIX sessions. `start_new_session=True` puts the child in a job object of its own (Local\\hcb-pg-<pid>)
before its first instruction, so killpg reaches exactly the child and all it started, from any process of the member.
The jobs of the app lie inside one job of the app itself (lead), which ends everything in it when the app is gone, also
when the app was killed."""
from __future__ import annotations

import os
import shutil
import subprocess
import sys
import threading
import time
import weakref

from . import shell as sh
from . import sigs, win
from .hooks import real

_tl = threading.local()
_lock = threading.Lock()
_jobs: dict[int, int] = {}               # group -> its job, kept while a process of the group lives
_procs: dict[int, "subprocess.Popen"] = {}
_NO_WINDOW, _SUSPENDED, _NEW_GROUP = 0x08000000, 0x4, 0x200
# what every Windows program needs: the app builds some environments from nothing
_NEEDED = ("SYSTEMROOT", "SYSTEMDRIVE", "WINDIR", "COMSPEC", "PATHEXT", "NUMBER_OF_PROCESSORS", "PROCESSOR_ARCHITECTURE",
           "USERPROFILE", "USERNAME", "APPDATA", "LOCALAPPDATA", "PROGRAMDATA", "TMP", "TEMP", "HCB_BASH", "HCB_HEAP")


def job_name(pgid: int) -> str:
    return f"Local\\hcb-pg-{pgid}"


# ---- the app itself

_mine = [None]


def lead() -> None:
    """This process is the app: it holds the only handle of a job it is in itself. However it ends, Windows closes the
    handle, and with it ends every process of the job. Called by hooks.py at the start, before there are children."""
    if _mine[0] is None:
        job = win.make_job(None)
        win.kill_on_close(job, True)
        if not win.AssignProcessToJobObject(job, win.GetCurrentProcess()):
            win.CloseHandle(job)
            raise win.error()
        _mine[0] = job
        os.environ["PATH"] = with_tools(os.environ.get("PATH", ""))


# ---- a child's environment

def child_env(env) -> dict[str, str]:
    given = os.environ if env is None else env
    out = {os.fsdecode(k): os.fsdecode(v) for k, v in given.items()}
    names = {k.upper(): k for k in out}
    for k in _NEEDED:
        if k not in names and os.environ.get(k):
            out[k] = os.environ[k]
    home = out.get("HOME")
    if home and home != os.environ.get("HOME"):            # a home of its own: Windows programs look at USERPROFILE
        out[names.get("USERPROFILE", "USERPROFILE")] = os.path.abspath(home).replace("/", "\\")
    if os.environ.get("TMP"):
        out[names.get("TMP", "TMP")] = os.environ["TMP"]   # /tmp is one folder for all (files.tmp_dir)
    at = names.get("PATH", "PATH")
    out[at] = with_tools(out.get(at, ""))
    if "PYTHONUTF8" not in names:
        out["PYTHONUTF8"] = "1"
    return out


def with_tools(path: str) -> str:
    """PATH with our Python and bash's programs in it, before everything else when they were missing. Our pwsh is always
    first: the app itself puts Python's folder in front, and another pwsh could lie there."""
    if ";" not in path and (path.startswith("/") or ":/" in path[2:]):
        root = os.environ.get("SYSTEMROOT", "C:\\Windows")     # written for POSIX ("/usr/local/bin:/usr/bin:/bin")
        path = f"{root}\\System32;{root}"
    key = lambda d: os.path.normcase(d.rstrip("/\\"))  # noqa: E731
    own, *tools = sh.tool_dirs()
    dirs = [d for d in path.split(";") if d and key(d) != key(own)]
    have = {key(d) for d in dirs}
    return ";".join([own, *[d for d in tools if key(d) not in have], *dirs])


# ---- Popen

class _Api:
    """subprocess's `_winapi`. A child of a new session is made suspended, put in its job, and only then runs."""

    def __init__(self, real):
        self._real = real

    def __getattr__(self, name):
        value = getattr(self._real, name)
        setattr(self, name, value)
        return value

    def CreateProcess(self, exe, args, pa, ta, inherit, flags, env, cwd, startup):     # noqa: N802
        make = self._real.CreateProcess
        if not getattr(_tl, "session", False):
            return make(exe, args, pa, ta, inherit, flags, env, cwd, startup)
        got, _tl.job = in_own_job(lambda: make(exe, args, pa, ta, inherit, flags | _SUSPENDED, env, cwd, startup))
        return got


def in_own_job(make):
    """(what `make()` gave, the job). `make` starts a program suspended: (process, thread, pid, ...). Windows may give it the
    number of a group whose first program has ended while others of it still run. Linux never does, and stopping one group
    would stop the other. So such a program is thrown away before it has run, and started again under another number."""
    refused = []
    try:
        while True:
            got = make()
            try:
                job = _own_job(int(got[0]), got[2])
            except FileExistsError:
                win.TerminateProcess(int(got[0]), 1)
                refused += got[:2]                         # its number is taken for as long as we hold it
                continue
            except BaseException:
                win.ResumeThread(int(got[1]))
                raise
            win.ResumeThread(int(got[1]))
            return got, job
    finally:
        for h in refused:
            win.CloseHandle(int(h))


def _own_job(process: int, pid: int):
    """A job for a new session's first process, which is still suspended. None when Windows refuses. The process gets a
    handle of it too: the job's name is there for as long as somebody holds one, and the group must be found also when
    the program that started it has ended."""
    job = win.make_job(job_name(pid))
    if not win.AssignProcessToJobObject(job, process):
        win.CloseHandle(job)
        return None
    win.DuplicateHandle(win.GetCurrentProcess(), job, process, None, 0, False, 2)       # 2: the same rights
    return job


def _forget() -> None:
    """Close the jobs nobody is in any more. (Under _lock.)"""
    for g in [g for g, j in _jobs.items() if win.job_active(j) == 0]:
        win.CloseHandle(_jobs.pop(g))
        p = _procs.get(g)
        if p is not None and p.returncode is not None:
            _procs.pop(g)


def _feed(stream, data: bytes) -> None:
    try:
        stream.write(data)
        stream.close()
    except OSError:
        pass


_init, _poll, _wait = real["init"], real["poll"], real["wait"]
subprocess._winapi = _Api(subprocess._winapi)
_console = [None]


def init(self, args, bufsize=-1, executable=None, stdin=None, stdout=None, stderr=None, preexec_fn=None, close_fds=True,
         shell=False, cwd=None, env=None, universal_newlines=None, startupinfo=None, creationflags=0, restore_signals=True,
         start_new_session=False, pass_fds=(), *, user=None, group=None, extra_groups=None, encoding=None, errors=None,
         text=None, umask=-1, pipesize=-1, process_group=None):
    argv = sh.argv(args, shell)
    if executable is not None:
        argv[0] = os.fsdecode(executable)
    env = child_env(env)
    if "/" not in argv[0] and "\\" not in argv[0]:           # looked up on the child's PATH, as execvp does
        hit = shutil.which(argv[0], path=next(v for k, v in env.items() if k.upper() == "PATH"))
        if hit is None:
            raise FileNotFoundError(2, "No such file or directory", argv[0])
        argv = sh.argv([hit, *argv[1:]], False)
    if (text or universal_newlines) and not encoding:
        encoding = "utf-8"
    if stdin is None and _mine[0] is not None:
        # the app reads its own stdin (HCB_STOP_ON_STDIN_EOF). A child that got the same pipe would hang at its start:
        # Windows makes it wait until the app's read returns
        stdin = subprocess.DEVNULL
    if stdin is stdout is stderr is None:
        # subprocess names no handle then, and Windows gives a program without a console none: its output would be lost
        stdout = _fd(1)
    fed = None
    exe, line = sh.command_line(argv, env)
    if len(line) > 32700:
        if "exec" in argv[1:3] and stdin in (None, subprocess.DEVNULL):
            # `codex exec ... <prompt>`: Codex reads the prompt from stdin when it is "-"
            fed, argv, stdin = argv[-1].encode("utf-8", "replace"), [*argv[:-1], "-"], subprocess.PIPE
            exe, line = sh.command_line(argv, env)
        else:
            raise OSError(7, "Argument list too long", argv[0])
    session = start_new_session or process_group == 0
    if session:
        creationflags |= _NEW_GROUP
    if _console[0] is None:
        _console[0] = win.has_console()
    if not _console[0] and not creationflags & 0x18:       # no console of our own to share: never open a black window
        creationflags |= _NO_WINDOW
    _tl.session, _tl.job = session, None
    try:
        _init(self, line, bufsize, exe, stdin, stdout, stderr, preexec_fn, close_fds, False,
              os.fspath(_cwd(cwd)) if cwd is not None else None, env, universal_newlines, startupinfo, creationflags,
              restore_signals, False, pass_fds, user=user, group=group, extra_groups=extra_groups, encoding=encoding,
              errors=errors, text=text, umask=umask, pipesize=pipesize)
        job = _tl.job
    finally:
        _tl.session, _tl.job = False, None
    self.args = args
    if session:
        with _lock:
            _forget()
            _procs[self.pid] = self
            if job is not None:
                _jobs[self.pid] = job
    else:
        _loose[self.pid] = self
    if fed is not None:
        threading.Thread(target=_feed, args=(self.stdin, fed), daemon=True, name="winposix-prompt").start()


def _fd(n: int):
    try:
        os.fstat(n)
        return n
    except OSError:
        return None


def system(command) -> int:
    """os.system: bash, and what wait() gives on Linux (the exit code times 256)."""
    code = subprocess.call(command, shell=True)
    return code << 8 if code >= 0 else -code


def _cwd(cwd):
    from .files import fix
    return fix(cwd)


# children without a session: wait4 finds them here for as long as somebody holds them
_loose: "weakref.WeakValueDictionary[int, subprocess.Popen]" = weakref.WeakValueDictionary()


def poll(self, *a, **k):
    _poll(self, *a, **k)
    self.returncode = sigs.folded(self.returncode)
    return self.returncode


def wait(self, timeout):
    if timeout is None and threading.current_thread() is threading.main_thread():
        # in pieces: a signal's handler gets its turn between two of them
        while True:
            try:
                _wait(self, 0.2)
                break
            except subprocess.TimeoutExpired:
                continue
    else:
        _wait(self, timeout)
    self.returncode = sigs.folded(self.returncode)
    return self.returncode


# from here on without hooks.py between (at the end of Python nothing can be looked up any more)
subprocess.Popen.__init__, subprocess.Popen._internal_poll, subprocess.Popen._wait = init, poll, wait


# ---- groups

def _job(pgid: int):
    """(the job of a group, whether the caller must close it)"""
    with _lock:
        j = _jobs.get(pgid)
    if j is not None:
        return j, False
    return win.OpenJobObjectW(win.JOB_ALL, False, job_name(pgid)), True


def killpg(pgid, sig):
    pgid, sig = int(pgid), int(sig)
    job, close = _job(pgid)
    if not job:
        raise ProcessLookupError(3, "No such process")
    try:
        pids = win.job_pids(job)
        if not pids:
            raise ProcessLookupError(3, "No such process")
        if sig == 9:
            win.TerminateJobObject(job, sigs.ENDED_BY + 9)
        elif sig:
            for pid in pids:
                try:
                    sigs.kill(pid, sig)
                except (ProcessLookupError, PermissionError):
                    pass
    finally:
        if close:
            win.CloseHandle(job)


def getpgid(pid):
    pid = int(pid) or os.getpid()
    if not win.alive(pid) and pid not in _jobs:
        raise ProcessLookupError(3, "No such process")
    return group_of(pid) or os.getpid()


def group_of(pid: int, rows: dict | None = None) -> int:
    """The group of a process: the nearest process above it (itself first) that leads a job it is in. 0: none of ours."""
    from . import procfs
    rows = rows if rows is not None else procfs.rows()
    at, seen = pid, set()
    while at and at not in seen:
        seen.add(at)
        job, close = _job(at)
        if job:
            try:
                if at == pid or win.in_job(pid, job):
                    return at
            finally:
                if close:
                    win.CloseHandle(job)
        at = (rows.get(at) or {}).get("ppid", 0)
    with _lock:                                            # its parents are gone: ask the jobs we hold
        held = [(len(p), g) for g, p in ((g, win.job_pids(j)) for g, j in _jobs.items()) if pid in p]
    return min(held)[1] if held else 0


_groups = {"at": 0.0, "of": {}}


def groups(rows: dict) -> dict[int, int]:
    """The group of every process, for a whole listing: the jobs' members, read at most five times a second."""
    now = time.monotonic()
    if now - _groups["at"] > 0.2:
        of, named = {}, []
        with _lock:
            jobs = dict(_jobs)
        for g in rows:                                      # ours, and those that a robot's own programs started
            job = jobs.get(g) or win.OpenJobObjectW(win.JOB_ALL, False, job_name(g))
            if job:
                named.append((g, win.job_pids(job)))
                if g not in jobs:
                    win.CloseHandle(job)
        for g, pids in sorted(named, key=lambda x: -len(x[1])):       # the innermost job last
            of.update(dict.fromkeys(pids, g))
        _groups.update(at=now, of=of)
    return _groups["of"]


# ---- wait4 and the rest

class _Usage:
    """rusage: only ru_maxrss is real (KB: the largest process of the group)."""

    def __init__(self, kb):
        self.ru_maxrss, self.ru_utime, self.ru_stime = kb, 0.0, 0.0


class _Members:
    """The processes of a group, seen while it runs. Windows still says how much memory an ended process had at most, for as
    long as somebody holds a handle of it. (The job itself knows only what its processes reserved. For a Python with
    pandas that is three times what it used, and the app kept that much free for the next run.)"""

    def __init__(self):
        self.handles: dict[int, int] = {}
        self.most = 0

    def look(self, pgid: int) -> None:
        self._close([pid for pid, h in self.handles.items() if win.WaitForSingleObject(h, 0) != win.STILL_WAITING])
        with _lock:                                        # (its job is closed under the same lock)
            job = _jobs.get(pgid)
            pids = win.job_pids(job) if job is not None else []
        for pid in pids:
            if pid not in self.handles:
                h = win.OpenProcess(win.QUERY, False, pid)
                if h:
                    self.handles[pid] = h

    def _close(self, pids: list[int]) -> None:
        """Their figure is final. (A build starts thousands of programs: none of them is held longer than this.)"""
        from . import procfs
        for pid in pids:
            h = self.handles.pop(pid)
            self.most = max(self.most, procfs.peak(h))
            win.CloseHandle(h)

    def peak(self) -> int:
        self._close(list(self.handles))
        return self.most

    def __del__(self, close=win.CloseHandle):
        for h in self.handles.values():
            close(h)


def _peak(p) -> int:
    from . import procfs
    seen = p.__dict__.pop("_hcb_members", None)
    return max(procfs.peak(int(p._handle)) if p._handle else 0, seen.peak() if seen else 0)


def wait4(pid, options):
    p = _procs.get(pid) or _loose.get(pid)
    if p is None:
        raise ChildProcessError(10, "No child processes")
    members = p.__dict__.setdefault("_hcb_members", _Members())
    members.look(p.pid)                                    # a caller that does not wait asks again and again (ram.py: every 50 to 250 ms at first)
    if options & os.WNOHANG:
        if poll(p) is None:
            return 0, 0, _Usage(0)
    else:
        while p.returncode is None:
            try:
                wait(p, 0.05)
            except subprocess.TimeoutExpired:
                members.look(p.pid)
    return pid, ("exit", p.returncode), _Usage(_peak(p) // 1024)


def exitcode(status):
    return status[1] if isinstance(status, tuple) else status >> 8 if not status & 0x7F else -(status & 0x7F)


def nice(n):
    if n > 0:
        win.SetPriorityClass(win.GetCurrentProcess(), 0x40 if n >= 10 else 0x4000)     # idle, below normal
    return n


def execvp(file, args):
    """Windows has no exec: the program runs as a child, and this process ends with its exit code."""
    args = [os.fspath(a) for a in args]
    p = subprocess.Popen([os.fspath(file), *args[1:]])
    while True:
        try:
            code = p.wait()
            break
        except KeyboardInterrupt:
            continue
    for f in (sys.stdout, sys.stderr):
        try:
            f.flush()
        except Exception:  # noqa: BLE001
            pass
    os._exit(code if code >= 0 else 128 - code)
