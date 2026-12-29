"""Machine resources: what the robots run on, and what happens when it runs out."""
from __future__ import annotations

import collections
import os
import pathlib
import re
import threading
import time
import traceback
from typing import Any, Callable

from . import browser, codex_runner, config, db, disk_space, events, orchestrator, scheduler_scripts

GB = 1e9
STOP_REASON = "machine resources exhausted"
PSI_SHORT = 10.0
ACTIVE = ("running", "waiting_data", "needs_user", "limited")
OPTIONS = ["Delete a market", "Pause a market", "Free disk space", "Upgrade for more markets"]
UPGRADE_WORDS = {
    "button": "Upgrade",
    "button_tip": "A bigger plan or machine — more markets in parallel: see it and request it",
    "title": "Upgrade for more markets",
    "intro": "All your markets share this machine. When its memory or disk runs out, every robot stops until "
             "resources are freed.",
    "have": "What you have now",
    "offer_head": "The offer",
    "offer_title": "A bigger plan or machine",
    "offer": "A bigger machine for your businesses: more markets running in parallel, with more memory and disk.",
    "offer_note": "Request it here and HyperC's team gets back to you with what fits and what it costs — nothing is "
                  "charged by asking.",
    "plans_note": "Your plan ({title}) has bigger ones: the machine grows with the plan. Change it in your HyperC "
                  "console — or ask HyperC's team below.",
    "plans": "See the plans ↗",
    "plans_tip": "Your HyperC console's plans (a new tab): a bigger plan comes with a bigger machine",
    "note_label": "Note for HyperC (optional)",
    "note_placeholder": "Optional: anything HyperC should know — e.g. how many markets you want to run at once",
    "request": "Request the upgrade",
    "request_tip": "Send the upgrade request to HyperC's team with a snapshot of this machine's resources — nothing is "
                   "charged by sending it",
    "requested": "Requested",
    "sent_toast": "Upgrade requested — HyperC will get back to you",
    "subject": "Upgrade for more markets (a bigger plan or machine)",
    "section_title": "Upgrade for more markets",
    "section": "A bigger plan or machine: more markets in parallel, with more memory and disk.",
    "section_button": "See the upgrade",
    "section_tip": "See the offer and request the upgrade",
    "choice": "Upgrade (a bigger plan or machine for more markets)",
}
SAMPLE_EVERY = 10.0
HISTORY_POINTS = 360
SIZES_EVERY = 600
SIZES_BUDGET = 60.0
CPU_BUSY_PCT = 90
CLEAR_MEM_POINTS = 5.0
CLEAR_DISK_POINTS = 1.0
CLEAR_DISK_GB = 1.0
CLEAR_DISK_SHARE = 0.05
LOW_NOTICE_EVERY_S = 6 * 3600

DEFAULTS: dict[str, float | int] = {
    "mem_warn_pct": 85.0, "mem_critical_pct": 93.0,
    "disk_warn_gb": 3.0, "disk_warn_pct": 8.0,
    "disk_critical_gb": 1.2, "disk_critical_pct": 4.0,
    "critical_samples": 2,
    "recover_samples": 3,
    "ram_op_max_pct": 75.0,
    "ram_headroom_pct": 10.0,
}
CONTAINER_WARN_SHARE = 0.25
CONTAINER_CRITICAL_SHARE = 0.10


def thresholds() -> dict:
    out = {}
    for k, d in DEFAULTS.items():
        try:
            v = float(db.get_setting(k, d))
        except (TypeError, ValueError):
            v = float(d)
        out[k] = int(v) if isinstance(d, int) else v
    return out


def fmt_bytes(n: float | None) -> str:
    if n is None:
        return "—"
    n = float(n)
    for unit, size in (("TB", 1e12), ("GB", 1e9), ("MB", 1e6), ("KB", 1e3)):
        if abs(n) >= size:
            v = n / size
            return f"{v:.1f} {unit}" if v < 100 else f"{v:.0f} {unit}"
    return f"{n:.0f} B"



def _text(path: str | os.PathLike) -> str | None:
    try:
        with open(path, encoding="utf-8", errors="replace") as fh:
            return fh.read()
    except OSError:
        return None


def _int_file(path: str | os.PathLike) -> int | None:
    s = (_text(path) or "").strip()
    try:
        return int(s) if s and s != "max" else None
    except ValueError:
        return None


def _kv_file(path: str | os.PathLike) -> dict[str, int]:
    out: dict[str, int] = {}
    for line in (_text(path) or "").splitlines():
        parts = line.split()
        if len(parts) == 2:
            try:
                out[parts[0]] = int(parts[1])
            except ValueError:
                pass
    return out


def read_cpu_times(proc: str) -> tuple[int, int] | None:
    """(total, idle) jiffies from the aggregate line of /proc/stat."""
    for line in (_text(f"{proc}/stat") or "").splitlines():
        if line.startswith("cpu "):
            v = [int(x) for x in line.split()[1:]]
            if len(v) < 4:
                return None
            return sum(v[:8]), v[3] + (v[4] if len(v) > 4 else 0)
    return None


def cpu_pct(prev: tuple[int, int] | None, cur: tuple[int, int] | None) -> float | None:
    if not prev or not cur:
        return None
    dt = cur[0] - prev[0]
    if dt <= 0:
        return None
    return max(0.0, min(100.0, 100.0 * (1 - (cur[1] - prev[1]) / dt)))


def read_loadavg(proc: str) -> list[float] | None:
    try:
        return [float(x) for x in (_text(f"{proc}/loadavg") or "").split()[:3]] or None
    except ValueError:
        return None


def read_meminfo(proc: str) -> dict[str, int]:
    """/proc/meminfo in bytes."""
    out: dict[str, int] = {}
    for line in (_text(f"{proc}/meminfo") or "").splitlines():
        key, _, rest = line.partition(":")
        parts = rest.split()
        if parts:
            try:
                out[key.strip()] = int(parts[0]) * (1024 if len(parts) > 1 and parts[1] == "kB" else 1)
            except ValueError:
                pass
    return out


def kb_file(path: str | os.PathLike) -> dict[str, int]:
    out: dict[str, int] = {}
    for line in (_text(path) or "").splitlines():
        k, _, rest = line.partition(":")
        f = rest.split()
        if len(f) == 2 and f[1] == "kB":
            try:
                out[k.strip()] = int(f[0]) * 1024
            except ValueError:
                pass
    return out


