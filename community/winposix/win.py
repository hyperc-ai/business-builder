"""The Win32 calls of the layer (ctypes only, no extra package). Imported at the first use of any of them."""
from __future__ import annotations

import ctypes
import ctypes.wintypes as w
import errno
import msvcrt
import os
import threading

k32 = ctypes.WinDLL("kernel32", use_last_error=True)
adv = ctypes.WinDLL("advapi32", use_last_error=True)
H, D, B, P = w.HANDLE, w.DWORD, w.BOOL, w.LPVOID
INVALID = H(-1).value
SHARE_ALL = 1 | 2 | 4                                       # read, write, delete
DELETE, SYNCHRONIZE = 0x00010000, 0x00100000
BACKUP_SEMANTICS, OPEN_REPARSE_POINT, DELETE_ON_CLOSE = 0x02000000, 0x00200000, 0x04000000
FOREVER, STILL_WAITING = 0xFFFFFFFF, 258


def fn(name, res, *args, lib=k32):
    f = getattr(lib, name)
    f.restype, f.argtypes = res, list(args)
    return f


class SECURITY_ATTRIBUTES(ctypes.Structure):
    _fields_ = [("nLength", D), ("lpSecurityDescriptor", P), ("bInheritHandle", B)]


class OVERLAPPED(ctypes.Structure):
    _fields_ = [("Internal", ctypes.c_void_p), ("InternalHigh", ctypes.c_void_p), ("Offset", D), ("OffsetHigh", D),
                ("hEvent", H)]


CreateFileW = fn("CreateFileW", H, w.LPCWSTR, D, D, ctypes.POINTER(SECURITY_ATTRIBUTES), D, D, H)
CreateDirectoryW = fn("CreateDirectoryW", B, w.LPCWSTR, ctypes.POINTER(SECURITY_ATTRIBUTES))
CloseHandle = fn("CloseHandle", B, H)
ReadFile = fn("ReadFile", B, H, P, D, ctypes.POINTER(D), ctypes.POINTER(OVERLAPPED))
GetFinalPathNameByHandleW = fn("GetFinalPathNameByHandleW", D, H, w.LPWSTR, D, D)
GetFileInformationByHandleEx = fn("GetFileInformationByHandleEx", B, H, ctypes.c_int, P, D)
SetFileInformationByHandle = fn("SetFileInformationByHandle", B, H, ctypes.c_int, P, D)
LockFileEx = fn("LockFileEx", B, H, D, D, D, D, ctypes.POINTER(OVERLAPPED))
UnlockFileEx = fn("UnlockFileEx", B, H, D, D, D, ctypes.POINTER(OVERLAPPED))
OpenProcess = fn("OpenProcess", H, D, B, D)
GetCurrentProcess = fn("GetCurrentProcess", H)
OpenProcessToken = fn("OpenProcessToken", B, H, D, ctypes.POINTER(H), lib=adv)
GetTokenInformation = fn("GetTokenInformation", B, H, ctypes.c_int, P, D, ctypes.POINTER(D), lib=adv)
ConvertSidToStringSidW = fn("ConvertSidToStringSidW", B, P, ctypes.POINTER(w.LPWSTR), lib=adv)
ToDescriptor = fn("ConvertStringSecurityDescriptorToSecurityDescriptorW", B, w.LPCWSTR, D, ctypes.POINTER(P), P, lib=adv)
SetFileSecurityW = fn("SetFileSecurityW", B, w.LPCWSTR, D, P, lib=adv)
LocalFree = fn("LocalFree", P, P)


def error(path=None, code=None) -> OSError:
    e = ctypes.get_last_error() if code is None else code
    return OSError(None, ctypes.FormatError(e).strip(), None if path is None else str(path), e)


# ---- files

class _TAG(ctypes.Structure):
    _fields_ = [("attributes", D), ("tag", D)]


_LINKS = (0xA000000C, 0xA0000003)                          # a symbolic link, a junction


