"""Files as on Linux: bytes stay bytes and text is UTF-8, an open file can be replaced or deleted, a folder has a
descriptor (dir_fd, os.scandir(fd), fsync), O_NOFOLLOW never follows, 0600 is private, /tmp and /proc are there, and "/"
is the separator.

Every function here runs very often, so each has a short way out for a plain path. ctypes (win.py) is loaded only when one is not plain."""
from __future__ import annotations

import builtins
import errno
import io
import ntpath
import os
import stat as _stat
import sys

from . import Lazy

win, procfs = Lazy("win"), Lazy("procfs")
O_NOFOLLOW, O_DIRECTORY, O_NONBLOCK, O_CLOEXEC = 0x20000000, 0x40000000, 0x01000000, 0x02000000
_real = {n: getattr(os, n) for n in ("open", "replace", "unlink", "stat", "lstat", "scandir", "listdir", "mkdir", "rmdir",
                                     "fsync", "readlink", "access", "chmod", "utime", "getcwd", "chdir", "link",
                                     "truncate")}
_io_open = io.open
LONG = 240                               # MAX_PATH is 260, and a folder needs room for a name of 8.3 inside it
HOLD_S = 2.0                             # how long a file may be held by a virus scanner before a change of it fails
OPEN_HOLD_S = 0.6                        # the same for opening one
_BUSY = (5, 32, 33, 1224)                # access denied, sharing violation, lock violation, mapped by a program


# ---- names

def tmp_dir() -> str:
    """What bash calls /tmp: its runtime asks Windows (GetTempPath), and Windows looks at TMP first. So TMP is the same for
    every process (procs.child_env), and a run's own scratch folder is TMPDIR and TEMP."""
    return os.environ.get("TMP") or os.environ.get("TEMP") or ntpath.join(os.environ.get("SYSTEMROOT", "C:/Windows"), "Temp")


_own_tmp: dict[str, bool] = {}           # drive -> whether it has a folder /tmp itself


def _names_tmp(q: str) -> bool:
    """C:/tmp/... is what Path("/tmp/...").resolve() makes of it. It means /tmp unless the drive has such a folder."""
    drive = q[0].lower()
    if drive not in _own_tmp:
        try:
            _real["stat"](q[:6])
            _own_tmp[drive] = True
        except OSError:
            _own_tmp[drive] = False
    return not _own_tmp[drive]


_abspath = ntpath.abspath                # Python's own (posix_paths)


def _plain(p: str) -> bool:
    """Windows can open it as it stands, as most. A name without a drive counts with the folder we are in."""
    if p[:1] in ("/", "\\") or p[1:6] in (":/tmp", ":\\tmp"):
        return False
    return len(p) < LONG if p[1:2] == ":" or not p else len(p) + len(_real["getcwd"]()) < LONG


def fix(path):
    """A path the app or a robot names, as Windows can open it: /tmp, /dev/null, bash's /c/..., and a long path with the
    prefix that lifts the limit of 260 characters. Anything else comes back as it is."""
    if path.__class__ is str:
        p = path
    elif path is None or isinstance(path, int):
        return path
    else:
        try:
            p = os.fspath(path)
        except TypeError:
            return path                                   # the real function says what is wrong with it
        if p.__class__ is not str:
            return path
    if len(p) == 3 and p.lower() == "nul":                # (os.devnull)
        return "NUL"
    if _plain(p):
        return path
    q = p.replace("\\", "/")
    if q[:4] in ("//?/", "//./"):
        return p.replace("/", "\\")
    if q == "/dev/null":
        return "NUL"
    if q[1:6] == ":/tmp" and q[6:7] in ("", "/") and _names_tmp(q):
        q = q[2:]
    if q == "/tmp" or q.startswith("/tmp/"):
        p = q = (tmp_dir().replace("\\", "/").rstrip("/") + q[4:])
    elif q[:1] == "/" and q[2:3] in ("/", "") and q[1:2].isascii() and q[1:2].isalpha():
        p = q = q[1] + ":" + (q[2:] or "/")
    if q[:2] != "//":
        whole = _abspath(q)
        if len(whole) >= LONG and whole[1:2] == ":":
            return "\\\\?\\" + whole.replace("/", "\\")
    return p