def cgroup_pids(cgdir: str | os.PathLike) -> list[int] | None:
    """The processes of a cgroup and of every cgroup below it (cgroup.procs lists a cgroup's own only); None when none of its lists can be read."""
    out: list[int] = []
    found = False
    for root, _dirs, _files in os.walk(cgdir):
        txt = _text(os.path.join(root, "cgroup.procs"))
        if txt is None:
            continue
        found = True
        out += [int(x) for x in txt.split() if x.isdigit()]
    return out if found else None


SWAP_PSS_MIN = 1_000_000
SWAP_PSS_TTL = 30.0
_swap_pss: dict[tuple[str, int], tuple[int, int, float]] = {}


def own_swap(proc: str, pid: int) -> int:
    sw = kb_file(f"{proc}/{pid}/status").get("VmSwap", 0)
    if sw < SWAP_PSS_MIN:
        return sw
    now = time.time()
    hit = _swap_pss.get((proc, pid))
    if hit and hit[0] == sw and now - hit[2] < SWAP_PSS_TTL:
        return hit[1]
    pss = kb_file(f"{proc}/{pid}/smaps_rollup").get("SwapPss")
    out = sw if pss is None else pss
    if len(_swap_pss) > 4000:
        for k in [k for k, v in _swap_pss.items() if now - v[2] >= SWAP_PSS_TTL]:
            _swap_pss.pop(k, None)
    _swap_pss[(proc, pid)] = (sw, out, now)
    return out


FILES_SHOWN = 100e6


def files_in_memory(proc: str, cgdir: str | None, *, stat: dict, swap: int | None, swap_max: int | None,
                    mi: dict) -> dict:
    total = swap or 0
    pids = cgroup_pids(cgdir) if cgdir else None
    if pids is None:
        own = total
    else:
        own = sum(own_swap(proc, p) for p in pids)
        own = min(own, total) if swap is not None else own
    files_swap = max(0, total - own - stat.get("swapcached", 0))
    files_ram = stat.get("shmem", 0)
    room = mi.get("SwapFree", 0)
    if swap_max is not None:
        room = min(room, max(0, swap_max - total))
    return {"own_swap": own, "files_ram": files_ram, "files_swap": files_swap, "files": files_ram + files_swap,
            "stuck": max(0, files_ram - room)}


def files_words(files: int | float | None, swap: int | float | None = None) -> str:
    """The files in tmpfs in a sentence ('' under FILES_SHOWN): what the member and the robots read."""
    if not files or files < FILES_SHOWN:
        return ""
    where = (" (" + fmt_bytes(swap) + " of it in swap)") if swap and swap >= 1e6 else ""
    return (f"{fmt_bytes(files)} of files in /tmp held in memory/swap{where} — /tmp is memory on this machine; no "
            "program holds them, so they are not counted as memory in use, but they fill the swap. Robots write "
            "scratch files to their business's own temp folder ($TMPDIR, on disk) instead.")


def read_psi(path: str | os.PathLike) -> dict | None:
    out: dict[str, float] = {}
    for line in (_text(path) or "").splitlines():
        f = line.split()
        if f and f[0] in ("some", "full"):
            for kv in f[1:]:
                k, _, v = kv.partition("=")
                if k == "avg10":
                    try:
                        out[f[0]] = float(v)
                    except ValueError:
                        pass
    return out or None


def self_cgroup(proc: str) -> str | None:
    for line in (_text(f"{proc}/self/cgroup") or "").splitlines():
        hid, _, rest = line.partition(":")
        _, _, path = rest.partition(":")
        if hid == "0":
            return path.strip()
    return None


def cgroup_memory(cgroot: str, rel: str | None) -> dict | None:
    """Memory of the nearest cgroup (the app's own, else an ancestor) that has a limit; None when nothing above this process limits memory."""
    if rel is None:
        return None
    parts = [p for p in rel.strip("/").split("/") if p]
    leaf = os.path.join(cgroot, *parts)
    for i in range(len(parts), -1, -1):
        d = os.path.join(cgroot, *parts[:i])
        mx, high = _int_file(os.path.join(d, "memory.max")), _int_file(os.path.join(d, "memory.high"))
        limit = mx if mx is not None else high
        if limit is None:
            continue
        cur = _int_file(os.path.join(d, "memory.current"))
        if cur is None:
            return None
        stat = _kv_file(os.path.join(d, "memory.stat"))
        ev = _kv_file(os.path.join(leaf, "memory.events")) or _kv_file(os.path.join(d, "memory.events"))
        return {"dir": d, "current": cur, "limit": limit, "max": mx, "high": high, "stat": stat,
                "inactive_file": stat.get("inactive_file", 0), "oom_kill": ev.get("oom_kill"),
                "swap": _int_file(os.path.join(d, "memory.swap.current")),
                "swap_max": _int_file(os.path.join(d, "memory.swap.max")),
                "psi": read_psi(os.path.join(d, "memory.pressure"))}
    return None


def memory(proc: str, cgroot: str) -> dict:
    """Used vs the effective limit: the app's cgroup (systemd unit) when one limits it below the machine's RAM, else the machine."""
    mi = read_meminfo(proc)
    total = mi.get("MemTotal") or 0
    swap_total, swap_free = mi.get("SwapTotal", 0), mi.get("SwapFree", 0)
    rel = self_cgroup(proc)
    cg = cgroup_memory(cgroot, rel)
    if cg and (not total or cg["limit"] < total):
        f = files_in_memory(proc, cg["dir"], stat=cg["stat"], swap=cg["swap"], swap_max=cg["swap_max"], mi=mi)
        used = max(0, cg["current"] - cg["inactive_file"] - f["files_ram"]) + f["stuck"]
        sw_max = cg["swap_max"] if cg["swap_max"] is not None else swap_total
        swap = f["own_swap"]
        psi = cg.get("psi")
        counted = swap if psi is None or (psi.get("some") or 0) >= PSI_SHORT else 0
        return {"source": "cgroup", "used": used, "limit": cg["limit"], "pct": 100.0 * (used + counted) / cg["limit"],
                "high": cg["high"], "max": cg["max"], "machine_total": total, "oom_kill": cg["oom_kill"],
                "swap_used": cg["swap"] if cg["swap"] is not None else swap_total - swap_free,
                "swap_total": min(sw_max, swap_total) if swap_total else sw_max or 0,
                "swap_counted": counted, "footprint": used + swap, "psi": psi,
                "files": f["files"], "files_swap": f["files_swap"],
                "files_words": files_words(f["files"], f["files_swap"])}
    avail = mi.get("MemAvailable")
    if avail is None:
        avail = mi.get("MemFree", 0) + mi.get("Buffers", 0) + mi.get("Cached", 0)
    shmem = mi.get("Shmem", 0)
    stuck = max(0, shmem - swap_free)
    used = max(0, total - avail - shmem + stuck)
    leaf_events = os.path.join(cgroot, *[p for p in (rel or "").strip("/").split("/") if p], "memory.events")
    oom = cg["oom_kill"] if cg else (_kv_file(leaf_events).get("oom_kill") if rel is not None else None)
    return {"source": "machine", "used": used, "limit": total, "pct": 100.0 * used / total if total else 0.0,
            "high": None, "max": None, "machine_total": total, "oom_kill": oom,
            "swap_used": swap_total - swap_free, "swap_total": swap_total, "swap_counted": 0, "footprint": used,
            "files": 0, "files_swap": 0, "files_words": ""}