def open_fd(path: str, flags: int, mode: int = 0o777) -> int:
    """open(2) through CreateFile: shared for everything, so that others can replace or delete the file meanwhile."""
    from .files import O_DIRECTORY, O_NOFOLLOW, access_of
    kind = flags & (os.O_WRONLY | os.O_RDWR)
    access, how = access_of(flags)
    attributes = 0x80 | BACKUP_SEMANTICS                   # (a folder opens with BACKUP_SEMANTICS only)
    temporary = flags & getattr(os, "O_TEMPORARY", 0)
    if temporary:                                          # tempfile: gone when its last handle closes
        attributes |= DELETE_ON_CLOSE
        access |= DELETE
    if flags & O_NOFOLLOW:
        attributes |= OPEN_REPARSE_POINT
    private = _private(False) if flags & os.O_CREAT and not mode & 0o077 else None
    h = CreateFileW(path, access, SHARE_ALL, private, how, attributes, None)
    if h == INVALID or h is None:
        e = ctypes.get_last_error()
        if e == 5 and os.path.isdir(path):
            raise IsADirectoryError(errno.EISDIR, "Is a directory", path)
        if e == 123 and flags & O_DIRECTORY or e == 267:
            raise NotADirectoryError(errno.ENOTDIR, "Not a directory", path)
        raise error(path, e)
    try:
        about = _TAG()
        if not GetFileInformationByHandleEx(h, 9, ctypes.byref(about), ctypes.sizeof(about)):
            about.attributes = about.tag = 0               # a pipe or a device
        folder = bool(about.attributes & 0x10)
        if flags & O_NOFOLLOW and about.attributes & 0x400 and about.tag in _LINKS:
            raise OSError(errno.ENOTDIR if flags & O_DIRECTORY else errno.ELOOP, "Too many levels of symbolic links", path)
        if folder and (kind or flags & os.O_CREAT):
            raise IsADirectoryError(errno.EISDIR, "Is a directory", path)
        if flags & O_DIRECTORY and not folder:
            raise NotADirectoryError(errno.ENOTDIR, "Not a directory", path)
        fd = msvcrt.open_osfhandle(h, (flags & os.O_APPEND) | (0 if kind else os.O_RDONLY) | os.O_NOINHERIT)
    except BaseException:
        CloseHandle(h)
        raise
    if flags & os.O_TRUNC and not flags & os.O_EXCL and not folder:
        try:
            os.ftruncate(fd, 0)
        except OSError:
            os.close(fd)
            raise
    return fd


def fd_path(fd: int) -> str:
    """The folder or file behind a descriptor, where it is now."""
    from .files import bare
    buf = ctypes.create_unicode_buffer(32768)
    if not GetFinalPathNameByHandleW(msvcrt.get_osfhandle(fd), buf, 32768, 0):
        raise error()
    return bare(buf.value).replace("\\", "/")


_seek = threading.Lock()


def pread(fd: int, n: int, offset: int) -> bytes:
    buf, got, at = ctypes.create_string_buffer(n), D(), OVERLAPPED()
    at.Offset, at.OffsetHigh = offset & 0xFFFFFFFF, offset >> 32
    with _seek:                                            # reading at an offset moves the position here: put it back
        was = os.lseek(fd, 0, os.SEEK_CUR)
        ok = ReadFile(msvcrt.get_osfhandle(fd), buf, n, ctypes.byref(got), ctypes.byref(at))
        e = ctypes.get_last_error()
        os.lseek(fd, was, os.SEEK_SET)
    if not ok and e != 38:                                 # 38: the end of the file
        raise error(None, e)
    return buf.raw[:got.value] if ok else b""


def rename(src: str, dst: str) -> None:
    """rename(2): over a file that is open, too (FILE_RENAME_FLAG_POSIX_SEMANTICS, NTFS since Windows 10 1709)."""
    h = CreateFileW(src, DELETE | SYNCHRONIZE, SHARE_ALL, None, 3, BACKUP_SEMANTICS | OPEN_REPARSE_POINT, None)
    if h == INVALID or h is None:
        raise error(src)
    try:
        name = os.path.abspath(dst).replace("/", "\\")
        if len(name) >= 240 and not name.startswith("\\\\"):
            name = "\\\\?\\" + name
        raw = name.encode("utf-16-le", "surrogatepass")

        class INFO(ctypes.Structure):
            _fields_ = [("Flags", D), ("RootDirectory", H), ("FileNameLength", D), ("FileName", ctypes.c_byte * (len(raw) + 2))]
        i = INFO(Flags=0x1 | 0x2 | 0x40, FileNameLength=len(raw))          # replace, POSIX, also a read-only file
        ctypes.memmove(i.FileName, raw, len(raw))
        if not SetFileInformationByHandle(h, 22, ctypes.byref(i), ctypes.sizeof(i)):
            raise error(dst)
    finally:
        CloseHandle(h)


