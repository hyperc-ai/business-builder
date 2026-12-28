"""fcntl on Windows: flock and lockf, on a byte far behind any data, so that readers and writers are never in the way (the
locks are advisory, as on Linux). fcntl() answers for the flags of a descriptor; ioctl() has nothing to speak to."""
import errno
import msvcrt

from winposix import Lazy

_w = Lazy("win")                          # subprocess imports this module, and most Pythons lock nothing

LOCK_SH, LOCK_EX, LOCK_NB, LOCK_UN = 1, 2, 4, 8
F_GETFD, F_SETFD, F_GETFL, F_SETFL, FD_CLOEXEC = 1, 2, 3, 4, 1
_FAR = 0x40000000                         # the high half of the offset


def _region():
    return _w.ctypes.byref(_w.OVERLAPPED(Offset=0, OffsetHigh=_FAR))


def flock(fd, op):
    handle = msvcrt.get_osfhandle(fd if isinstance(fd, int) else fd.fileno())
    # a second flock on the same descriptor replaces the first: Windows would wait for itself
    _w.UnlockFileEx(handle, 0, 1, 0, _region())
    if op & LOCK_UN:
        return
    how = (2 if op & LOCK_EX else 0) | (1 if op & LOCK_NB else 0)
    if not _w.LockFileEx(handle, how, 0, 1, 0, _region()):
        e = _w.ctypes.get_last_error()
        if e in (33, 997):
            raise BlockingIOError(errno.EWOULDBLOCK, "Resource temporarily unavailable")
        raise _w.error(None, e)


def lockf(fd, op, len=0, start=0, whence=0):
    """The whole file, whatever part was asked for."""
    flock(fd, op)


def fcntl(fd, cmd, arg=0):
    import os
    fd = fd if isinstance(fd, int) else fd.fileno()
    if cmd == F_GETFD:
        return 0 if os.get_inheritable(fd) else FD_CLOEXEC
    if cmd == F_SETFD:
        os.set_inheritable(fd, not arg & FD_CLOEXEC)
        return 0
    raise OSError(errno.EINVAL, "Business Builder's fcntl for Windows has file locks and FD_CLOEXEC only")


def ioctl(fd, request, arg=0, mutate_flag=True):
    raise OSError(errno.ENOTTY, "Inappropriate ioctl for device")