def cpu_cores(cgroot: str, rel: str | None) -> float:
    n = float(len(os.sched_getaffinity(0)) if hasattr(os, "sched_getaffinity") else (os.cpu_count() or 1))
    parts = [p for p in (rel or "").strip("/").split("/") if p]
    for i in range(len(parts), -1, -1):
        q = (_text(os.path.join(cgroot, *parts[:i], "cpu.max")) or "").split()
        if len(q) == 2 and q[0] != "max":
            try:
                n = min(n, int(q[0]) / int(q[1]))
            except (ValueError, ZeroDivisionError):
                pass
    return n


def measure_disks(paths: list, statvfs: Callable | None = None) -> list[dict]:
    """The disk rows the app watches: one per filesystem (disks), the app home's being the workspace's own storage in a member container (disk_space.apply — statvfs there is the shared host volume)."""
    return disk_space.apply(disks(paths) if statvfs is None else disks(paths, statvfs))


def disks(paths: list, statvfs: Callable = os.statvfs) -> list[dict]:
    """One row per filesystem (paths on the same device are merged)."""
    out: dict[Any, dict] = {}
    for p in paths:
        try:
            dev = os.stat(p).st_dev
            v = statvfs(p)
        except OSError:
            continue
        if dev in out:
            out[dev]["paths"].append(str(p))
            continue
        total, free = v.f_blocks * v.f_frsize, v.f_bavail * v.f_frsize
        out[dev] = {"paths": [str(p)], "total": total, "free": free,
                    "pct_free": 100.0 * free / total if total else 0.0,
                    "pct_used": 100.0 * (1 - free / total) if total else 0.0}
    return list(out.values())



def proc_entry(proc: str, pid: int | str) -> tuple[int, int, str] | None:
    """(ppid, process group, comm) of one process; None when it is gone."""
    s = _text(f"{proc}/{pid}/stat")
    if not s or ")" not in s:
        return None
    r = s.rfind(")")
    f = s[r + 2:].split()
    try:
        return int(f[1]), int(f[2]), s[s.find("(") + 1:r]
    except (IndexError, ValueError):
        return None


def proc_table(proc: str, pids: list[int] | None = None) -> dict[int, tuple[int, int, str]]:
    """pid → (ppid, process group, comm) for every process (or only `pids`)."""
    out: dict[int, tuple[int, int, str]] = {}
    if pids is None:
        try:
            pids = [int(n) for n in os.listdir(proc) if n.isdigit()]
        except OSError:
            return out
    for pid in pids:
        e = proc_entry(proc, pid)
        if e:
            out[int(pid)] = e
    return out


def rss(proc: str, pid: int) -> int:
    for line in (_text(f"{proc}/{pid}/status") or "").splitlines():
        if line.startswith("VmRSS:"):
            try:
                return int(line.split()[1]) * 1024
            except (IndexError, ValueError):
                return 0
    return 0


def cmdline(proc: str, pid: int) -> list[str]:
    return [a for a in (_text(f"{proc}/{pid}/cmdline") or "").split("\0") if a]


def browser_profile_re(browser_root: str) -> re.Pattern:
    root = re.escape(str(browser_root).rstrip(os.sep) + os.sep)
    return re.compile(r"(?:^|\s)--user-data-dir=" + root + r"([^/\s]+)(?:/[^/\s]+)?(?:\s|$)")


def descendants(table: dict, root: int) -> set[int]:
    kids: dict[int, list[int]] = collections.defaultdict(list)
    for pid, (ppid, _, _) in table.items():
        kids[ppid].append(pid)
    out: set[int] = set()
    stack = [root]
    while stack:
        for c in kids.get(stack.pop(), ()):
            if c not in out:
                out.add(c)
                stack.append(c)
    return out


def account_processes(proc: str, app_pid: int, runs: dict, browser_root: str) -> dict:
    table = proc_table(proc)
    tree = descendants(table, app_pid)
    claimed: set[int] = set()
    out = {"app_rss": rss(proc, app_pid), "runs": {}, "by_business": {}, "other_rss": 0, "processes": len(tree) + 1}

    def entry(bid):
        return out["by_business"].setdefault(bid or "", {"robots": 0, "robot_rss": 0, "browser": False,
                                                         "browser_rss": 0})

    for rid, (pid, bid) in runs.items():
        if not pid or pid not in table:
            continue
        grp = ({p for p, (_, pg, _) in table.items() if pg == pid} | {pid} | descendants(table, pid)) - claimed
        claimed |= grp
        n = sum(rss(proc, p) for p in grp)
        out["runs"][rid] = n
        e = entry(bid)
        e["robots"] += 1
        e["robot_rss"] += n
    on_profile = browser_profile_re(browser_root)
    for pid in sorted(tree):
        if pid in claimed:
            continue
        m = on_profile.search(" ".join(cmdline(proc, pid)))
        if not m:
            continue
        bid = m.group(1)
        grp = ({pid} | descendants(table, pid)) - claimed
        claimed |= grp
        e = entry(bid)
        e["browser"] = True
        e["browser_rss"] += sum(rss(proc, p) for p in grp)
    root = str(browser_root).rstrip(os.sep) + os.sep
    for pid in sorted(tree - claimed):
        args = cmdline(proc, pid)
        arg = next((args[i + 1] for i, a in enumerate(args[:-1]) if a == "-auth" and args[i + 1].startswith(root)),
                   None)
        if not arg:
            continue
        grp = ({pid} | descendants(table, pid)) - claimed
        claimed |= grp
        e = entry(arg[len(root):].split(os.sep)[0])
        e["browser_rss"] += sum(rss(proc, p) for p in grp)
    out["other_rss"] = sum(rss(proc, p) for p in tree - claimed)
    return out



