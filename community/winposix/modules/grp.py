"""grp on Windows: one group for all."""
import collections

struct_group = collections.namedtuple("struct_group", "gr_name gr_passwd gr_gid gr_mem")


def getgrgid(gid):
    if gid not in (0, 1000):
        raise KeyError(f"getgrgid(): gid not found: {gid}")
    return struct_group("users", "x", gid, [])


def getgrnam(name):
    if name != "users":
        raise KeyError(f"getgrnam(): name not found: {name}")
    return struct_group("users", "x", 1000, [])