def _at(path, dir_fd):
    if dir_fd is None:
        return fix(path)
    p = os.fspath(path)
    if p[:1] == "/":
        return fix(p)
    if "\\" in p or ":" in p:                             # letters of a name on Linux, a way out of the folder here
        raise FileNotFoundError(errno.ENOENT, "Windows allows no '\\' and no ':' in a file name", p)
    return fix(ntpath.join(win.fd_path(dir_fd), p))


def new(path):
    """The name of something to be made. Windows would write "x_10:00.json" into a hidden part of a file "x_10", which no
    listing shows."""
    p = os.fspath(path) if isinstance(path, os.PathLike) else path
    if p.__class__ is str and ":" in p[6 if p[:2] == "\\\\" else 2:]:
        raise OSError(errno.EINVAL, "Windows allows no ':' in a file name", p)
    return path


def _slash(s):
    """One spelling for every path the app makes. A path with the long prefix takes no "/", so it stays as it is."""
    return s.replace("\\", "/") if s.__class__ is str and "\\" in s and s[:4] != "\\\\?\\" else s


def bare(s):
    """Without the long prefix, so that a deep path still begins with its folder's. fix() adds it where it is needed."""
    if s.__class__ is not str or s[:4] != "\\\\?\\":
        return s
    return "\\\\" + s[8:] if s[4:8] == "UNC\\" else s[4:]


def posix_paths():
    """"/" as the separator and "\\" as the other one. Windows takes both, and MSYS2's own Python does the same. The app
    stores and compares relative names with "/", and it writes paths into shell commands, where bash drops a "\\".
    pathlib of Python 3.12 reads ntpath.sep, so str(Path) follows. This is what ties the layer to 3.12."""
    r_root, r_norm = ntpath.splitroot, ntpath.normcase

    def relpath(path, start=None):                        # ntpath's own splits what abspath() gives at "\\"
        if not os.fspath(path):
            raise ValueError("no path specified")
        a, b = (bare(_abspath(fix(os.fspath(p)))) for p in (start or ".", path))
        (da, _, ta), (db, _, tb) = r_root(a), r_root(b)
        if r_norm(da) != r_norm(db):
            raise ValueError(f"path is on mount {db!r}, start on mount {da!r}")
        x, y = ta.split("\\") if ta else [], tb.split("\\") if tb else []
        i = 0
        while i < min(len(x), len(y)) and r_norm(x[i]) == r_norm(y[i]):
            i += 1
        return "/".join([".."] * (len(x) - i) + y[i:]) or "."

    def slashed(real, first=None):
        def f(*a, **k):
            if first is None or not a:
                return _slash(real(*a, **k))
            return _slash(bare(real(first(a[0]), *a[1:], **k)))
        f.__name__, f.__doc__ = real.__name__, real.__doc__
        return f
    for n in ("abspath", "realpath"):
        setattr(ntpath, n, slashed(getattr(ntpath, n), fix))
    for n in ("join", "normpath", "expanduser", "expandvars", "commonpath"):
        setattr(ntpath, n, slashed(getattr(ntpath, n)))
    ntpath.relpath = relpath
    ntpath.sep, ntpath.altsep = os.sep, os.altsep = "/", "\\"
    # these four are C functions of their own, not os.stat
    for n in ("exists", "isfile", "isdir", "islink"):
        setattr(ntpath, n, _asked(getattr(ntpath, n), n))
    ntpath.lexists = _asked(ntpath.lexists, "exists")
    os.getcwd = lambda: _slash(_real["getcwd"]())
    sys.executable = _slash(sys.executable)
    for k in ("TEMP", "TMP", "TMPDIR", "HOME", "HCB_HOME", "HCB_WORKDIR", "HCB_PYTHON"):
        v = os.environ.get(k)
        if v and "\\" in v:
            os.environ[k] = _slash(v)