def du(path: str | os.PathLike, deadline: float) -> tuple[int, int, bool]:
    """(bytes on disk, entries, partial) of a tree, stopping at `deadline` (time.monotonic)."""
    total = files = 0
    try:
        st = os.lstat(path)
    except OSError:
        return 0, 0, False
    if not os.path.isdir(path) or os.path.islink(path):
        return getattr(st, "st_blocks", 0) * 512 or st.st_size, 1, False
    stack = [os.fspath(path)]
    while stack:
        if time.monotonic() > deadline:
            return total, files, True
        try:
            it = os.scandir(stack.pop())
        except OSError:
            continue
        with it:
            for e in it:
                try:
                    s = e.stat(follow_symlinks=False)
                    total += getattr(s, "st_blocks", 0) * 512 or s.st_size
                    files += 1
                    if e.is_dir(follow_symlinks=False):
                        stack.append(e.path)
                except OSError:
                    pass
    return total, files, False


_sizes: dict[str, Any] = {"at": 0.0, "items": {}, "running": False}
_sizes_lock = threading.Lock()


def app_dirs() -> dict[str, tuple[str, pathlib.Path]]:
    """The app's own data next to the business folders: key → (label, path)."""
    from . import maintenance, p34_request, ram
    return {"trash": (f"Trash (deleted markets and past menus, {maintenance.trash_keep_words()})", config.TRASH_DIR),
            "codex": ("Robot conversations (rollouts)", config.CODEX_HOME),
            "agents": ("Your own agents' homes (their conversations and settings)", config.HOME / "agents"),
            "browser": ("Browser profiles", config.HOME / "browser"),
            "screenshots": ("Screenshots", config.SHOTS_DIR),
            "logs": ("Robot logs", config.LOG_DIR),
            "reviews": ("Senior review dossiers", config.HOME / "reviews"),
            "scratch": (f"Robots' scratch files (their temp folder, kept {ram.SCRATCH_KEEP_DAYS} days)",
                        pathlib.Path(ram.scratch_root())),
            "p34_requests": ("Prepared P34 requests (what was sent to P34, kept while in use)", p34_request.root()),
            "maintenance": ("Maintenance (its manual)", config.HOME / "maintenance"),
            "identity": ("Company documents (encrypted)", config.HOME / "identity"),
            "db": ("App database", config.DB_PATH)}


def _walk_sizes() -> None:
    deadline = time.monotonic() + SIZES_BUDGET
    items: dict[str, dict] = {}
    try:
        targets = [(f"b:{b['id']}", b["folder"]) for b in db.businesses()]
        targets += [(k, p) for k, (_, p) in app_dirs().items()]
        for key, path in targets:
            n, files, partial = du(path, deadline)
            if key == "db":
                for extra in ("-wal", "-shm"):
                    n += du(str(path) + extra, deadline)[0]
            items[key] = {"bytes": n, "files": files, "partial": partial, "at": time.time()}
        if config.TRASH_DIR.is_dir() and "trash" in items:
            items["trash"]["entries"] = sum(1 for _ in config.TRASH_DIR.iterdir())
    except Exception:
        traceback.print_exc()
    finally:
        with _sizes_lock:
            _sizes.update(at=time.time(), items=items or _sizes["items"], running=False)


def refresh_sizes(wait: float = 0.0) -> None:
    """Walk the folders in the background, at most every SIZES_EVERY (sooner after invalidate_sizes); `wait` > 0 blocks up to that long for the result."""
    with _sizes_lock:
        start = not _sizes["running"] and time.time() - _sizes["at"] >= SIZES_EVERY
        if start:
            _sizes["running"] = True
            t = threading.Thread(target=_walk_sizes, daemon=True, name="ops-du")
    if start:
        t.start()
        if wait > 0:
            t.join(wait)


def sizes() -> dict:
    with _sizes_lock:
        return {"at": _sizes["at"], "running": _sizes["running"], "items": dict(_sizes["items"])}


def sizes_stale() -> bool:
    """A business without a size yet, or a trash that changed (a market was just deleted)."""
    items = sizes()["items"]
    if not items:
        return True
    if any(f"b:{b['id']}" not in items for b in db.businesses()):
        return True
    try:
        n = sum(1 for _ in config.TRASH_DIR.iterdir())
    except OSError:
        n = 0
    return n != (items.get("trash") or {}).get("entries", 0)


def invalidate_sizes() -> None:
    with _sizes_lock:
        _sizes["at"] = 0.0



class Sampler:
    """Reads one sample."""

    def __init__(self, proc: str = "/proc", cgroot: str = "/sys/fs/cgroup", paths: list | None = None,
                 statvfs: Callable = os.statvfs, app_pid: int | None = None):
        self.proc, self.cgroot, self.paths, self.statvfs = proc, cgroot, paths, statvfs
        self.app_pid = app_pid or os.getpid()
        self._cpu_prev: tuple[int, int] | None = None

    def disk_paths(self) -> list:
        if self.paths is not None:
            return self.paths
        ps = [config.HOME, config.WORKDIR]
        if os.path.isdir("/workspace"):
            ps.append(pathlib.Path("/workspace"))
        return ps

    def take(self, runs: dict | None = None) -> dict:
        if self._cpu_prev is None:
            self._cpu_prev = read_cpu_times(self.proc)
            time.sleep(0.25)
        cur = read_cpu_times(self.proc)
        pct = cpu_pct(self._cpu_prev, cur)
        self._cpu_prev = cur
        rel = self_cgroup(self.proc)
        s = {"t": time.time(),
             "cpu": {"pct": pct, "load": read_loadavg(self.proc), "cores": cpu_cores(self.cgroot, rel)},
             "mem": memory(self.proc, self.cgroot),
             "disks": measure_disks(self.disk_paths(), self.statvfs)}
        if runs is not None:
            s["procs"] = account_processes(self.proc, self.app_pid, runs, str(config.HOME / "browser"))
        return s


SAMPLER = Sampler()


def _live_runs() -> dict:
    alive = set(codex_runner.running())
    if not alive:
        return {}
    marks = ",".join("?" for _ in alive)
    return {r["id"]: (r["pid"], r["business_id"]) for r in
            db.q(f"SELECT id, pid, business_id FROM runs WHERE id IN ({marks})", list(alive))}