# ---- who may read it

def _token_sid(process) -> str:
    token, need, text = H(), D(), w.LPWSTR()
    if not OpenProcessToken(process, 0x8, ctypes.byref(token)):
        raise error()
    try:
        GetTokenInformation(token, 1, None, 0, ctypes.byref(need))
        buf = ctypes.create_string_buffer(need.value)
        if not GetTokenInformation(token, 1, buf, need, ctypes.byref(need)) or \
                not ConvertSidToStringSidW(ctypes.cast(buf, ctypes.POINTER(P))[0], ctypes.byref(text)):
            raise error()
        try:
            return text.value
        finally:
            LocalFree(ctypes.cast(text, P))
    finally:
        CloseHandle(token)


_sid = [None]
_descriptors: dict[bool, SECURITY_ATTRIBUTES] = {}


def sid() -> str:
    if _sid[0] is None:
        _sid[0] = _token_sid(GetCurrentProcess())
    return _sid[0]


def _private(folder: bool) -> SECURITY_ATTRIBUTES:
    """The member, the system and administrators (Linux's root), nobody else, and nothing taken from the folder above.
    What is made inside such a folder is the same. The member is named, not "the owner": what an administrator's elevated
    program makes belongs to the group, and the member's own app could then not open it."""
    if folder not in _descriptors:
        p, how = P(), "OICI" if folder else ""
        text = "D:P" + "".join(f"(A;{how};FA;;;{who})" for who in (sid(), "SY", "BA"))
        if not ToDescriptor(text, 1, ctypes.byref(p), None):
            raise error()
        _descriptors[folder] = SECURITY_ATTRIBUTES(ctypes.sizeof(SECURITY_ATTRIBUTES), p, False)       # kept for good
    return _descriptors[folder]


def private_dir(path: str) -> None:
    if not CreateDirectoryW(path, ctypes.byref(_private(True))):
        raise error(path)


def make_private(path: str) -> None:
    """chmod 0600 or 0700. Only the file or folder itself: what a folder holds already keeps its own list. A drive that
    has no such lists (FAT, some network drives) is left as it is, as Linux does there."""
    about = _private(os.path.isdir(path))
    if not SetFileSecurityW(path, 0x80000004, about.lpSecurityDescriptor) and ctypes.get_last_error() not in (1, 50, 87):
        raise error(path)


# ---- processes and jobs

SetEvent = fn("SetEvent", B, H)
CreateEventW = fn("CreateEventW", H, P, B, B, w.LPCWSTR)
OpenEventW = fn("OpenEventW", H, D, B, w.LPCWSTR)
WaitForSingleObject = fn("WaitForSingleObject", D, H, D)
WaitForMultipleObjects = fn("WaitForMultipleObjects", D, D, ctypes.POINTER(H), B, D)
TerminateProcess = fn("TerminateProcess", B, H, w.UINT)
GetExitCodeProcess = fn("GetExitCodeProcess", B, H, ctypes.POINTER(D))
ResumeThread = fn("ResumeThread", D, H)
SetPriorityClass = fn("SetPriorityClass", B, H, D)
DuplicateHandle = fn("DuplicateHandle", B, H, H, H, ctypes.POINTER(H), D, B, D)
GetConsoleProcessList = fn("GetConsoleProcessList", D, ctypes.POINTER(D), D)
CreateJobObjectW = fn("CreateJobObjectW", H, P, w.LPCWSTR)
OpenJobObjectW = fn("OpenJobObjectW", H, D, B, w.LPCWSTR)
AssignProcessToJobObject = fn("AssignProcessToJobObject", B, H, H)
TerminateJobObject = fn("TerminateJobObject", B, H, w.UINT)
IsProcessInJob = fn("IsProcessInJob", B, H, H, ctypes.POINTER(B))
SetInformationJobObject = fn("SetInformationJobObject", B, H, ctypes.c_int, P, D)
QueryInformationJobObject = fn("QueryInformationJobObject", B, H, ctypes.c_int, P, D, P)
KILL_ON_CLOSE, JOB_ALL, QUERY = 0x2000, 0x1F003F, 0x1000


