"""How much memory this computer can still give, on a computer the member also uses for other things.

The hosted app runs on a machine of its own: there, what no program gives back is used, and robots stop at 93 %. On a personal computer
the memory is nearly always full of programs nobody looks at, and the system moves what they do not use to the page file or to swap as
soon as somebody needs room. Windows then says 97 % and nothing is short. So what can be taken back counts as available here:

- half of what the other programs hold for themselves. Nobody can say how much of it is idle, and the member works with some of it. Half of
  the most they held lately, so that it is not taken again and again from what is left;
- never more than the page file or swap has room for;
- nothing of what the app and its robots hold: that is what the limits are for;
- while the system itself says that it is short of memory: at first the robots go on and nothing heavy starts, after a minute of it only
  what is free counts, as in the hosted app;
- nothing on a Linux whose kernel does not report memory pressure (Red Hat's, unless started with psi=1), or where a limit below the
  computer's memory is set for the app. There the hosted app's rule stays.

macOS has no /proc, so there the app does not know the memory, and never stops a robot for it."""
from __future__ import annotations

import functools
import os
import sys
import time
from typing import Callable

SAID_FROM = 200 * 10 ** 6                              # less than this is not worth a sentence
LASTS_S = 60.0                                         # a shortage that lasts so long stops the robots
HALF_LIFE_S = 1800.0                                   # programs the member closed are forgotten
OWN_S = 5.0                                            # the app's own programs are added up again after so long
_own: dict = {"at": None, "bytes": 0}
_most: dict = {"at": None, "bytes": 0}                 # what the other programs held
_short: dict = {"since": None}
_last = {"back": 0, "end": 0}                        # what can be taken back; what Windows can still promise, where that is less


def _able(free: int, others: int, swap: int, short: bool, total: int, files: int = 0, squeezed: int = 0,
          shared: int = 0, sure: bool = True) -> tuple[int, int]:
    """(what robots can have, how much of it is taken back). `others`: the other programs' own memory, `swap`: where it can go, `squeezed`:
    how much of that is compressed in memory again, `files`: what is given back without that, `shared`: what the app itself adds to the
    answer. Not `sure`: the robots may have grown since their memory was added up, and what they took would look like the others'."""
    now = time.monotonic()
    before = _most["bytes"] * 0.5 ** ((now - _most["at"]) / HALF_LIFE_S) if _most["at"] is not None else 0
    if sure or _most["at"] is None:
        most = max(others, int(before))
        _most.update(at=now, bytes=most)
    else:
        most = int(before)
        others = min(others, most)
    back = max(0, min(others - most // 2, swap))
    back += files - min(back, squeezed) // 2
    if not short:
        _short["since"] = None
        return min(free + back, total), back
    if _short["since"] is None:
        _short["since"] = now
    # (90 % used: under the line where robots stop, and all that is left is the part heavy work never gets)
    able = max(free, min(free + back, total // 10 - shared)) if now - _short["since"] < LASTS_S else min(free + files, total)
    return able, 0


def _windows(mi: dict) -> tuple[int, int]:
    from winposix import procfs
    m = procfs.machine(os.getpid())
    able, back = _able(m["free"], m["others"], m["pagefile"], m["short"], m["total"])
    # Windows promises memory only up to its limit, which grows with the page file. Beyond it a program gets none, whatever is free
    _last["end"] = m["promise"] if m["promise"] < able else 0
    able = min(able, m["promise"])
    return able, min(back, max(0, able - m["free"]))


def _held_by_us(proc: str) -> tuple[int, bool]:
    """(bytes, whether they were added up just now): the app, what it started, and what a robot left running: without the memory of files, which is not in Linux's figure either."""
    from bizbuilder import resources

    from . import isolation, shared
    now = time.monotonic()
    new = _own["at"] is None or now - _own["at"] >= OWN_S
    if new:
        table, ours = resources.proc_table(proc), {os.getpid()}
        for p in (os.getpid(), *isolation.strays(str(shared.home()), os.getpid())):
            ours |= {p, *resources.descendants(table, p)}
        held = [resources.kb_file(f"{proc}/{p}/status") for p in ours]
        _own.update(at=now, bytes=sum(s.get("RssAnon", s.get("VmRSS", 0)) for s in held))
    return _own["bytes"], new


def _zfs(proc: str) -> int:
    """What ZFS keeps of files and gives back. Linux does not count it as available."""
    from bizbuilder import resources
    kept = {}
    for line in (resources._text(f"{proc}/spl/kstat/zfs/arcstats") or "").splitlines():
        f = line.split()
        if len(f) == 3 and f[0] in ("size", "c_min") and f[2].isdigit():
            kept[f[0]] = int(f[2])
    return max(0, kept.get("size", 0) - kept["c_min"]) if "c_min" in kept else 0


def _in_zram(proc: str) -> int:
    """Room in swap that is compressed memory: what goes there still takes about half of its size."""
    from bizbuilder import resources
    rows = [line.split() for line in (resources._text(f"{proc}/swaps") or "").splitlines()[1:]]
    return sum(max(0, int(r[2]) - int(r[3])) * 1024 for r in rows if len(r) > 3 and "/zram" in r[0])


def _linux(proc: str, mi: dict) -> tuple[int, int]:
    from bizbuilder import resources
    free = mi.get("MemAvailable")
    if free is None:
        free = mi.get("MemFree", 0) + mi.get("Buffers", 0) + mi.get("Cached", 0)
    psi = resources.read_psi(f"{proc}/pressure/memory")          # (without it nobody can say that nothing is short)
    short = psi is None or (psi.get("some") or 0) >= resources.PSI_SHORT
    ours, sure = _held_by_us(proc)
    swap = mi.get("SwapFree", 0)
    shared = min(mi.get("Shmem", 0), swap)                       # (the app has already counted on swap for it)
    return _able(free, max(0, mi.get("AnonPages", 0) - ours), swap - shared, short, mi["MemTotal"], files=_zfs(proc),
                 squeezed=_in_zram(proc), shared=shared, sure=sure)


def read_meminfo(app: Callable) -> Callable:
    """The app's one reader of the machine's memory: its watch (resources.memory) and its memory broker (ram.machine) both ask it."""
    @functools.wraps(app)
    def read(proc: str) -> dict[str, int]:
        mi = app(proc)
        if mi.get("MemTotal"):
            try:
                mi["MemAvailable"], _last["back"] = _windows(mi) if sys.platform == "win32" else _linux(proc, mi)
            except (OSError, ValueError):
                _last.update(back=0, end=0)            # what the system said stands
        return mi
    return read


def memory(app: Callable) -> Callable:
    """Beside the figure: why it is lower than the one the system's own task manager shows."""
    @functools.wraps(app)
    def watch(proc: str, cgroot: str) -> dict:
        from bizbuilder import resources
        m = app(proc, cgroot)
        if m.get("source") == "machine" and _last["end"] and m["pct"] >= resources.thresholds()["mem_warn_pct"]:
            m["files_words"] = (f"Windows can give programs only about {resources.fmt_bytes(_last['end'])} more, because its page file cannot grow much further. "
                                "Close programs or free disk space. If you set the size of the page file yourself, let Windows choose it: search for “Adjust the appearance and performance of Windows”, then "
                                "Advanced, Virtual memory.")
        elif m.get("source") == "machine" and _last["back"] >= SAID_FROM:
            m["files_words"] = (f"Your system may show a higher figure. It can take back about {resources.fmt_bytes(_last['back'])} when robots "
                                "need it, so that is not counted here.")
        return m
    return watch