def disk_lines(d: dict, th: dict) -> tuple[float, float]:
    warn = th.get("disk_warn_gb", DEFAULTS["disk_warn_gb"]) * GB
    crit = th.get("disk_critical_gb", DEFAULTS["disk_critical_gb"]) * GB
    total = d.get("total") or 0
    if disk_space.is_container(d) and total > 0:
        warn, crit = min(warn, CONTAINER_WARN_SHARE * total), min(crit, CONTAINER_CRITICAL_SHARE * total)
    return warn, crit


def free_lines(d: dict, th: dict) -> tuple[float, float]:
    warn, crit = disk_lines(d, th)
    total = float(d.get("total") or 0)
    return max(warn, total * th["disk_warn_pct"] / 100), max(crit, total * th["disk_critical_pct"] / 100)


def disk_level(d: dict, th: dict) -> str:
    warn, crit = disk_lines(d, th)
    if d["free"] < crit or d["pct_free"] < th["disk_critical_pct"]:
        return "critical"
    if d["free"] < warn or d["pct_free"] < th["disk_warn_pct"]:
        return "warn"
    return "ok"


def leaves_room(left: float, u: Any, th: dict | None = None) -> bool:
    th = th or thresholds()
    total = max(getattr(u, "total", 0) or 0, 1)
    warn, _ = disk_lines({"total": total, "source": getattr(u, "source", None)}, th)
    return left >= warn and left / total * 100 >= th["disk_warn_pct"]


RANK = {"ok": 0, "warn": 1, "critical": 2}


def levels(s: dict, th: dict) -> dict:
    """Instantaneous level per metric (CPU: display only)."""
    m = s["mem"]["pct"]
    mem = "critical" if m >= th["mem_critical_pct"] else "warn" if m >= th["mem_warn_pct"] else "ok"
    worst = None
    for d in s["disks"]:
        d["level"] = disk_level(d, th)
        d["warn_free"], d["critical_free"] = free_lines(d, th)
        if disk_space.is_container(d):
            d["words"] = disk_space.words(d, (d["warn_free"], d["critical_free"]))
        if worst is None or (RANK[d["level"]], -d["pct_free"]) > (RANK[worst["level"]], -worst["pct_free"]):
            worst = d
    c = s["cpu"]
    busy = (c["pct"] or 0) >= CPU_BUSY_PCT or bool(c["load"] and c["cores"] and c["load"][0] > 2 * c["cores"])
    return {"cpu": "warn" if busy else "ok", "mem": mem, "disk": worst["level"] if worst else "ok", "worst_disk": worst}


class Monitor:
    """Consecutive-sample logic: memory must stay critical `critical_samples` samples in a row (a new OOM kill counts at once); disk is critical at once."""

    def __init__(self) -> None:
        self.mem_hot = 0
        self.ok = 0
        self.clear = 0
        self.oom: int | None = None

    def step(self, s: dict, th: dict) -> dict:
        lv = levels(s, th)
        oom = s["mem"].get("oom_kill")
        new_oom = self.oom is not None and oom is not None and oom > self.oom
        if oom is not None:
            self.oom = oom
        self.mem_hot = self.mem_hot + 1 if lv["mem"] == "critical" else 0
        crit = []
        if self.mem_hot >= th["critical_samples"] or new_oom:
            crit.append("memory")
        if lv["disk"] == "critical":
            crit.append("disk")
        return {"levels": lv, "critical": crit, "new_oom": new_oom}


MON = Monitor()
_history: collections.deque = collections.deque(maxlen=HISTORY_POINTS)
_last: dict[str, Any] = {"at": 0.0, "sample": None, "level": None}
_lock = threading.Lock()
_pause_lock = threading.RLock()


def state() -> dict:
    return db.get_setting("resource_state", {}) or {}


def paused() -> bool:
    return bool(state().get("paused"))


def sample(force: bool = False) -> dict | None:
    """The latest sample, taking a new one when the last is older than SAMPLE_EVERY."""
    if not force and _last["sample"] is not None and time.time() - _last["at"] < SAMPLE_EVERY - 1:
        return _last["sample"]
    if not _lock.acquire(blocking=_last["sample"] is None):
        return _last["sample"]
    try:
        s = SAMPLER.take(_live_runs())
        r = MON.step(s, thresholds())
        s["levels"] = {k: v for k, v in r["levels"].items() if k != "worst_disk"}
        s["disk"] = r["levels"]["worst_disk"]
        s["critical"], s["new_oom"] = r["critical"], r["new_oom"]
        _history.append({"t": round(s["t"]), "cpu": None if s["cpu"]["pct"] is None else round(s["cpu"]["pct"], 1),
                         "mem": round(s["mem"]["pct"], 1), "disk": round(s["disk"]["pct_used"], 1) if s["disk"] else None})
        _last.update(at=s["t"], sample=s)
        try:
            evaluate(s)
        except Exception:
            events.emit("error", "resource check failed:\n" + traceback.format_exc()[-1500:])
    finally:
        _lock.release()
    return s


def machine_level(s: dict | None = None, st: dict | None = None) -> str:
    st = state() if st is None else st
    if st.get("paused"):
        return "critical"
    s = s or _last["sample"]
    if not s:
        return "ok"
    return "warn" if max(RANK[s["levels"]["mem"]], RANK[s["levels"]["disk"]]) >= 1 else "ok"


def evaluate(s: dict) -> None:
    """Pause on critical, recover after `recover_samples` clean samples, keep the pause in force while it lasts, and tell the UI when the level moves."""
    if not guard_on():
        return
    th = thresholds()
    st = state()
    if s["critical"]:
        MON.ok = 0
        if not st.get("paused"):
            enter_pause(s["critical"], s)
        elif set(s["critical"]) - set(st.get("metrics") or []):
            st["metrics"] = sorted(set(st.get("metrics") or []) | set(s["critical"]))
            st["reason"] = reason_text(st["metrics"], s)
            db.set_setting("resource_state", st)
    elif st.get("paused"):
        keys = {"memory": "mem", "disk": "disk"}
        clean = all(s["levels"][keys[m]] == "ok" for m in (st.get("metrics") or ["memory", "disk"]) if m in keys)
        MON.ok = MON.ok + 1 if clean and not s["new_oom"] else 0
        if MON.ok >= th["recover_samples"]:
            exit_pause("the machine recovered: back under the warning level for "
                       f"{th['recover_samples']} checks in a row")
    if paused():
        enforce()
    if s["levels"]["disk"] != "ok":
        from . import p34_request
        p34_request.prune_soon()
    lv = machine_level(s)
    _low_notice(s, th, lv)
    if lv != _last["level"]:
        _last["level"] = lv
        events.state(None, "resources")