def _asked(real, what):
    def f(path):
        p = path if path.__class__ is str else os.fspath(path) if isinstance(path, os.PathLike) else path
        if p.__class__ is not str or _plain(p):
            return real(path)
        if _virtual(p):
            return procfs.exists(p) and (what == "exists" or (what == "isdir") == procfs.is_dir(p))
        return real(fix(p))
    f.__name__ = what
    return f


# ---- open

def _virtual(p) -> bool:
    return p.__class__ is str and p[1:5] in ("proc", "sys/") and p[:1] in ("/", "\\") and procfs.named(p)


def os_open(path, flags, mode=0o777, *, dir_fd=None):
    if dir_fd is None and _virtual(os.fspath(path)):
        return procfs.descriptor(os.fspath(path), flags)
    s = _at(path, dir_fd)
    s = os.fsdecode(s) if isinstance(s, bytes) else os.fspath(s)
    if s == "NUL":
        return _real["open"]("NUL", (flags & ~(O_NOFOLLOW | O_DIRECTORY | O_NONBLOCK | O_CLOEXEC)) | os.O_BINARY)
    if flags & os.O_CREAT:
        new(s)
    return _patient(OPEN_HOLD_S, win.open_fd, s, flags, mode)


def access_of(flags):
    """(what CreateFile is asked for, how it treats a file that is there or not)"""
    kind = flags & (os.O_WRONLY | os.O_RDWR)
    access = {0: 0x80000000, os.O_WRONLY: 0x40000000}.get(kind, 0xC0000000)
    if flags & os.O_APPEND:
        # FILE_APPEND_DATA without FILE_WRITE_DATA: Windows itself puts every write at the end, also from two programs.
        # With the rights of reading, which a file lock asks for
        access = 0x4 | 0x100 | 0x120089 | (0x40000000 if flags & os.O_TRUNC else 0)
    # OPEN_EXISTING, or CREATE_NEW, or OPEN_ALWAYS
    return access, 3 if not flags & os.O_CREAT else 1 if flags & os.O_EXCL else 4


def _opener(path, flags):
    """For open(): a plain file, shared for everything so that others can replace or delete it meanwhile. Whatever does
    not work out goes the full way (win.open_fd), which knows folders and says what is wrong."""
    import _winapi
    import msvcrt
    if flags & os.O_CREAT:
        new(path)
    access, how = access_of(flags)
    try:
        h = _winapi.CreateFile(path, access, 7, 0, how, 0x80, 0)
    except OSError:
        h = None
    if h is None:
        return os_open(path, flags)
    try:
        fd = msvcrt.open_osfhandle(h, flags & os.O_APPEND | os.O_NOINHERIT)
    except OSError:
        _winapi.CloseHandle(h)
        raise
    if flags & os.O_TRUNC:
        os.ftruncate(fd, 0)
    return fd


_STD = {"/dev/stdin": 0, "/dev/stdout": 1, "/dev/stderr": 2}


def py_open(file, mode="r", buffering=-1, encoding=None, errors=None, newline=None, closefd=True, opener=None):
    """open(): UTF-8 and "\\n" for text unless the caller says otherwise."""
    if "b" not in mode:
        if encoding is None or encoding == "locale":       # ("locale": pathlib, in a Python that is not in UTF-8 mode)
            encoding = "utf-8"
        if newline is None and mode not in ("r", "rt"):
            newline = "\n"
    if not isinstance(file, int):
        s = os.fspath(file)
        if s.__class__ is str:
            if _virtual(s):
                return procfs.opened(s, mode, encoding, errors)
            if s in _STD:
                file, closefd = _STD[s], False
            else:
                file = fix(s)
                if opener is None and file != "NUL" and file[:4] != "\\\\.\\":
                    opener = _opener
    return _io_open(file, mode, buffering, encoding, errors, newline, closefd, opener)


# ---- change

