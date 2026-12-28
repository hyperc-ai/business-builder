"""pwd on Windows: the one user the app runs as. Its number is 0 as a file's owner and 1000 as the user (hooks.py)."""
import collections
import os

struct_passwd = collections.namedtuple("struct_passwd", "pw_name pw_passwd pw_uid pw_gid pw_gecos pw_dir pw_shell")


def _me(uid):
    return struct_passwd(os.environ.get("USERNAME") or "you", "x", uid, uid, "", os.path.expanduser("~"), "")


def getpwuid(uid):
    if uid not in (0, 1000):
        raise KeyError(f"getpwuid(): uid not found: {uid}")
    return _me(uid)


def getpwnam(name):
    if name != _me(0).pw_name:
        raise KeyError(f"getpwnam(): name not found: {name}")
    return _me(1000)


def getpwall():
    return [_me(1000)]