def _clear_of_warn(s: dict, th: dict) -> bool:
    if s["mem"]["pct"] >= th["mem_warn_pct"] - CLEAR_MEM_POINTS:
        return False
    for d in s["disks"]:
        warn_free, _ = free_lines(d, th)
        margin = min(CLEAR_DISK_GB * GB, CLEAR_DISK_SHARE * float(d.get("total") or 0))
        if d["pct_free"] < th["disk_warn_pct"] + CLEAR_DISK_POINTS or d["free"] < warn_free + margin:
            return False
    return True


def _low_notice(s: dict, th: dict, lv: str) -> None:
    st = db.get_setting("resource_low_notice", {}) or {}
    st = st if isinstance(st, dict) else {}
    if lv == "ok":
        MON.clear = MON.clear + 1 if _clear_of_warn(s, th) else 0
        if st.get("open") and MON.clear >= th["recover_samples"]:
            db.set_setting("resource_low_notice", {**st, "open": False})
        return
    MON.clear = 0
    if st.get("open"):
        return
    st = {**st, "open": True}
    now = time.time()
    if lv == "warn" and now - float(st.get("at") or 0) >= LOW_NOTICE_EVERY_S:
        words = " and ".join(w for k, w in (("mem", "memory"), ("disk", disk_word(s))) if s["levels"][k] != "ok")
        db.notify(None, "warn", f"This {place(s)} is running low on {words} ({value_text(s)}). New markets cannot "
                                "be claimed until resources are freed — open Resolve or Upgrade in the banner.")
        st["at"] = now
    db.set_setting("resource_low_notice", st)


fmt_storage = disk_space.fmt


def mem_words(m: dict) -> str:
    sw = m.get("swap_counted") or 0
    return f"{fmt_bytes(m['used'])} RAM + {fmt_bytes(sw)} swap" if sw >= 1e6 else fmt_bytes(m["used"])


def place(s: dict | None) -> str:
    return "workspace" if s and disk_space.is_container(s.get("disk")) else "machine"


def disk_word(s: dict | None) -> str:
    return "storage" if place(s) == "workspace" else "disk space"


def value_text(s: dict) -> str:
    m, d = s["mem"], s.get("disk")
    out = [f"memory {m['pct']:.0f}% of {fmt_bytes(m['limit'])}"
           + (f" ({mem_words(m)})" if (m.get("swap_counted") or 0) >= 1e6 else "")]
    if d and disk_space.is_container(d):
        out.append(f"{disk_space.words(d)['short']} ({d['pct_free']:.0f}%)")
    elif d:
        out.append(f"disk {fmt_bytes(d['free'])} free ({d['pct_free']:.0f}%)")
    return ", ".join(out)


def reason_text(metrics: list[str], s: dict) -> str:
    bits = []
    if "memory" in metrics:
        m = s["mem"]
        bits.append(f"out of memory ({m['pct']:.0f}% of {fmt_bytes(m['limit'])}"
                    + (f": {mem_words(m)}" if (m.get("swap_counted") or 0) >= 1e6 else "")
                    + (", the kernel killed a process" if s.get("new_oom") else "") + ")")
    if "disk" in metrics and s.get("disk"):
        d = s["disk"]
        if disk_space.is_container(d):
            bits.append(f"out of storage ({disk_space.words(d)['free']}, {d['pct_free']:.1f}%)")
        else:
            bits.append(f"out of disk space ({fmt_bytes(d['free'])} free, {d['pct_free']:.1f}%)")
    return f"this {place(s)} is " + " and ".join(bits or ["out of resources"])



def _park(b: dict, why: str) -> None:
    with db._write_lock:
        cur = db.business(b["id"])
        if not cur or cur["status"] == "archived":
            return
        db.merge_meta(b["id"], status_before_resources=b["status"], status_reason_before_resources=b["status_reason"])
        from .orchestrator import reason_words
        db.update_business(b["id"], status="resources", status_reason=reason_words(why))
    events.emit("supervisor", f"status → resources: {why}", business_id=b["id"])
    events.state(b["id"], "business")


def _stop_runs(rids: list[str]) -> None:
    """Stop robot runs in parallel (each waits up to ~5 s for its process)."""
    ts = [threading.Thread(target=codex_runner.stop, args=(rid, STOP_REASON), daemon=True) for rid in rids]
    for t in ts:
        t.start()
    for t in ts:
        t.join(10)


def close_idle_browsers(cloud: bool = True) -> dict:
    out = {"local": 0, "cloud": 0}
    if browser._thread is None or not browser._thread.is_alive():
        return out
    now = time.time()
    bids = []
    for b in list(browser._last_use):
        if b == "_global" or b in browser._control or now - browser._viewers.get(b, 0) <= browser.VIEWER_TTL:
            continue
        st = browser.open_state(b)
        if st["where"] == "member":
            continue
        where = "cloud" if st["where"] == "cloud" else "local"
        if st["open"] and (cloud or where == "local"):
            bids.append(b)
            out[where] += 1

    def close_all():
        for bid in bids:
            try:
                browser.call("close", business_id=bid, timeout=30)
            except Exception:
                pass

    if bids:
        threading.Thread(target=close_all, daemon=True, name="ops-browser-close").start()
    return out


def enter_pause(metrics: list[str], s: dict) -> None:
    with _pause_lock:
        if paused():
            return
        why = reason_text(metrics, s)
        db.set_setting("resource_state", {"paused": True, "since": time.time(), "reason": why, "metric": metrics[0],
                                          "metrics": metrics, "values": value_text(s)})
        MON.ok = 0
        for b in db.businesses():
            if b["started"] and b["status"] in ACTIVE:
                _park(b, f"robots stopped — {why}")
        _stop_runs(codex_runner.running())
        from . import ram
        ram.stop_all(STOP_REASON)
        closed = close_idle_browsers()
        n = closed["local"] + closed["cloud"]
        db.notify(None, "error", f"Robots are stopped: {why}. They resume by themselves when the {place(s)} recovers — "
                                 "or free resources now with Resolve (or Upgrade) in the red banner.")
        events.emit("supervisor", f"RESOURCE PAUSE: {why} — every robot stopped"
                                  + (f", {n} idle browser(s) closed" if n else "")
                                  + (f" ({closed['cloud']} in the cloud: no memory here, their billing stopped)"
                                     if closed["cloud"] else ""))
        ask_question(metrics, s)
        events.state(None, "resources")