def _patient(limit, fn, *a):
    """Another program (a virus scanner, the search index, a reader that shares nothing) may hold a file for a moment."""
    try:
        return fn(*a)
    except PermissionError as e:
        if getattr(e, "winerror", None) not in _BUSY:
            raise
    import time
    until, nap = time.monotonic() + limit, 0.01
    while True:
        time.sleep(nap)
        nap = min(nap * 2, 0.25)
        try:
            return fn(*a)
        except PermissionError as e:
            if getattr(e, "winerror", None) not in _BUSY or time.monotonic() > until:
                raise


def _folder(path) -> bool:
    try:
        return _stat.S_ISDIR(_real["lstat"](path).st_mode)
    except OSError:
        return False


def replace(src, dst, *, src_dir_fd=None, dst_dir_fd=None):
    s, d = os.fsdecode(_at(src, src_dir_fd)), new(os.fsdecode(_at(dst, dst_dir_fd)))
    if _folder(d) and not _folder(s):
        raise IsADirectoryError(errno.EISDIR, "Is a directory", s, None, d)

    def go():
        try:
            win.rename(s, d)
        except PermissionError:
            raise
        except OSError as e:
            if e.winerror not in (1, 17, 50, 87):         # another drive, or a drive without this kind of rename
                raise
            _real["replace"](s, d)
    _patient(HOLD_S, go)


def unlink(path, *, dir_fd=None):
    p = _at(path, dir_fd)

    def go():
        try:
            _real["unlink"](p)
        except PermissionError as e:
            st = _real["lstat"](p)                        # gone meanwhile: FileNotFoundError, as it should be
            if _stat.S_ISLNK(st.st_mode) or getattr(st, "st_reparse_tag", 0) == 0xA0000003:
                return _real["rmdir"](p)                  # a link to a folder
            if _stat.S_ISDIR(st.st_mode):
                raise IsADirectoryError(errno.EISDIR, "Is a directory", os.fspath(path)) from None
            if not st.st_mode & _stat.S_IWRITE:           # read-only: Linux asks the folder, not the file
                _real["chmod"](p, _stat.S_IWRITE)
                return _real["unlink"](p)
            raise e
    _patient(HOLD_S, go)


def rmdir(path, *, dir_fd=None):
    _patient(HOLD_S, _real["rmdir"], _at(path, dir_fd))


def mkdir(path, mode=0o777, *, dir_fd=None):
    p = new(_at(path, dir_fd))
    if mode & 0o077 or isinstance(p, bytes):
        return _real["mkdir"](p, 0o777)
    win.private_dir(os.fspath(p))                         # 0700: the member, the system and administrators


def chmod(path, mode, *, dir_fd=None, follow_symlinks=True):
    p = win.fd_path(path) if isinstance(path, int) else _at(path, dir_fd)
    if not mode & 0o077 and mode & 0o200 and not isinstance(p, bytes):
        win.make_private(os.fspath(p))
    if _folder(p):
        return                                            # read-only means nothing on a folder, and breaks its removal
    _real["chmod"](p, mode)


def utime(path, times=None, *, ns=None, dir_fd=None, follow_symlinks=True):
    p = win.fd_path(path) if isinstance(path, int) else _at(path, dir_fd)
    return _real["utime"](p, ns=ns) if ns is not None else _real["utime"](p, times)


# ---- ask

def _wrap(name):
    fn = _real[name]
    virtual = {"stat": "stat", "lstat": "stat", "listdir": "listdir"}.get(name)

    def f(path=".", *a, dir_fd=None, **k):
        if path.__class__ is str and dir_fd is None:
            if _plain(path):
                return fn(path, *a, **k)
            if _virtual(path):
                if virtual is None:
                    raise FileNotFoundError(errno.ENOENT, "No such file or directory", path)
                return getattr(procfs, virtual)(path)
        if isinstance(path, int):
            return fn(win.fd_path(path) if name in ("scandir", "listdir") else path, *a, **k)
        return fn(_at(path, dir_fd), *a, **k)
    f.__name__, f.__doc__ = name, fn.__doc__
    return f


_scandir = _wrap("scandir")


def scandir(path="."):
    """The "/" at the end makes entry.path "a/b": Windows would put a "\\" between the two."""
    if path.__class__ is not str and isinstance(path, os.PathLike):
        path = os.fspath(path)
    if path.__class__ is str and path[-1:] not in ("/", "\\", ":", ""):
        path += "/"
    return _scandir(path)


