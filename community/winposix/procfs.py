"""The files of /proc the app reads, answered from Windows: memory, processor time, who holds which connection, and each
process's stat, status, comm, cmdline and environ. Whatever is not here is "no such file", as on a Linux that lacks it."""
from __future__ import annotations

import ctypes
import errno
import io
import os
import stat as _stat
import struct
import threading
import time

from . import win

CLK, PAGE = 100, 4096
_EPOCH = 11644473600                     # seconds from 1601 (Windows) to 1970
_OF_ONE = ("stat", "status", "comm", "cmdline", "environ")
_OF_ALL = ("meminfo", "stat", "loadavg", "uptime")
_U, _Q, _S, _P = ctypes.c_uint32, ctypes.c_int64, ctypes.c_size_t, ctypes.c_void_p


# ---- every process in one call: 400 of them cost about 3 ms

class _USTR(ctypes.Structure):
    _fields_ = [("Length", ctypes.c_uint16), ("Max", ctypes.c_uint16), ("Buffer", _P)]


class _SPI(ctypes.Structure):
    _fields_ = [("Next", _U), ("Threads", _U), ("WsPrivate", _Q), ("HardFaults", _U), ("ThreadsHigh", _U), ("Cycles", _Q),
                ("Create", _Q), ("User", _Q), ("Kernel", _Q), ("Name", _USTR), ("BasePriority", ctypes.c_int32),
                ("Pid", _S), ("PPid", _S), ("Handles", _U), ("Session", _U), ("Key", _S), ("PeakVirtual", _S),
                ("Virtual", _S), ("PageFaults", _U), ("PeakWs", _S), ("Ws", _S), ("quotas", _S * 4), ("Pagefile", _S),
                ("PeakPagefile", _S), ("Private", _S)]


_nt = ctypes.WinDLL("ntdll")
_lock, _seen, _size = threading.Lock(), {"at": 0.0, "rows": {}}, [1 << 20]
FRESH_S = 0.05


