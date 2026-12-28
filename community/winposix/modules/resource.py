"""resource on Windows, for robots' scripts that ask how much memory they took. Limits are not offered: setrlimit says so."""
import collections
import errno

RUSAGE_SELF, RUSAGE_CHILDREN = 0, -1
RLIMIT_CPU, RLIMIT_CORE, RLIMIT_NOFILE, RLIMIT_AS, RLIM_INFINITY = 0, 4, 7, 9, -1
error = OSError
struct_rusage = collections.namedtuple("struct_rusage", "ru_utime ru_stime ru_maxrss")


def getrusage(who=RUSAGE_SELF):
    import os
    from winposix import procfs, win
    t = os.times()
    if who == RUSAGE_CHILDREN:
        return struct_rusage(t.children_user, t.children_system, 0)
    return struct_rusage(t.user, t.system, procfs.peak(win.GetCurrentProcess()) // 1024)


def getrlimit(which):
    return RLIM_INFINITY, RLIM_INFINITY


def setrlimit(which, limits):
    raise OSError(errno.ENOSYS, "Windows has no limits of this kind for a process")