def link(src, dst, *, src_dir_fd=None, dst_dir_fd=None, follow_symlinks=True):
    _real["link"](_at(src, src_dir_fd), new(_at(dst, dst_dir_fd)))


def fsync(fd):
    fd = fd if isinstance(fd, int) else fd.fileno()
    try:
        return _real["fsync"](fd)
    except OSError as e:
        if e.errno not in (errno.EBADF, errno.EACCES, errno.EPERM, errno.EINVAL):
            raise
        os.fstat(fd)                                      # a closed descriptor still fails; a folder or a read-only one
        return None                                       # has nothing Windows could write out


def pread(fd, n, offset):
    return win.pread(fd, n, offset)


class statvfs_result:
    """Only free and total space are real: Windows has no count of inodes."""

    def __init__(self, total, free):
        self.f_bsize = self.f_frsize = 4096
        self.f_blocks, self.f_bfree, self.f_bavail = total // 4096, free // 4096, free // 4096
        self.f_files = self.f_ffree = self.f_favail = 0
        self.f_flag, self.f_namemax = 0, 255


def statvfs(path):
    import nt                                             # not shutil.disk_usage: it calls os.statvfs once there is one
    p = win.fd_path(path) if isinstance(path, int) else os.fspath(fix(path))
    _real["stat"](p)                                      # FileNotFoundError, as on Linux
    return statvfs_result(*nt._getdiskusage(p if ntpath.isdir(p) else ntpath.dirname(p) or "."))


class _ShutilApi:
    """shutil's `_winapi`: without CopyFile2, which knows no long path (copying by open() does), and `which` does not look
    in the current folder first, where a business's own files lie."""
    NeedCurrentDirectoryForExePath = staticmethod(lambda name: False)


def patch_shutil(module):
    """shutil looked at os.supports_dir_fd when it was imported. Its way by path is the one that works here."""
    module._winapi = _ShutilApi
    real = module._rmtree_unsafe if hasattr(module, "_rmtree_unsafe") else None
    module._use_fd_functions = False
    assert real is not None, "shutil of this Python is not the one the layer was written for"
    rmtree = module.rmtree

    def by_name(path, *a, dir_fd=None, **k):
        return rmtree(_at(path, dir_fd), *a, **k)
    by_name.avoids_symlink_attacks = False
    module.rmtree = by_name


def install():
    posix_paths()
    os.O_NOFOLLOW, os.O_DIRECTORY, os.O_NONBLOCK, os.O_CLOEXEC = O_NOFOLLOW, O_DIRECTORY, O_NONBLOCK, O_CLOEXEC
    os.open, os.replace, os.rename, os.mkdir, os.rmdir = os_open, replace, replace, mkdir, rmdir
    os.unlink = os.remove = unlink
    for n in ("stat", "lstat", "listdir", "readlink", "access", "chdir", "truncate"):
        setattr(os, n, _wrap(n))
    os.scandir, os.link = scandir, link
    os.chmod, os.fchmod = chmod, chmod
    os.fsync = os.fdatasync = fsync
    os.pread, os.statvfs, os.utime = pread, statvfs, utime
    os.supports_dir_fd = set(os.supports_dir_fd) | {os.open, os.stat, os.lstat, os.unlink, os.mkdir, os.rmdir, os.rename}
    os.supports_fd = set(os.supports_fd) | {os.scandir, os.listdir, os.stat, os.chmod, os.utime}
    os.supports_follow_symlinks = set(os.supports_follow_symlinks) | {os.stat}
    io.open = builtins.open = py_open
    if "HOME" not in os.environ and os.environ.get("USERPROFILE"):
        os.environ["HOME"] = _slash(os.environ["USERPROFILE"])
    for s in (sys.stdin, sys.stdout, sys.stderr):
        if s is not None and hasattr(s, "reconfigure"):
            s.reconfigure(encoding="utf-8", errors="replace", newline=None if s is sys.stdin else "\n")