def rows(fresh: bool = False) -> dict[int, dict]:
    with _lock:
        if not fresh and time.monotonic() - _seen["at"] < FRESH_S:
            return _seen["rows"]
        need = _U()
        while True:
            buf = ctypes.create_string_buffer(_size[0])
            status = _nt.NtQuerySystemInformation(5, buf, _size[0], ctypes.byref(need)) & 0xFFFFFFFF
            if status != 0xC0000004:                       # the buffer was too small: again with more
                break
            _size[0] = need.value + (1 << 18)
        out, off = {}, 0
        while status == 0:
            e = _SPI.from_buffer(buf, off)
            name = ctypes.wstring_at(e.Name.Buffer, e.Name.Length // 2) if e.Name.Buffer else "idle"
            out[int(e.Pid)] = {"pid": int(e.Pid), "ppid": int(e.PPid), "name": name, "threads": e.Threads,
                               "create": e.Create / 1e7 - _EPOCH if e.Create else 0.0, "user": e.User / 1e7,
                               "kernel": e.Kernel / 1e7, "rss": int(e.Ws), "peak": int(e.PeakWs),
                               "private": int(e.WsPrivate), "vms": int(e.Virtual), "session": int(e.Session)}
            if not e.Next:
                break
            off += e.Next
        for r in out.values():                             # Windows uses numbers again: a parent younger than its child
            p = out.get(r["ppid"])                         # is another process, and the real one has ended
            if p is not None and p["create"] > r["create"] + 0.001:
                r["ppid"] = 1
        _seen.update(at=time.monotonic(), rows=out)
        return out


def _row(pid: int, path: str) -> dict:
    r = rows().get(pid) or rows(True).get(pid)
    if r is None or _ended(pid):
        raise _missing(path)
    return r


def _ended(pid: int) -> bool:
    """A process that has ended stays in Windows' list while somebody holds a handle of it (a Popen object does)."""
    try:
        return pid > 4 and not win.alive(pid)
    except OSError:
        return False                                       # another user's


# ---- one process

_READ = 0x1000 | 0x10                    # query, read its memory
NtQueryInformationProcess = win.fn("NtQueryInformationProcess", ctypes.c_long, win.H, ctypes.c_int, win.P, win.D,
                                   ctypes.POINTER(win.D), lib=_nt)
ReadProcessMemory = win.fn("ReadProcessMemory", win.B, win.H, ctypes.c_void_p, win.P, _S, ctypes.POINTER(_S))
K32GetProcessMemoryInfo = win.fn("K32GetProcessMemoryInfo", win.B, win.H, win.P, win.D)
CommandLineToArgvW = win.fn("CommandLineToArgvW", ctypes.POINTER(ctypes.c_wchar_p), ctypes.c_wchar_p,
                            ctypes.POINTER(ctypes.c_int), lib=ctypes.WinDLL("shell32", use_last_error=True))


def _open(pid: int, access: int, path: str):
    h = win.OpenProcess(access, False, pid)
    if not h:
        if ctypes.get_last_error() == 5:
            raise PermissionError(errno.EACCES, "Permission denied", path)
        raise _missing(path)
    return h


def _peek(h, address: int, size: int) -> bytes:
    buf, got = ctypes.create_string_buffer(size), _S()
    if not ReadProcessMemory(h, address, buf, size, ctypes.byref(got)):
        raise win.error()
    return buf.raw[:got.value]


def _environ(pid: int, path: str) -> dict[str, str]:
    """Another process's environment, from its own memory (64-bit programs: PEB -> parameters -> environment)."""
    if pid == os.getpid():
        return dict(os.environ)
    h = _open(pid, _READ, path)
    try:
        basic = (ctypes.c_void_p * 6)()
        if NtQueryInformationProcess(h, 0, basic, ctypes.sizeof(basic), None) or not basic[1]:
            raise _missing(path)
        word = lambda at: int.from_bytes(_peek(h, at, 8), "little")  # noqa: E731
        parameters = word(basic[1] + 0x20)
        size, block = word(parameters + 0x3F0), word(parameters + 0x80)
        text = _peek(h, block, min(size, 1 << 20)).decode("utf-16-le", "replace") if size and block else ""
    except OSError as e:
        if getattr(e, "winerror", None):                   # it ended while it was read, or it only just started
            raise _missing(path) from None
        raise
    finally:
        win.CloseHandle(h)
    out = {}
    for item in text.split("\0"):
        if not item:
            break
        k, eq, v = item[1:].partition("=")                 # "=C:=C:\\x": cmd's own, its name begins with "="
        if eq and item[0] != "=":
            out[item[0] + k] = v
    return out


def _argv(pid: int, path: str) -> list[str]:
    h = _open(pid, win.QUERY, path)
    try:
        buf, need = ctypes.create_string_buffer(1 << 16), win.D()
        if NtQueryInformationProcess(h, 60, buf, len(buf), ctypes.byref(need)):
            raise _missing(path)
        s = _USTR.from_buffer(buf)
        line = ctypes.wstring_at(s.Buffer, s.Length // 2) if s.Buffer else ""
    finally:
        win.CloseHandle(h)
    if not line.strip():
        return []
    n = ctypes.c_int()
    parts = CommandLineToArgvW(line, ctypes.byref(n))
    argv = [parts[i] for i in range(n.value)]
    win.LocalFree(ctypes.cast(parts, win.P))
    if len(argv) > 2 and "HCB_SHELL" in argv[2]:           # bash with its command in a variable (shell.py): say the command
        try:
            text = _environ(pid, path).get("HCB_SHELL")
        except OSError:
            text = None
        argv = [argv[0], argv[1], text or argv[2], *argv[3:]]
    # paths as the app writes them: it finds a business's browser by --user-data-dir=<home>/browser/<business>
    return [a.replace("\\", "/") if a.startswith("--user-data-dir=") or i == 0 else a for i, a in enumerate(argv)]


class _MEMORY(ctypes.Structure):
    _fields_ = [("cb", win.D), ("faults", win.D), ("peak", _S), ("ws", _S), ("quotas", _S * 4), ("pagefile", _S),
                ("peak_pagefile", _S)]


def peak(handle: int) -> int:
    m = _MEMORY(cb=ctypes.sizeof(_MEMORY))
    return int(m.peak) if K32GetProcessMemoryInfo(handle, ctypes.byref(m), m.cb) else 0


_users: dict[tuple, bool] = {}


def _mine(r: dict) -> bool:
    k = (r["pid"], r["create"])
    if k not in _users:
        if len(_users) > 5000:
            _users.clear()
        _users[k] = win.owner(r["pid"]) == win.sid()
    return _users[k]


# ---- the machine

class _STATUS(ctypes.Structure):
    _fields_ = [("cb", win.D), ("load", win.D), ("total", ctypes.c_uint64), ("free", ctypes.c_uint64),
                ("commit", ctypes.c_uint64), ("commit_free", ctypes.c_uint64), ("rest", ctypes.c_uint64 * 3)]


_boot = [None]


def _booted() -> float:
    """When Windows started, from Windows itself and asked once. A process's start in /proc counts from here, and the app knows
    a process by its number and this start: it must not move with the clock."""
    if _boot[0] is None:
        t = (ctypes.c_int64 * 6)()                         # SYSTEM_TIMEOFDAY_INFORMATION, the start is its first
        if _nt.NtQuerySystemInformation(3, t, ctypes.sizeof(t), None):
            raise OSError(errno.EIO, "Windows does not say when it started")
        _boot[0] = t[0] / 1e7 - _EPOCH
    return _boot[0]


def _status() -> _STATUS:
    m = _STATUS(cb=ctypes.sizeof(_STATUS))
    if not win.k32.GlobalMemoryStatusEx(ctypes.byref(m)):
        raise win.error()
    return m


class _PAGEFILE(ctypes.Structure):
    _fields_ = [("Next", _U), ("Total", _U), ("InUse", _U), ("Peak", _U), ("Name", _USTR)]


CreateMemoryResourceNotification = win.fn("CreateMemoryResourceNotification", win.H, ctypes.c_int)
QueryMemoryResourceNotification = win.fn("QueryMemoryResourceNotification", win.B, win.H, ctypes.POINTER(win.B))
_low = [None]
GIB = 1 << 30


def _short() -> bool:
    """Windows' own word that its memory runs low."""
    if _low[0] is None:
        _low[0] = CreateMemoryResourceNotification(0) or None
    said = win.B()
    return bool(_low[0] and QueryMemoryResourceNotification(_low[0], ctypes.byref(said)) and said.value)


def _pagefiles() -> dict[str, tuple[int, int]]:
    """{drive: (size, free)} of each page file, in bytes."""
    buf, out, off = ctypes.create_string_buffer(1 << 14), {}, 0
    if _nt.NtQuerySystemInformation(18, buf, len(buf), None):
        return {}
    while True:
        e = _PAGEFILE.from_buffer(buf, off)
        name = ctypes.wstring_at(e.Name.Buffer, e.Name.Length // 2) if e.Name.Buffer else ""
        if e.Total:                                        # "\\??\\C:\\pagefile.sys"
            size, free = out.get(name[4:6].upper(), (0, 0))
            out[name[4:6].upper()] = (size + e.Total * PAGE, free + (e.Total - e.InUse) * PAGE)
        if not e.Next:
            return out
        off += e.Next


def growth(entries: list[str], total: int, now: dict[str, int], disk) -> int:
    """How much the page files can still grow. `entries`: Windows' own list, each "C:\\pagefile.sys LEAST MOST" in MB, with 0 0 or without
    numbers where Windows chooses: then up to three times the memory, at least 4 GB, and an eighth of the disk at most. A file never
    takes more than half of what is free there. `now`: {drive: its size}; `disk(drive)`: (all, free)."""
    more = 0
    for entry in entries:
        path, *sizes = entry.strip().rsplit(" ", 2) if entry.strip()[-1:].isdigit() else [entry.strip()]
        drive = path[:2].upper()
        for d in ([drive] if drive != "?:" else list(now) or ["C:"]):
            try:
                size, free = disk(d)
            except OSError:
                continue
            most = int(sizes[1]) << 20 if len(sizes) == 2 and sizes[1].isdigit() else 0
            most = most or min(max(3 * total, 4 * GIB), size // 8)
            more += max(0, min(most - now.get(d, 0), free // 2))
    return more


def _can_grow(total: int, now: dict[str, int]) -> int:
    import shutil
    import winreg
    try:
        with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, r"SYSTEM\CurrentControlSet\Control\Session Manager\Memory Management") as k:
            entries = winreg.QueryValueEx(k, "PagingFiles")[0]
    except OSError:
        return 0
    return growth([e for e in entries if e.strip()], total, now, lambda d: shutil.disk_usage(d + "\\")[::2])


_grow = {"at": None, "bytes": 0}


def machine(root: int) -> dict:
    """What decides whether this computer runs out of memory, in bytes. `free`: what Windows can give at once, files it only remembers
    included. `others`: what programs other than `root`, those it started and the app's job hold for themselves. WSL's virtual machine is
    among it (Windows may move its memory to the page file), any other is not: its memory may be fixed. `pagefile`: room in the page file, `promise`: how much more Windows can promise to programs at
    all, both with what the file can still grow. `short`: Windows says that it runs low."""
    m, files = _status(), _pagefiles()
    if _grow["at"] is None or time.monotonic() - _grow["at"] > 60:
        _grow.update(at=time.monotonic(), bytes=_can_grow(m.total, {d: size for d, (size, _) in files.items()}))
    table = rows()
    from . import procs
    left = win.job_pids(procs._mine[0]) if root == os.getpid() and procs._mine[0] is not None else []
    kids: dict[int, list[int]] = {}
    for r in table.values():
        kids.setdefault(r["ppid"], []).append(r["pid"])
    ours, look = {root, *left}, [root, *left]             # (`left`: a robot's program whose parent has ended is ours as well)
    while look:
        new = [p for p in kids.get(look.pop(), ()) if p not in ours]
        ours.update(new)
        look += new
    others = sum(r["private"] for p, r in table.items() if p not in ours and (r["name"].lower().startswith("vmmemwsl") or not r["name"].lower().startswith("vmmem")))
    return {"total": m.total, "free": m.free, "others": others, "pagefile": sum(free for _, free in files.values()) + _grow["bytes"],
            "promise": m.commit_free + _grow["bytes"], "short": _short()}


def _meminfo() -> str:
    m = _status()
    swap, swap_free = max(0, m.commit - m.total), max(0, min(m.commit - m.total, m.commit_free - m.free))
    return "".join(f"{k + ':':<16}{int(v) // 1024} kB\n" for k, v in (
        ("MemTotal", m.total), ("MemFree", m.free), ("MemAvailable", m.free), ("Buffers", 0), ("Cached", 0),
        ("SwapCached", 0), ("Shmem", 0), ("SwapTotal", swap), ("SwapFree", swap_free)))


def _cpu() -> str:
    idle, kernel, user = ctypes.c_uint64(), ctypes.c_uint64(), ctypes.c_uint64()
    win.k32.GetSystemTimes(ctypes.byref(idle), ctypes.byref(kernel), ctypes.byref(user))
    t = lambda v: int(v / 1e7 * CLK)  # noqa: E731 (the kernel's time counts the idle time too)
    return (f"cpu  {t(user.value)} 0 {t(kernel.value - idle.value)} {t(idle.value)} 0 0 0 0 0 0\n"
            f"btime {int(_booted())}\n")


_load = {"at": 0.0, "busy": None, "avg": [0.0, 0.0, 0.0]}


def _loadavg() -> str:
    """Windows keeps no load average. This one is made of the processors' use between two readings, so it is 0 at the
    first and becomes right with use."""
    import math
    f = _cpu().split()
    busy, now = (int(f[1]) + int(f[3])) / CLK, time.monotonic()
    if _load["busy"] is not None and now - _load["at"] >= 0.5:
        span = now - _load["at"]
        used = (busy - _load["busy"]) / span
        _load["avg"] = [a + (used - a) * (1 - math.exp(-span / over)) for a, over in zip(_load["avg"], (60, 300, 900))]
    if _load["busy"] is None or now - _load["at"] >= 0.5:
        _load.update(at=now, busy=busy)
    return " ".join(f"{a:.2f}" for a in _load["avg"]) + " 1/1 1\n"


# ---- connections

_ip = [None]
_STATES = "07 07 0A 02 03 01 04 05 08 0B 09 06 07".split()    # Linux's number for each of Windows' (1 to 12)


def _tcp() -> str:
    """/proc/net/tcp: IPv4, with the uid and, as the inode, the pid. hcb_community/peers.py refuses other users by it."""
    if _ip[0] is None:
        _ip[0] = ctypes.WinDLL("iphlpapi")
    size, buf = win.D(0), None
    while True:                                            # the table may grow between two calls
        e = _ip[0].GetExtendedTcpTable(buf, ctypes.byref(size), 0, 2, 5, 0)       # IPv4, every state, with the pid
        if e == 0 and buf is not None:
            break
        if e not in (0, 122):
            raise OSError(None, ctypes.FormatError(e).strip(), None, e)
        size.value += 4096
        buf = ctypes.create_string_buffer(size.value)
    uids, out = {0: 1}, ["  sl  local_address rem_address   st tx_queue rx_queue tr tm->when retrnsmt   uid  timeout inode"]
    n = struct.unpack_from("<I", buf)[0]
    port = lambda v: (v & 0xFF) << 8 | v >> 8 & 0xFF  # noqa: E731
    for i, (st, a, ap, b, bp, pid) in enumerate(struct.iter_unpack("<6I", buf[4:4 + 24 * n])):
        if pid not in uids:
            uids[pid] = 0 if _trusted(pid) else 1          # os.getuid() (hooks.py)
        out.append(f"{i:4d}: {a:08X}:{port(ap):04X} {b:08X}:{port(bp):04X} {_STATES[min(st, 12)]} 0:0 0:0 0 {uids[pid]} 0 {pid}")
    return "\n".join(out) + "\n"


def _trusted(pid: int) -> bool:
    """The member's own program, or the system's. When Windows does not say whose it is (a browser that locks itself in, or
    one started as administrator), it is the member's if it runs in the member's own session: another account that is
    signed in has a session of its own, and services have number 0."""
    who = win.owner(pid)
    if who is not None:
        return who in (win.sid(), "S-1-5-18")
    all_ = rows() if pid in rows() else rows(True)
    session = lambda p: all_.get(p, {}).get("session", 0)  # noqa: E731
    return session(pid) != 0 and session(pid) == session(os.getpid())


# ---- as files

def _missing(p) -> FileNotFoundError:
    return FileNotFoundError(errno.ENOENT, "No such file or directory", p)


_TCP = ["net", "tcp"]


def _parts(p: str) -> list[str]:
    return [x for x in p.replace("\\", "/").split("/") if x]


def named(p: str) -> bool:
    """Whether a path is one of this module's: /proc and below. /sys has nothing here, and says so."""
    q = _parts(p)
    return bool(q) and (q[0] == "proc" or q[:2] == ["sys", "fs"])


def is_dir(p: str) -> bool:
    q = _parts(p)
    return q == ["proc"] or (len(q) == 2 and (q[1] == "self" or q[1].isdigit()))


def exists(p: str) -> bool:
    q = _parts(p)
    if q[0] != "proc" or len(q) > 3:
        return False
    if len(q) == 1 or q[1:] == _TCP:
        return True
    if q[1] not in ("self", *_OF_ALL) and not (q[1].isdigit() and int(q[1]) in rows() and not _ended(int(q[1]))):
        return False
    return len(q) == 2 or (q[1] not in _OF_ALL and q[2] in _OF_ONE)


def read(p: str) -> bytes:
    q = _parts(p)
    if q[0] != "proc" or not 2 <= len(q) <= 3:
        raise _missing(p)
    if len(q) == 2:
        make = {"meminfo": _meminfo, "stat": _cpu, "loadavg": _loadavg,
                "uptime": lambda: f"{time.time() - _booted():.2f} 0\n"}.get(q[1])
        if make is None:
            raise _missing(p)
        return make().encode()
    if q[1:] == _TCP:
        return _tcp().encode()
    if q[2] not in _OF_ONE or not (q[1] == "self" or q[1].isdigit()):
        raise _missing(p)
    pid = os.getpid() if q[1] == "self" else int(q[1])
    r = _row(pid, p)
    if q[2] == "cmdline":
        return b"".join(a.encode("utf-8", "replace") + b"\0" for a in _argv(pid, p))
    if q[2] == "environ":
        return b"".join(f"{k}={v}".encode("utf-8", "replace") + b"\0" for k, v in _environ(pid, p).items())
    name = r["name"][:-4] if r["name"].lower().endswith(".exe") else r["name"]
    if q[2] == "comm":
        return name.encode() + b"\n"
    if q[2] == "status":
        uid = 1000 if _mine(r) else 1                      # os.geteuid() (hooks.py)
        own = min(r["private"], r["rss"])                  # what is not a file's: the part Linux calls RssAnon
        return (f"Name:\t{name}\nState:\tS (sleeping)\nPid:\t{pid}\nPPid:\t{r['ppid']}\nUid:\t{uid}\t{uid}\t{uid}\t{uid}\n"
                f"VmHWM:\t{r['peak'] // 1024} kB\nVmRSS:\t{r['rss'] // 1024} kB\nRssAnon:\t{own // 1024} kB\n"
                f"RssFile:\t{(r['rss'] - own) // 1024} kB\nRssShmem:\t0 kB\nVmSwap:\t0 kB\n").encode()
    from . import procs
    pg = procs.groups(rows()).get(pid, 0)
    f = [pid, f"({name})", "S", r["ppid"], pg, pg, 0, -1, 0, 0, 0, 0, 0, int(r["user"] * CLK), int(r["kernel"] * CLK), 0, 0,
         20, 0, r["threads"], 0, int(max(0.0, r["create"] - _booted()) * CLK), r["vms"], r["rss"] // PAGE, *[0] * 28]
    return (" ".join(str(x) for x in f) + "\n").encode()


def opened(p: str, mode: str, encoding, errors):
    if any(c in mode for c in "wax+"):
        raise PermissionError(errno.EACCES, "Permission denied", p) if exists(p) else _missing(p)
    raw = io.BytesIO(read(p))
    return raw if "b" in mode else io.TextIOWrapper(raw, encoding=encoding or "utf-8", errors=errors)


def descriptor(p: str, flags: int) -> int:
    if flags & (os.O_WRONLY | os.O_RDWR):
        raise PermissionError(errno.EACCES, "Permission denied", p) if exists(p) else _missing(p)
    data = read(p)
    r, w = os.pipe()                                       # a figure of /proc is far below a pipe's 64 KB
    try:
        os.write(w, data[:60000])
    finally:
        os.close(w)
    return r


def listdir(p: str) -> list[str]:
    if _parts(p) == ["proc"]:
        return [*(str(x) for x in rows() if x), "self", *_OF_ALL]
    if is_dir(p) and exists(p):
        return list(_OF_ONE)
    raise _missing(p)


def stat(p: str):
    if not exists(p):
        raise _missing(p)
    q = _parts(p)
    uid = 0                                                # os.getuid() (hooks.py)
    if len(q) > 1 and q[1].isdigit():
        uid = 0 if _mine(_row(int(q[1]), p)) else 1
    kind = _stat.S_IFDIR | 0o555 if is_dir(p) else _stat.S_IFREG | 0o444
    return os.stat_result((kind, 0, 0, 1, uid, uid, 0, 0, 0, 0))