class _LIMIT(ctypes.Structure):
    _fields_ = [("times", ctypes.c_int64 * 2), ("LimitFlags", D), ("MinimumWorkingSetSize", ctypes.c_size_t),
                ("MaximumWorkingSetSize", ctypes.c_size_t), ("ActiveProcessLimit", D), ("Affinity", ctypes.c_size_t),
                ("PriorityClass", D), ("SchedulingClass", D), ("Io", ctypes.c_uint64 * 6),
                ("ProcessMemoryLimit", ctypes.c_size_t), ("JobMemoryLimit", ctypes.c_size_t),
                ("PeakProcessMemoryUsed", ctypes.c_size_t), ("PeakJobMemoryUsed", ctypes.c_size_t)]


class _ACCOUNT(ctypes.Structure):
    _fields_ = [("times", ctypes.c_int64 * 4), ("faults", D), ("total", D), ("active", D), ("ended", D)]


def make_job(name: str | None):
    """A new job. FileExistsError when there is one of this name: Windows would hand that one out."""
    ctypes.set_last_error(0)
    j, e = CreateJobObjectW(None, name), ctypes.get_last_error()
    if j and e == 183:
        CloseHandle(j)
    if not j or e == 183:
        raise error(name, e)
    return j


def kill_on_close(job, on: bool) -> None:
    """`on`: when the last handle of the job closes, also because its holder was killed, everything in it ends."""
    limit = _LIMIT(LimitFlags=KILL_ON_CLOSE if on else 0)
    SetInformationJobObject(job, 9, ctypes.byref(limit), ctypes.sizeof(limit))


def job_active(job) -> int:
    a = _ACCOUNT()
    return a.active if QueryInformationJobObject(job, 1, ctypes.byref(a), ctypes.sizeof(a), None) else 0


def job_peak(job) -> int:
    limit = _LIMIT()
    ok = QueryInformationJobObject(job, 9, ctypes.byref(limit), ctypes.sizeof(limit), None)
    return int(limit.PeakProcessMemoryUsed) if ok else 0


def job_pids(job) -> list[int]:
    n = 256
    while True:
        class LIST(ctypes.Structure):
            _fields_ = [("assigned", D), ("listed", D), ("pids", ctypes.c_size_t * n)]
        got = LIST()
        if QueryInformationJobObject(job, 3, ctypes.byref(got), ctypes.sizeof(got), None):
            return [int(p) for p in got.pids[:got.listed]]
        if ctypes.get_last_error() != 234 or n > 1 << 16:
            return []
        n *= 4


def in_job(pid: int, job) -> bool:
    h = OpenProcess(QUERY, False, pid)
    if not h:
        return False
    yes = B()
    try:
        return bool(IsProcessInJob(h, job, ctypes.byref(yes)) and yes.value)
    finally:
        CloseHandle(h)


def alive(pid: int) -> bool:
    h = OpenProcess(SYNCHRONIZE | QUERY, False, pid)
    if not h:
        if ctypes.get_last_error() == 5:
            raise PermissionError(errno.EPERM, "Operation not permitted")
        return False
    try:
        return WaitForSingleObject(h, 0) == STILL_WAITING
    finally:
        CloseHandle(h)


def owner(pid: int) -> str | None:
    """The user a process runs as (its SID); None when Windows does not say."""
    h = OpenProcess(QUERY, False, pid)
    if not h:
        return None
    try:
        return _token_sid(h)
    except OSError:
        return None
    finally:
        CloseHandle(h)


def has_console() -> bool:
    return GetConsoleProcessList((D * 1)(), 1) > 0