def enforce() -> None:
    """While paused: a business that became active again (the member pressed Resume, a fit result arrived…) waits too, and no robot runs."""
    with _pause_lock:
        st = state()
        if not st.get("paused"):
            return
        why = f"robots stopped — {st.get('reason') or 'machine resources exhausted'}"
        for b in db.businesses():
            if b["started"] and b["status"] in ACTIVE:
                _park(b, why)
        stray = codex_runner.running()
        if stray:
            _stop_runs(stray)


RESUME_PROMPT = "Machine resources were exhausted and every robot was stopped; they are back. Continue exactly where " \
                "you left off."


def restore(b: dict, why: str = "") -> str:
    prev = b["meta"].get("status_before_resources") or "running"
    st = state()
    since = st.get("since") if st.get("paused") else (st.get("last") or {}).get("since")
    from . import portfolio_review
    orchestrator.restore_status(b["id"], prev, portfolio_review.restored_reason(
        b["id"], prev, b["meta"].get("status_reason_before_resources") or ""))
    events.emit("supervisor", f"status → {prev}" + (f" ({why})" if why else ""), business_id=b["id"])
    orchestrator.after_pause(b["id"], prev, stopped=STOP_REASON, prompt=RESUME_PROMPT, since=since)
    return prev


def exit_pause(why: str, by_member: bool = False) -> int:
    with _pause_lock:
        st = state()
        if not st.get("paused"):
            return 0
        db.set_setting("resource_state", {"paused": False, "resumed_at": time.time(), "why": why,
                                          "last": {k: st.get(k) for k in ("since", "reason", "metrics")}})
        MON.ok = MON.mem_hot = 0
        n = 0
        for b in db.businesses():
            if b["status"] == "resources":
                restore(b, "machine resources available again")
                n += 1
        resume_unparked(st.get("since"))
        db.x("UPDATE tasks SET status='answered', answer=COALESCE(answer, 'resolved'), updated_at=? WHERE "
             "business_id IS NULL AND list='question' AND category='resources' AND status='open'", (time.time(),))
        db.notify(None, "success", ("Robots resumed at your request" if by_member else "Machine resources recovered — "
                                    "robots resumed") + (f" ({n} business{'es' if n != 1 else ''})." if n else "."))
        events.emit("supervisor", f"resources: robots resumed — {why}")
        events.state(None, "resources")
        events.state(None, "tasks")
        return n


def resume_unparked(since: float | None) -> None:
    """The pause stopped every robot (enter_pause: codex_runner.running()) but parked — and so restore()s — only the started businesses at work (ACTIVE)."""
    if since is None:
        return
    for b in db.businesses(include_archived=True):
        try:
            orchestrator.resume_side_runs(b, stopped=STOP_REASON, since=since, prompt=RESUME_PROMPT)
        except Exception as e:
            events.emit("error", f"the side robots the pause stopped could not be queued again: {e}",
                        business_id=b["id"])


def can_resume(s: dict | None = None) -> bool:
    s = s or _last["sample"]
    return bool(paused() and s and s["levels"]["mem"] != "critical" and s["levels"]["disk"] != "critical"
                and not s.get("new_oom"))


def resume_anyway() -> int:
    s = sample(force=True)
    if not can_resume(s):
        raise ValueError("the machine is still out of resources — free memory or disk space first")
    return exit_pause("the member resumed the robots", by_member=True)



def consumers(s: dict, metrics: list[str], limit: int = 5) -> list[dict]:
    """Biggest users of what ran out (memory first when it did), per business and the app's own data."""
    from . import footprint
    procs = s.get("procs") or {}
    by_b = procs.get("by_business") or {}
    items = sizes()["items"]
    rows = [{"name": "The app itself", "memory": procs.get("app_rss") or 0, "disk": 0},
            {"name": "Other helpers (scripts, the browser driver)", "memory": procs.get("other_rss") or 0, "disk": 0}]
    for b in db.businesses(include_archived=True):
        e = by_b.get(b["id"]) or {}
        disk = (items.get(f"b:{b['id']}") or {}).get("bytes")
        if disk is None:
            parts = (footprint.disk(b["id"]) or {}).get("parts") or {}
            disk = sum(int((parts.get(k) or {}).get("bytes") or 0) for k in footprint.IN_FOLDER)
        rows.append({"name": b["name"], "memory": e.get("robot_rss", 0) + e.get("browser_rss", 0), "disk": disk})
    for key, (label, _) in app_dirs().items():
        if key in items:
            rows.append({"name": label, "memory": 0, "disk": items[key]["bytes"]})
    rows = [r for r in rows if any(r[m] for m in ("memory", "disk") if m in metrics)] or rows
    first = "memory" if "memory" in metrics else "disk"
    other = "disk" if first == "memory" else "memory"
    return sorted(rows, key=lambda r: (r[first], r[other]), reverse=True)[:limit]


def question_body(metrics: list[str], s: dict) -> str:
    m, d = s["mem"], s.get("disk")
    lines = [f"**Memory:** {mem_words(m)} of {fmt_bytes(m['limit'])} used ({m['pct']:.0f}%)"
             + (" — this app's limit" if m["source"] == "cgroup" else " — the whole machine")
             + (". The kernel just killed a process for lack of memory." if s.get("new_oom") else ".")]
    if m.get("files_words"):
        lines.append(m["files_words"])
    if d and disk_space.is_container(d):
        w = disk_space.words(d)
        lines.append(f"**Storage:** {w['used']}, {fmt_storage(d['free'])} free ({d['pct_free']:.1f}%) — "
                     f"{w['scope']}.")
    elif d:
        lines.append(f"**Disk:** {fmt_bytes(d['free'])} free of {fmt_bytes(d['total'])} ({d['pct_free']:.1f}%) "
                     f"on {d['paths'][0]}.")
    big = [c for c in consumers(s, metrics) if c["memory"] or c["disk"]]
    if big:
        lines.append("\n**Biggest consumers:**")
        lines += [f"- {c['name']} — " + ", ".join(x for x in (f"memory {fmt_bytes(c['memory'])}" if c["memory"] else "",
                                                             f"disk {fmt_bytes(c['disk'])}" if c["disk"] else "") if x)
                  for c in big]
    lines.append(f"\nEvery robot is stopped until resources are freed; they resume by themselves when the {place(s)} "
                 "recovers. Pick an option below — or press **Resolve** in the red banner at the top of any page. "
                 "Deleting or pausing a market always asks you to pick it and confirm.")
    return "\n".join(lines)


def ask_question(metrics: list[str], s: dict) -> int | None:
    if db.q1("SELECT id FROM tasks WHERE business_id IS NULL AND list='question' AND category='resources' "
             "AND status='open'"):
        return None
    word = " and ".join({"memory": "memory", "disk": disk_word(s)}[m] for m in metrics)
    tid = db.insert("tasks", {"business_id": None, "list": "question", "category": "resources",
                              "title": f"This {place(s)} ran out of {word} — choose how to free resources",
                              "body": question_body(metrics, s), "options": db.jdump(OPTIONS),
                              "links": db.jdump([{"title": "Open Resolve", "url": "#/tasks?ops=resolve"},
                                                 {"title": "See the upgrade", "url": "#/tasks?ops=upgrade"}]),
                              "owner": "user", "status": "open", "created_by": "supervisor",
                              "created_at": time.time(), "updated_at": time.time()})
    events.state(None, "tasks")
    return tid


CHOICES = {"delete": "delete", "pause": "pause", "free": "disk", "upgrade": "upgrade", "run fewer": "fewer"}


def answer_hook(t: dict, answer: str) -> bool:
    """The member answered the resources question (Tasks)."""
    if (t.get("category") or "") != "resources":
        return False
    low = (answer or "").strip().lower()
    part = next((v for k, v in CHOICES.items() if low.startswith(k)), "")
    where = {"delete": "Resolve → Delete a market (pick the market and confirm)",
             "pause": "Resolve → Pause a market (pick the market and confirm)",
             "disk": "Resolve → Free disk space (shows what can go, empties the trash only after you confirm)",
             "upgrade": UPGRADE_WORDS["choice"],
             "fewer": "Resolve → Run fewer robots at once"}.get(part, "Resolve")
    st = state()
    st["choice"] = {"part": part or "resolve", "answer": answer[:200], "at": time.time(), "task_id": t["id"]}
    db.set_setting("resource_state", st)
    db.notify(None, "info", f"You chose “{answer[:120]}”. Finish it in {where} — the buttons are in the banner at the "
                            "top of every page. Nothing was deleted or changed by the answer itself.")
    events.emit("supervisor", f"resources: the member answered “{answer[:200]}”")
    events.state(None, "resources")
    return True



def free_disk(empty_trash: bool = False, trash_names: list[str] | None = None) -> dict:
    """Housekeeping now (old events, screenshots, robot conversations, trash past retention) and the confirmed trash entries (all for legacy callers)."""
    from . import maintenance
    before = {tuple(d["paths"]): d["free"] for d in measure_disks(SAMPLER.disk_paths(), SAMPLER.statvfs)}
    hk = orchestrator.housekeeping()
    stuck = {e["name"]: e for e in hk.get("trash_stuck") or []}
    trash = {"entries": 0, "bytes": 0, "failed": 0}
    if empty_trash:
        result = maintenance.delete_trash(trash_names, missing_ok=True)
        trash.update(entries=result["count"], bytes=result["bytes"], failed=result["failed"])
        stuck.update({e["name"]: e for e in result.get("stuck", [])})
    after = measure_disks(SAMPLER.disk_paths(), SAMPLER.statvfs)
    freed = sum(max(0, d["free"] - before.get(tuple(d["paths"]), d["free"])) for d in after)
    removed = trash["bytes"]
    if any(disk_space.is_container(d) for d in after):
        removed += int((hk or {}).get("bytes") or 0)
    invalidate_sizes()
    refresh_sizes()
    out = {"housekeeping": hk, "trash": trash, "freed_bytes": max(freed, removed),
           "disks": after, "stuck": list(stuck.values()),
           "stuck_words": maintenance.stuck_words(list(stuck.values())) if stuck else None}
    events.emit("supervisor", f"resources: disk cleanup freed {fmt_bytes(out['freed_bytes'])}"
                + (f" (trash emptied: {trash['entries']} item(s))" if empty_trash else "")
                + (f" — {out['stuck_words']}" if stuck else ""))
    sample(force=True)
    return out


def robot_disk() -> dict:
    try:
        u = disk_space.usage(config.HOME)
    except OSError:
        return {"source": None, "words": "unknown"}
    th = thresholds()
    row = {"total": u.total, "free": u.free, "used": u.used, "source": u.source,
           "pct_free": 100.0 * u.free / u.total if u.total else 0.0}
    warn, stop = free_lines(row, th)
    level = disk_level(row, th)
    tail = {"warn": disk_space.WORDS["robot_warn"], "critical": disk_space.WORDS["robot_critical"]}.get(level, "")
    if u.source == disk_space.CONTAINER:
        o = disk_space.own() or {}
        row.update(plan=o.get("plan"), data_separate=o.get("data_separate"))
        w = disk_space.words(row)
        words = disk_space.WORDS["robot"].format(used=fmt_storage(u.used), of=w["of"], free=fmt_storage(u.free),
                                                 level=tail)
    else:
        words = disk_space.WORDS["robot_fs"].format(free=fmt_bytes(u.free), total=fmt_bytes(u.total), level=tail)
    return {"source": u.source, "total_bytes": int(u.total), "free_bytes": int(u.free),
            "warn_below_bytes": int(warn), "stop_below_bytes": int(stop), "level": level, "words": words}


def guard_on() -> bool:
    """HCB_RESOURCE_GUARD=off disables the pause and the claim refusal (tests set it, so the suite never depends on the load of the machine that runs it)."""
    return os.environ.get("HCB_RESOURCE_GUARD", "on").strip().lower() not in ("off", "0", "false", "no")


def capacity_refusal() -> str | None:
    """Why a NEW business cannot be claimed now (None = it can)."""
    if not guard_on():
        return None
    st = state()
    if st.get("paused"):
        return (f"Robots are stopped: {st.get('reason') or 'this machine is out of resources'}. Free resources first "
                "(Resolve in the red banner) or move to a bigger plan or machine for more markets (Upgrade).")
    s = sample()
    if s and machine_level(s, st) == "warn":
        return (f"This {place(s)} is running low on resources ({value_text(s)}). Free resources first (Resolve in "
                "the banner) or move to a bigger plan or machine for more markets (Upgrade).")
    return None


def tick() -> None:
    sample()
    refresh_sizes()
