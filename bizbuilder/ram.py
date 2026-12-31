"""RAM — the machine's memory, shared by every business's heavy work."""
from __future__ import annotations

import os
import hashlib
import logging
import random
import re
import shlex
import signal
import stat
import subprocess
import sys
import tempfile
import threading
import time
import traceback
from collections import deque
from typing import Any, Callable

from . import db, events, host_arbiter, host_info, resources

_log = logging.getLogger(__name__)

MB = 1_000_000
GB = 1_000_000_000
MIB = 1024 * 1024
PROC = "/proc"
CGROOT = "/sys/fs/cgroup"
STARTED_AT = time.time()

PRIORITY = {"p34": 6, "service": 5, "p34_build": 4, "robot": 3, "collector": 1, "monitor": 1, "profile": 1}
CHECK_PRIORITY = 2
LAST = ("goods-sample",)
LAST_FOR = 3600.0
STOPPED = ("killed_cap", "killed_pressure", "stopped", "yielded")
MARGIN, MARGIN_ABS = 0.15, 32 * MB
RECENT, RECENT_REPEATING = 3, 8
REPEATING = ("collector", "monitor", "profile")
KILL_GROW = 2
KILL_RETRIES = 3
KILL_RETRY_S = 30.0
UNKNOWN_FLOOR = 128 * MB
MIN_SIZE = 64 * MB
GUESS_PEERS = 5
GUESS_PER_BYTE = 8
GUESS_MIN = 4 * MIN_SIZE
GUESS_TTL = 600.0
REFUSE_AFTER = 60.0
MIN_HEADROOM = 256 * MB
WATCH_EVERY = 2.0
EXIT_WINDOW = 2 * WATCH_EVERY + 1
EXIT_SLACK = 32 * MB
FAST_EVERY, FAST_FOR = 0.25, EXIT_WINDOW
FAST_FIRST = 0.02
LEGACY_NEED = UNKNOWN_FLOOR + MARGIN_ABS
SHORT_NEED = MIN_SIZE
WRAPPER_ONLY = 1 * MB
OVER_CHECKS = 2
PRESSURE_GAP = 15.0
OVER_SLACK = 64 * MB
KILL_GRACE = 5.0
WAITER_TTL = 120.0
ROBOT_WAITER_TTL = 20.0
ATTACH_TTL = 90.0
APP_START_TTL = 120.0
UNLEASED = 300 * MB
UNLEASED_WARN = UNLEASED_STOP = UNLEASED
RETRY_MIN, RETRY_MAX = 8.0, 60.0
ROBOT_RETRY_MAX = 30.0
P34_MAX_WAIT = 300.0
SOLO_AGE = 600.0
SHORT_SECS = 120.0
SHORT_RUNS = 3
LIGHT_NEED, LIGHT_SECS = 256 * MB, 600.0
LANE_MAX = 256 * MB
LANE_SHARE = 0.5
UI_ROOM = 256 * MB
HOLD_RETRY_S = 6 * 3600
HEADROOM_G = 128 * MIB
HOST_ROUND = 64 * MIB
HOST_DURATION = 300.0
SERVICE_DURATION = 7 * 86400.0
YIELD_RETRY = (5.0, 15.0)
HOST_TOLD_EVERY = 86400.0
HOST_LOG_KEEP = 2000
HISTORY_KEEP = 60
PSI_STALL = 10.0
PSI_SHORT = resources.PSI_SHORT
TIGHT = 0.8
SUPERVISOR_THREAD = "orchestrator"
NOTICE_TTL = 1800.0
TIGHT_TELL_EVERY = 600.0
HEAVY_HINT = "300 MB"
KIND_WORDS = {"collector": "collector", "monitor": "monitor", "robot": "command", "p34": "P34 request",
              "p34_build": "P34 request assembly",
              "profile": "data profile",
              "pack": "data pack",
              "service": "service"}
OUTCOME_WORDS = {"ok": "finished", "failed": "failed", "timeout": "timed out", "killed_cap": "stopped over its limit",
                 "killed_pressure": "stopped — the machine ran out of memory", "stopped": "stopped",
                 "unused": "never started", "yielded": "gave its memory back to the shared host"}
LANE_WORDS = {"light": "; in the light lane (a small run: heavy work waiting ahead did not hold it up)",
              "backfill": "; started ahead of bigger work that could not start yet (a short run)"}
LEVEL_WORDS = {"ok": "room to spare", "tight": "tight", "over": "short — over its limit, the service waits on memory",
               "stalling": "stalling — processes wait on memory", "unknown": "not measured on this machine"}
HOW = (f"Anything that may use more than ~{HEAVY_HINT} (pandas on big tables, building tables, joins, model fits) "
       "runs through `hcb ram run --name N [--expect SIZE] [--min SIZE] -- CMD`: it waits its turn, gets "
       "HCB_RAM_MB (its budget — fit in it: read in chunks, only the columns you need, compact dtypes, sample "
       "down) and is stopped over its limit. A collector stays under its limit (`hcb collector add … --mem SIZE`). "
       "skills/ram.md.")


def enabled() -> bool:
    """HCB_RAM_BROKER=off: nothing waits and nothing is stopped (the tests); what ran is still recorded."""
    return os.environ.get("HCB_RAM_BROKER", "on").strip().lower() not in ("off", "0", "false", "no")


def fmt(n: float | None) -> str:
    return resources.fmt_bytes(n)


def parse_size(v: Any) -> int | None:
    if v is None or (isinstance(v, str) and not v.strip()):
        return None
    if isinstance(v, bool):
        raise ValueError(f"cannot read {v!r} as a size")
    if isinstance(v, (int, float)):
        n = float(v) * MB
    else:
        m = re.match(r"^\s*(\d+(?:\.\d+)?)\s*([kmgt]?)(?:i?b)?\s*$", str(v).strip().lower())
        if not m:
            raise ValueError(f"cannot read {v!r} as a size; write e.g. 800M or 1.5G")
        n = float(m.group(1)) * {"": MB, "k": 1e3, "m": MB, "g": GB, "t": 1e12}[m.group(2)]
    if n < MIN_SIZE:
        raise ValueError(f"{v!r} is {fmt(n)} — at least {fmt(MIN_SIZE)}; write the unit, e.g. 800M or 1.5G")
    return int(n)


_UNSAFE = re.compile(r"[^\w.:-]+")


def clean(name: Any) -> str:
    """A name as it is shown to robots and the member: letters, digits, _ ."""
    return _UNSAFE.sub("_", str(name or ""))[:60] or "_"


def one_line(text: Any, n: int = 300) -> str:
    return " ".join(str(text or "").split())[:n]


def _dur(s: float | None) -> str:
    if s is None:
        return "—"
    s = max(0, int(s))
    if s < 90:
        return f"{s} s"
    if s < 5400:
        return f"{round(s / 60)} min"
    h, mins = divmod(round(s / 60), 60)
    return f"{h} h {mins} min" if mins else f"{h} h"


def _brief(s: float | None) -> str:
    if s is None or s >= 10:
        return _dur(s)
    return "under 0.1 s" if s < 0.1 else f"{s:.1f} s"


def _ago(ts: float | None, now: float | None = None) -> str:
    return "—" if not ts else f"{_dur((now or time.time()) - float(ts))} ago"



_psi = resources.read_psi


def _cgroup(cgroot: str, rel: str | None) -> dict | None:
    """The nearest cgroup above this process that limits memory — its usage, both limits, memory.stat, the events and stall figures; `leaf` is the app's own cgroup (its processes are the service's)."""
    if rel is None:
        return None
    parts = [p for p in rel.strip("/").split("/") if p]
    leaf = os.path.join(cgroot, *parts)
    for i in range(len(parts), -1, -1):
        d = os.path.join(cgroot, *parts[:i])
        mx = resources._int_file(os.path.join(d, "memory.max"))
        high = resources._int_file(os.path.join(d, "memory.high"))
        if mx is None and high is None:
            continue
        cur = resources._int_file(os.path.join(d, "memory.current"))
        if cur is None:
            return None
        return {"dir": d, "leaf": leaf, "current": cur, "max": mx, "high": high,
                "swap": resources._int_file(os.path.join(d, "memory.swap.current")) or 0,
                "swap_max": resources._int_file(os.path.join(d, "memory.swap.max")),
                "stat": resources._kv_file(os.path.join(d, "memory.stat")),
                "events": resources._kv_file(os.path.join(leaf, "memory.events"))
                or resources._kv_file(os.path.join(d, "memory.events")),
                "psi": _psi(os.path.join(d, "memory.pressure"))}
    return None


def machine(proc: str | None = None, cgroot: str | None = None) -> dict | None:
    """The memory heavy work shares, now."""
    proc, cgroot = proc or PROC, cgroot or CGROOT
    mi = resources.read_meminfo(proc)
    total = mi.get("MemTotal") or 0
    cg = _cgroup(cgroot, resources.self_cgroup(proc))
    lim = (cg["high"] if cg["high"] is not None else cg["max"]) if cg else None
    if cg and lim and (not total or lim < total):
        st = cg["stat"]
        ram = (cg["current"] - st["file"] if "file" in st else
               cg["current"] - st.get("inactive_file", 0) - st.get("shmem", 0))
        f = resources.files_in_memory(proc, cg["dir"], stat=st, swap=cg["swap"], swap_max=cg["swap_max"], mi=mi)
        out = {"source": "cgroup", "limit": lim, "hard": cg["max"] or lim, "ram": max(0, ram) + f["stuck"],
               "swap": f["own_swap"], "swap_all": cg["swap"], "files": f["files"], "files_ram": f["files_ram"],
               "files_swap": f["files_swap"], "files_stuck": f["stuck"],
               "psi": cg["psi"], "throttled": cg["events"].get("high"), "oom_kill": cg["events"].get("oom_kill"),
               "leaf": cg["leaf"]}
    elif total:
        avail = mi.get("MemAvailable")
        if avail is None:
            avail = mi.get("MemFree", 0) + mi.get("Buffers", 0) + mi.get("Cached", 0)
        shmem = mi.get("Shmem", 0)
        stuck = max(0, shmem - mi.get("SwapFree", 0))
        out = {"source": "machine", "limit": total, "hard": total, "ram": max(0, total - avail - shmem + stuck),
               "swap": 0, "swap_all": 0, "files": 0, "files_ram": 0, "files_swap": 0, "files_stuck": 0,
               "psi": None, "throttled": None, "oom_kill": None, "leaf": None}
    else:
        return None
    out["total"] = total
    out["in_use"] = out["ram"] + out["swap"]
    th = resources.thresholds()
    out["headroom"] = max(MIN_HEADROOM, int(out["limit"] * float(th["ram_headroom_pct"]) / 100))
    out["op_max"] = max(64 * MB, int(out["limit"] * float(th["ram_op_max_pct"]) / 100))
    hl = host_info.live()
    held = (hl["pinned_mb"] if hl["pinned_mb"] is not None else hl["working_mb"]) if hl else None
    out["guarantee"] = int(hl["baseline_mb"]) * MIB if hl else None
    out["container"] = int(held * MIB) if held is not None else None
    out["host"] = hl
    return out


def short(m: dict | None) -> bool:
    if not m or m["in_use"] <= m["limit"]:
        return False
    psi = m.get("psi")
    return psi is None or (psi.get("some") or 0) >= PSI_SHORT


def level(m: dict | None) -> str:
    """ok | tight | over | stalling | unknown — the memory pressure in one word."""
    if not m:
        return "unknown"
    if ((m.get("psi") or {}).get("full") or 0) >= PSI_STALL:
        return "stalling"
    if short(m):
        return "over"
    return "tight" if m["limit"] and m["in_use"] / m["limit"] >= TIGHT else "ok"


def _in_use_words(m: dict) -> str:
    return (f"{fmt(m['in_use'])} (RAM {fmt(m['ram'])} + swap {fmt(m['swap'])})" if m["swap"] >= MB
            else fmt(m["in_use"]))


def files_line(m: dict | None) -> str:
    """The files in /tmp held in the service's memory or swap, in a sentence ('' when under FILES_SHOWN) — the member (Resources panel, `hcb ram status`) and the robots (every run's memory block) read it."""
    if not m:
        return ""
    return resources.files_words(m.get("files"), m.get("files_swap"))


def panel_files_line(m: dict | None) -> str:
    line = files_line(m)
    if line or not m or m.get("source") != "cgroup":
        return line
    t = tmp_files()
    total = int(t.get("total") or 0)
    if total < TMP_FILES_REPORT:
        return ""
    at = float(t.get("at") or time.time())
    before = all(e.get("age_s") is not None and at - float(e["age_s"]) < STARTED_AT for e in t.get("entries") or [])
    return (f"{fmt(total)}{'+' if t.get('partial') else ''} of the robots' files sit in {tmp_where(t)}"
            + (" — left from before the app's last restart" if before else "")
            + ": they take this machine's memory and swap, but not the app's own limit (the service's memory figures "
              "leave them out). The state review lists them; delete the ones no robot needs any more.")


def _kb(path: str) -> dict[str, int]:
    return resources.kb_file(path)


def _usage(pid: int, st: dict[str, int] | None = None) -> tuple[int, int]:
    r = _kb(f"{PROC}/{pid}/smaps_rollup")
    if "Pss_Anon" in r:
        return r["Pss_Anon"] + r.get("Pss_Shmem", 0), r.get("SwapPss", r.get("Swap", 0))
    st = _kb(f"{PROC}/{pid}/status") if st is None else st
    if "RssAnon" in st:
        return st["RssAnon"] + st.get("RssShmem", 0), st.get("VmSwap", 0)
    return st.get("VmRSS", 0), st.get("VmSwap", 0)


def _table(m: dict | None) -> dict[int, tuple[int, int, str]]:
    """pid → (ppid, process group, comm) of the service's processes: the cgroup's own list when there is one (a few dozen), else every process."""
    pids = None
    if m and m.get("leaf"):
        txt = resources._text(os.path.join(m["leaf"], "cgroup.procs"))
        if txt is not None:
            pids = [int(x) for x in txt.split() if x.isdigit()]
            with _lock:
                groups = [o.cgroup_path for o in _ops.values() if o.cgroup_path]
            for group in groups:
                for x in (resources._text(os.path.join(group, "cgroup.procs")) or "").split():
                    if x.isdigit():
                        pids.append(int(x))
    return resources.proc_table(PROC, pids)


def _service_table() -> dict[int, tuple[int, int, str]]:
    """_table without reading the machine's memory figures (a short operation's quick samples): the processes of the app's own cgroup, else every process."""
    rel = resources.self_cgroup(PROC)
    leaf = os.path.join(CGROOT, *[p for p in rel.strip("/").split("/") if p]) if rel is not None else None
    return _table({"leaf": leaf} if leaf else None)


def _hwm() -> int | None:
    """The app's own high-water RSS now (VmHWM) — what a process it starts inherits as its wait4 peak."""
    return _kb(f"{PROC}/self/status").get("VmHWM")


def _as_big_as_app(st: dict[str, int], me: dict[str, int]) -> bool:
    return any(st.get(k, 0) >= me.get(k, 0) - EXIT_SLACK > 0 for k in ("RssAnon", "VmRSS", "VmHWM"))


def _app_image(pid: int) -> bool:
    """Process `pid` still runs the app's own memory, not a command of its own: the app itself, or a child of the app between its fork and its exec."""
    if pid == os.getpid():
        return True
    own = resources._text(f"{PROC}/self/cmdline")
    return bool(own) and resources._text(f"{PROC}/{pid}/cmdline") == own


def _tree(table: dict, root: int) -> set[int]:
    """An operation's processes: its process group (it starts in its own session) and every descendant."""
    out = {p for p, (_, pg, _) in table.items() if pg == root}
    if root in table:
        out.add(root)
    return out | resources.descendants(table, root)


def _alive(pid: int | None) -> bool:
    if not pid:
        return False
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    st = resources._text(f"/proc/{pid}/stat") or ""
    r = st.rfind(")")
    return not (r > 0 and st[r + 2:r + 3] == "Z")


def _safe(pid: int | None) -> bool:
    """A process the app may signal: never nothing, init, the app itself or its own process group."""
    if not pid or pid <= 1 or pid == os.getpid():
        return False
    try:
        return pid != os.getpgid(0)
    except OSError:
        return True


def _signal_group(pgid: int | None, sig: int) -> None:
    if _safe(pgid):
        try:
            os.killpg(pgid, sig)
        except (ProcessLookupError, PermissionError):
            pass


def _signal_pids(pids, sig: int) -> None:
    for p in pids:
        if _safe(p):
            try:
                os.kill(p, sig)
            except (ProcessLookupError, PermissionError):
                pass


def _cmdline(pid: int) -> str:
    return " ".join(a for a in (resources._text(f"{PROC}/{pid}/cmdline") or "").split("\0") if a)[:200]



class Op:
    """A memory-heavy operation that was given its memory (a lease): what it reserved, its cap, what it uses."""

    def __init__(self, *, business_id: str | None, kind: str, name: str, key: str, command: str,
                 run_id: str | None, need: int, cap: int, partial: bool, note: str, asked_at: float,
                 m: dict | None):
        self.id = db.new_id("ram")
        self.business_id, self.kind, self.name, self.key = business_id, kind, name, key
        self.command, self.run_id, self.note = command[:1000], run_id, note[:500]
        self.need, self.cap, self.partial = int(need), int(cap), bool(partial)
        self.raised = ""
        self.own_cap = False
        self.ceiling = 0
        self.asked_at, self.granted_at = asked_at, time.time()
        self.started_at: float | None = None
        self.pid: int | None = None
        self.pgid: int | None = None
        self.wrapper_pid: int | None = None
        self.using = self.peak = self.peak_rss = self.peak_swap = 0
        self.spawn_hwm: int | None = None
        self.launcher: str | None = None
        self.seen = False
        self.hwm = 0
        self.files: dict[int, int] = {}
        self.killed: str | None = None
        self.reason = ""
        self.kill_at: float | None = None
        self.stopped_at: float | None = None
        self.limit = m["limit"] if m else None
        self.in_use_at_start = m["in_use"] if m else None
        self.free_at_start: int | None = None
        self.others: list[dict] = []
        self.kill_grace = KILL_GRACE
        self.host_lease: str | None = None
        self.host_mb = 0
        self.host_would: dict | None = None
        self.host_wait_s = 0.0
        self.host_tries = 0
        self.host_reason = ""
        self.operation_scope = False
        self.cgroup_path = None
        self.pending_finish: dict | None = None
        self.parent_id: str | None = None
        self.enforcement_drain = False
        self.short = self.light = False
        self.lane = ""


_lock = threading.RLock()
_ops: dict[str, Op] = {}
_waiting: dict[str, dict] = {}
_bells: dict[str, threading.Event] = {}
_dropped: dict[str, str] = {}
_notices: dict[str, list[dict]] = {}
_wd: dict[str, Any] = {"over": 0, "over_since": None, "last_stop": 0.0, "checks": 0, "told": {}, "kill": {},
                       "tight_told": {}, "m": None, "errors": 0.0}
_names: dict[str, tuple[float, str]] = {}
_host_log: deque = deque(maxlen=HOST_LOG_KEEP)
_host_told: dict[str, float] = {}
_urged: dict[str, float] = {}
_guesses: dict[tuple, tuple[float, Any]] = {}


def op_key(business_id: str | None, kind: str, name: str) -> str:
    return f"{business_id or '-'}:{kind}:{name}"


def urge(business_id: str | None, kind: str, name: str, seconds: float) -> None:
    key, now = op_key(business_id, kind, name), time.time()
    try:
        with _lock:
            for k in [k for k, until in _urged.items() if until <= now]:
                _urged.pop(k, None)
            _urged[key] = max(_urged.get(key, 0.0), now + float(seconds))
            moved = False
            for w in _waiting.values():
                if w["key"] == key and w["priority"] < CHECK_PRIORITY:
                    w["priority"], moved = CHECK_PRIORITY, True
        if moved:
            _freed()
    except Exception:
        pass


def _priority(key: str, kind: str, urgent: bool, now: float) -> int:
    """Where an operation goes in line (PRIORITY) — a check the app itself waits on (`urgent`, or urge) at least CHECK_PRIORITY."""
    prio = PRIORITY.get(kind, 1)
    return max(prio, CHECK_PRIORITY) if urgent or _urged.get(key, 0.0) > now else prio


def _bname(bid: str | None) -> str:
    if not bid:
        return ""
    hit = _names.get(bid)
    if hit and time.time() - hit[0] < 60:
        return hit[1]
    b = db.business(bid)
    name = b["name"] if b else ""
    _names[bid] = (time.time(), name)
    return name


def label(x: Any, own: str | None = None) -> str:
    if isinstance(x, Op):
        kind, name, bid = x.kind, x.name, x.business_id
    else:
        kind, name, bid = x["kind"], x["name"], x.get("business_id")
    what = "the P34 request" if kind == "p34" else f"{KIND_WORDS.get(kind, kind)} `{clean(name)}`"
    if bid and bid != own:
        bn = _bname(bid)
        if bn:
            what += f" of {bn}"
    return what


TRUSTED_SQL = (f"(peak_source!='' OR kind='robot' OR outcome IN ('killed_cap','killed_pressure') "
               f"OR (started_at IS NOT NULL AND ended_at-started_at>={EXIT_WINDOW}))")


def trusted(r: dict) -> bool:
    """A ram_ops row whose peak can be gone by (TRUSTED_SQL)."""
    if r.get("peak_source") or r.get("kind") == "robot" or r.get("outcome") in ("killed_cap", "killed_pressure"):
        return True
    start = r.get("started_at")
    return start is not None and (r.get("ended_at") or start) - start >= EXIT_WINDOW


SHORT_SQL = (f"(peak_source='short' OR (peak_source='watchdog' AND started_at IS NOT NULL "
             f"AND ended_at-started_at<{EXIT_WINDOW} AND peak<{WRAPPER_ONLY}))")
MEASURED_SQL = f"({TRUSTED_SQL} AND NOT {SHORT_SQL} AND NOT (started_at IS NULL AND peak_source=''))"


def too_short(r: dict) -> bool:
    """A ram_ops row of a run too short to measure (SHORT_SQL): its peak says nothing — never a measured 0."""
    if r.get("peak_source") == "short":
        return True
    start = r.get("started_at")
    return (r.get("peak_source") == "watchdog" and start is not None
            and (r.get("ended_at") or start) - start < EXIT_WINDOW and int(r.get("peak") or 0) < WRAPPER_ONLY)


def measured(r: dict) -> bool:
    """A ram_ops row whose peak is a measurement worth reading (MEASURED_SQL): trusted, not too short to measure, and not a run that never started (nothing measured it)."""
    return trusted(r) and not too_short(r) and not (r.get("started_at") is None and not r.get("peak_source"))


def history(key: str, n: int = 8, *, trusted: bool = False) -> list[dict]:
    return db.q(f"SELECT * FROM ram_ops WHERE key=?{' AND ' + TRUSTED_SQL if trusted else ''} "
                "ORDER BY ended_at DESC LIMIT ?", (key, n))


def last_run(key: str) -> dict | None:
    """An operation's actual last run, measured or not (a lease it never used is no run)."""
    return db.q1("SELECT * FROM ram_ops WHERE key=? AND outcome!='unused' ORDER BY ended_at DESC LIMIT 1", (key,))


def last_measured(key: str) -> dict | None:
    """An operation's newest run with a measured peak (`measured`): what the member and `collector add` read as its peak — never a legacy run's inflated figure, never a run too short to measure."""
    return db.q1(f"SELECT * FROM ram_ops WHERE key=? AND {MEASURED_SQL} ORDER BY ended_at DESC LIMIT 1", (key,))


def _kind(key: str) -> str:
    parts = key.split(":", 2)
    return parts[1] if len(parts) == 3 else ""


def killed_at_limit(r: dict) -> bool:
    """A ram_ops row of a run the kernel stopped at a limit its estimate or its declared need set (finish: a failed run recorded at its cap): it needed more than that limit."""
    return r.get("outcome") == "failed" and bool(r.get("cap")) and int(r.get("peak") or 0) >= int(r["cap"])


def _runs(key: str, n: int, work: str | None) -> list[dict]:
    rows = history(key, n, trusted=True)
    if not (work or "").strip():
        return rows
    bid = key.split(":", 2)[0]
    more = db.q(f"SELECT * FROM ram_ops WHERE business_id IS ? AND kind='robot' AND command=? AND key!=? AND "
                f"{TRUSTED_SQL} ORDER BY ended_at DESC LIMIT ?", (None if bid == "-" else bid, work[:1000], key, n))
    return sorted(rows + more, key=lambda r: -float(r["ended_at"] or 0))[:n] if more else rows


def estimate(key: str, command: str | None = None, *, work: str | None = None) -> dict:
    kind = _kind(key)
    look = RECENT_REPEATING if kind in REPEATING else RECENT
    rows = _runs(key, max(8, 2 * look), work)
    if command is not None:
        rows = [r for r in rows if r["command"] == command[:1000]]
    if not rows:
        old = [r for r in history(key) if command is None or r["command"] == command[:1000]]
        if any(r["started_at"] is not None and r["kind"] in ("collector", "monitor") for r in old):
            return {"need": LEGACY_NEED, "peak": None, "source": "legacy", "last": old[0], "secs": None,
                    "killed": None, "streak": 0}
        return {"need": None, "peak": None, "source": "unknown", "last": None, "secs": None, "killed": None,
                "streak": 0}
    ends = ("ok", "failed", "timeout", "stopped") if kind == "service" else ("ok", "failed", "timeout")
    complete = [r for r in rows if r["outcome"] in ends]
    done = complete[:look]
    timed = [r["ended_at"] - r["started_at"] for r in done if r["started_at"] and r["ended_at"]]
    secs = (max(timed) if len(timed) >= SHORT_RUNS and len(timed) == len(done)
            and not any(r["outcome"] in ("killed_cap", "killed_pressure") or killed_at_limit(r)
                        for r in rows[:look]) else None)
    seen = [r for r in done if not too_short(r)]
    peak = max((int(r["peak"] or 0) for r in seen), default=0)
    kills = [r for r in complete[:RECENT_REPEATING] if killed_at_limit(r)]
    if kills:
        peak = max([peak] + [int(r["peak"] or 0) for r in rows if measured(r)])
    if rows[0]["outcome"] in ("killed_cap", "killed_pressure", "yielded"):
        peak = max(peak, int(rows[0]["peak"] or 0))
    streak = next((i for i, r in enumerate(complete) if not killed_at_limit(r)), len(complete))
    kill = {"killed": kills[0] if kills else None, "streak": streak}

    def grown(need: int) -> int:
        return max(need, KILL_GROW * int(complete[0]["cap"])) if streak and kind in REPEATING else need
    if len(seen) < len(done):
        need = max(SHORT_NEED, int(peak * (1 + MARGIN)) + MARGIN_ABS if peak else 0)
        return {"need": grown(need), "peak": peak or None, "source": "history" if peak else "short",
                "last": rows[0], "secs": secs, **kill}
    if not peak and not any(r["peak_source"] for r in done):
        return {"need": None, "peak": None, "source": "unknown", "last": rows[0], "secs": None, **kill}
    return {"need": grown(int(peak * (1 + MARGIN)) + MARGIN_ABS), "peak": peak, "source": "history", "last": rows[0],
            "secs": secs, **kill}


def _data_size(business_id: str | None) -> int:
    if not business_id:
        return 0
    try:
        from . import p34
        folder = (db.business(business_id) or {}).get("folder")
        if not folder:
            return 0
        total = 0
        for name in p34.REQUEST_TABLES:
            p = p34.table_path(folder, name)
            if p is not None:
                total += p.stat().st_size
        return total
    except Exception:
        return 0


def _guess(*, business_id: str | None, kind: str, name: str, command: str, key: str,
           size: int | None) -> tuple[int, str] | None:
    if kind not in REPEATING:
        return None
    ck, now = (key, command[:1000], size), time.time()
    hit = _guesses.get(ck)
    if hit is not None and now - hit[0] < GUESS_TTL:
        return hit[1]
    got = _guess_now(business_id=business_id, kind=kind, name=name, command=command, key=key, size=size)
    if len(_guesses) >= 1000:
        _guesses.clear()
    _guesses[ck] = (now, got)
    return got


def _guess_now(*, business_id: str | None, kind: str, name: str, command: str, key: str,
               size: int | None) -> tuple[int, str] | None:
    """_guess's reading, uncached."""
    cmd = command[:1000] if kind in ("collector", "monitor") else None
    try:
        rows = db.q(f"SELECT key, MAX(ended_at) AS t FROM ram_ops WHERE kind=? AND name=? AND command=? AND key!=? "
                    f"AND {MEASURED_SQL} AND business_id IN (SELECT id FROM businesses WHERE status!='archived') "
                    "GROUP BY key ORDER BY t DESC LIMIT ?", (kind, name, command[:1000], key, GUESS_PEERS))
        peers = [int(n) for n in (estimate(r["key"], cmd)["need"] for r in rows) if n]
    except Exception:
        peers = []
    if size is None and kind in ("collector", "monitor"):
        size = _data_size(business_id)
    by_size = max(GUESS_MIN, GUESS_PER_BYTE * int(size)) if size else 0
    what = KIND_WORDS.get(kind, kind)
    peer = max(peers, default=0)
    if peer and peer >= by_size:
        return max(UNKNOWN_FLOOR, peer), (f"never measured: it asks for {fmt(max(UNKNOWN_FLOOR, peer))}, the most the "
                                          f"same {what} needed in {len(peers)} other "
                                          f"business{'es' if len(peers) != 1 else ''}")
    if by_size:
        return max(UNKNOWN_FLOOR, by_size), (f"never measured: it asks for {fmt(by_size)}, {GUESS_PER_BYTE} × its "
                                             f"{fmt(size)} of tables")
    return None


def _reserved(ops) -> int:
    return sum(max(0, o.need - o.using) for o in ops)


def _free(m: dict, ops) -> int:
    return int(m["limit"] - m["headroom"] - m["in_use"] - _reserved(ops))


def _lane(m: dict) -> int:
    return int(min(LANE_MAX, max(0, m["headroom"]) * LANE_SHARE))


def _ui_room(m: dict) -> int:
    """The member's room (UI_ROOM): what the headroom keeps beyond the light lane, at most UI_ROOM — a run the member waits for on the page starts into it (ui_start_hold), whatever heavy work reserved."""
    return int(max(0, min(UI_ROOM, m["headroom"] - _lane(m))))


def _hold(o: Op) -> int:
    """What a running operation keeps from the others: what it reserved, or what it uses when more."""
    return max(o.need, o.using)


def _heavy_free(m: dict, ops) -> int:
    """What heavy work may still take: what is free, the light work running inside its lane left out — it uses the headroom's lane (_lane), not what heavy work may take."""
    return _free(m, ops) + min(_lane(m), sum(_hold(o) for o in ops if o.light))


def _guarantee_free(m: dict | None, ops) -> int | None:
    if not m or not m.get("guarantee"):
        return None
    outside = max(0, m["container"] - m["ram"]) if m.get("container") is not None else 0
    lent = sum(o.host_mb for o in ops if o.host_lease and not o.operation_scope)
    return int(m["guarantee"] - outside - HEADROOM_G - (m["in_use"] + _reserved(ops) - lent))


def _excess(grant: int, g_free: int | None) -> int:
    """The part of a grant the shared host must lend (bytes, rounded up to HOST_ROUND): 0 when it fits in the guarantee — or outside a container."""
    if g_free is None:
        return 0
    x = max(0, int(grant) - max(0, g_free))
    return -(-x // HOST_ROUND) * HOST_ROUND


def _duration(key: str) -> float:
    if _kind(key) == "service" and not key.split(":", 2)[-1].startswith("exit-test-"):
        return SERVICE_DURATION
    d = [r["ended_at"] - r["started_at"] for r in history(key, 5, trusted=True) if r["started_at"] and r["ended_at"]]
    return max(5.0, *d) if d else HOST_DURATION


def _expire(now: float) -> None:
    """Waiters not seen again within their TTL give up their place — lease() at every ask, _review at every watchdog check and release (a business that stopped ticking never asks again)."""
    for t, w in list(_waiting.items()):
        retry = w.get("retry_after", 0)
        ttl = max(ROBOT_WAITER_TTL, 2 * retry + 5) if w["kind"] == "robot" else max(WAITER_TTL, 2.5 * retry)
        if now - w["seen"] > ttl:
            _waiting.pop(t, None)
            _bells.pop(t, None)


def waiting() -> list[dict]:
    """The operations waiting for memory now (copies)."""
    with _lock:
        return [dict(w) for w in _waiting.values()]


def _held_for_host(now: float) -> float:
    """Seconds left of a light yield's hold (host_yield, `lease: null`): until then nothing new and heavy starts — _decide treats it like a stall."""
    return max(0.0, float(_wd.get("host_hold_until") or 0) - now)


def operation_max(m: dict | None = None) -> int | None:
    try:
        m = machine() if m is None else m
        if not m or not m.get("op_max"):
            return None
        most = int(m["op_max"])
        if enabled() and m.get("guarantee") and host_admission_required(m):
            hc = host_arbiter.client()
            mx = int(((hc.hello if hc is not None else None) or {}).get("operation_max_mb") or 0)
            if mx:
                most = min(most, mx * MIB)
        return most
    except Exception:
        return None


def host_admission_required(m: dict | None = None) -> bool:
    """An enforcing shared host remains authoritative while its socket is down."""
    if host_arbiter.switch() == "off":
        return False
    hl = (m or {}).get("host") if m is not None else host_info.live()
    a = (hl or {}).get("arbiter") or {}
    return bool(host_arbiter.admission_required()
                or (a.get("mode") == "enforce" and a.get("enforced") is not False))


def _host_unready(m: dict | None = None) -> str | None:
    c = host_arbiter.current()
    if c is None or not c.enforcing():
        return "the shared host's memory arbiter is unavailable; new work waits for admission"
    if not (c.hello or {}).get("operation_admission"):
        return "the shared host must support admission for the whole operation before new work starts"
    hl = (m or {}).get("host") if m is not None else host_info.live()
    a = (hl or {}).get("arbiter") or {}
    if not hl or a.get("fresh") is False or a.get("mode") != "enforce" or a.get("enforced") is False:
        return "the shared host's memory state is stale or changing; new work waits for a fresh admission"
    return None


def _legacy_workers() -> list[Op]:
    with _lock:
        return [op for op in _ops.values() if not op.operation_scope
                and not (op.parent_id and (parent := _ops.get(op.parent_id)) and parent.operation_scope)]


def _drain_for_enforcement() -> bool:
    """Mode cutover cannot grandfather unreserved workers into an enforcing host."""
    old = _legacy_workers()
    for op in old:
        op.enforcement_drain = True
        _stop(op, "yielded", "shared-host enforcement started; this worker must restart with a full reservation",
              grace=KILL_GRACE)
    return bool(old)


ROBOT_ROOM_MB = 256


def robot_start_hold() -> tuple[str, str]:
    return _start_hold(local_room=True)


def ui_start_hold() -> tuple[str, str]:
    kind, why = robot_start_hold()
    if kind != "room":
        return kind, why
    return _start_hold(local_room=False)


def _start_hold(local_room: bool) -> tuple[str, str]:
    """robot_start_hold's decisions; `local_room` False: not the room heavy work keeps here (ui_start_hold)."""
    if not enabled():
        return "", ""
    m = machine()
    hold = _held_for_host(time.time())
    if hold:
        return "host_hold", ("the shared host asked this workspace to give memory back — no new robot starts for "
                             f"{_dur(hold)}")
    if short(m):
        return "short", (f"this workspace is over its memory ({fmt(m['in_use'])} in use of {fmt(m['limit'])}) — a new "
                         "robot starts once running work gives memory back")
    stall = ((m or {}).get("psi") or {}).get("full") or 0
    if m and stall >= PSI_STALL:
        return "stall", (f"this workspace is stalling on memory ({stall:.0f}% of the last 10 s) — a new robot starts "
                         "when it eases")
    if not host_admission_required(m):
        return "", ""
    if _legacy_workers():
        return "legacy", ("work that started before the shared host's memory admission must end or restart first — "
                          "a new robot starts after it")
    unready = _host_unready(m)
    if unready:
        return "unready", unready
    pr = ((m or {}).get("host") or {}).get("pressure") or {}
    if pr.get("collision") or pr.get("host") is True or pr.get("host") in ("pressing", "pressure", "critical", "emergency"):
        return "pressure", ("the shared host is short of memory right now (other workspaces use it) — a new robot "
                            "starts when it eases")
    c = host_arbiter.current()
    with _lock:
        free = _heavy_free(m, list(_ops.values())) if m else 0
    if local_room and free < MIN_HEADROOM:
        return "room", (f"this workspace has {fmt(max(0, free))} free for new work and a robot needs at least "
                        f"{fmt(MIN_HEADROOM)} — it starts once running work gives memory back")
    room = None if c is None else c.room_mb
    if c is not None and (room is None or room < ROBOT_ROOM_MB):
        room = c.fresh_room()
    if room is None or room < ROBOT_ROOM_MB:
        said = "no" if room is None else f"{max(0, room)} MB of"
        return "room", (f"the shared host has {said} room for new work now and a robot needs {ROBOT_ROOM_MB} MB — it "
                        "starts when other workspaces give memory back")
    return "", ""


def robot_start_allowed() -> bool:
    """Keep new agent sessions queued during a host hold, low headroom or an enforcing-arbiter outage (why: robot_start_hold)."""
    return not robot_start_hold()[0]


def _why_wait(m: dict, ops: list[Op], need: int, free: int, ahead: list[dict], stall: bool, own: str | None,
              kind: str = "robot", hold: float = 0.0, x: dict | None = None) -> str:
    """Why it waits, in words for its robot and the member (`x`: its fields — what a kill taught it, its --min)."""
    if hold > 0:
        return (f"the shared host asked this workspace to give memory back — nothing new and heavy starts for "
                f"{_dur(hold)}")
    if stall:
        return (f"the service is stalling on memory right now ({(m.get('psi') or {}).get('full', 0):.0f}% of the last "
                "10 s) — nothing new starts until it eases")
    if ahead:
        a = min(ahead, key=lambda x: (-x["priority"], x["since"]))
        return f"{label(a, own)} waits first (it needs {fmt(a['need'])})"
    big = sorted((o for o in ops if not o.killed), key=lambda o: -max(o.using, o.need))[:2]
    held = "; ".join(f"{label(o, own)} holds {fmt(max(o.using, o.need))}" for o in big)
    alone = _alone(m, ops)
    if need > alone:
        svc = [o for o in ops if _standing(o) and not o.parent_id]
        who = ("the robots, the app and the services that always run "
               f"({', '.join(f'{label(o, own)} {fmt(_hold(o))}' for o in svc[:3])}{', …' if len(svc) > 3 else ''})"
               if svc else "the robots and the app")
        kc = int((x or {}).get("kill_cap") or 0)
        return (f"it needs {fmt(need)}, and at most {fmt(max(0, alone))} is free even when no other heavy work runs "
                f"({who} hold the rest of {fmt(m['limit'])})"
                + (f"; now {held}" if held else "")
                + (f" — the kernel stopped it at {fmt(kc)} and no more can be free for it here: it holds up nobody "
                   "and is tried again later; make it lighter" if kc else
                   f" — after waiting {_dur(SOLO_AGE)} it runs alone with what there is (its limit still stops it); "
                   "make it lighter" if kind in ("collector", "monitor") else
                   " — make it need less, or give --min to start with less" if kind == "robot" else
                   " — it holds up nobody and is tried again later; make it lighter"))
    return (f"it needs {fmt(need)} and {fmt(max(0, free))} is free — "
            + (held if held else f"the robots and the app hold {_in_use_words(m)} of {fmt(m['limit'])}"))


def _drains_for(x: dict, alone: int, live: bool, now: float) -> bool:
    return x["kind"] == "p34" or _asks(x, alone, live, now) <= alone


def _standing(o: Op) -> bool:
    return o.kind == "service" and not o.name.startswith("exit-test-")


def _alone(m: dict, ops: list[Op]) -> int:
    top = [o for o in ops if not o.parent_id]
    held = sum(_hold(o) for o in top if _standing(o))
    return int(m["limit"] - m["headroom"] - max(0, m["in_use"] - sum(o.using for o in top)) - held)


def _shrinks(x: dict, alone: int, now: float) -> bool:
    if x["kind"] == "p34":
        return True
    kc = int(x.get("kill_cap") or 0)
    if kc:
        return kc < alone
    if x.get("unknown"):
        return True
    if now - x["since"] < SOLO_AGE:
        return False
    return x["kind"] in ("collector", "monitor") or bool(x.get("min_need")) and int(x["min_need"]) <= alone


def _asks(x: dict, alone: int, live: bool, now: float, *, shrink: bool = True) -> int:
    want, cap = x.get("want"), int(x.get("cap") or 0)
    if want is None:
        want = max(UNKNOWN_FLOOR, min(cap or alone, alone))
        return min(want, cap) if cap else want
    want = int(want)
    if live and want > alone and (x["kind"] == "p34" or shrink and _shrinks(x, alone, now)):
        return alone
    return want


def _never(x: dict, alone: int, live: bool) -> bool:
    if not live or x["kind"] == "p34" or x.get("unknown") or x.get("want") is None or int(x["want"]) <= alone:
        return False
    kc = int(x.get("kill_cap") or 0)
    if kc:
        return kc >= alone
    return x["kind"] not in ("collector", "monitor") and not (x.get("min_need") and int(x["min_need"]) <= alone)


def _ahead(w: dict | None, prio: int, since: float, alone: int, live: bool, now: float) -> list[dict]:
    return [x for x in _waiting.values() if x is not w and (live or x["kind"] == "p34")
            and (x["priority"] > prio or (x["priority"] == prio and x["since"] < since))
            and not ((x.get("host_wait") or x.get("host_tries")) and x.get("name") in LAST)
            and _drains_for(x, alone, live, now)]


def _lane_ahead(ahead: list[dict], lane: str | None) -> list[dict]:
    """Interactive queries have their own waiting turn; protected uploads still go first."""
    return [x for x in ahead if x.get("lane") == "interactive" or x["kind"] == "p34"] \
        if lane == "interactive" else ahead


def _held(ahead: list[dict], alone: int, live: bool, now: float) -> int:
    return sum(_asks(x, alone, live, now) if "want" in x else x["need"] for x in ahead)


def _decide(*, kind: str, need: int, floor: int, ahead: list[dict], held: int, free: int, alone: int, live: bool,
            solo: bool, stall: bool, fit_before: bool, waited: float, unknown: bool = False) -> int | None:
    """What one asking now is given (None: it waits) — lease() for the asker, _review for every waiter."""
    if stall:
        return None
    if ahead:
        return need if need <= free - held else None
    if need <= free:
        return need
    if floor < need and floor <= free:
        return free
    if unknown and live and waited >= SOLO_AGE and free >= UNKNOWN_FLOOR:
        return free
    if solo and live and need > alone and kind in ("collector", "monitor") and fit_before:
        return alone
    return None


class _View:

    def __init__(self, free: int, lane: int, ops: list[Op]):
        self.light_hold = sum(_hold(o) for o in ops if o.light)
        self.heavy = free + min(lane, self.light_hold)
        self.light = free + lane
        self.solo = all(o.light or _standing(o) for o in ops) and self.light_hold <= lane


class _Now:

    def __init__(self, m: dict, ops: list[Op], now: float, stall: bool):
        self.now, self.stall = now, stall
        self.alone = _alone(m, ops)
        self.live = self.alone >= UNKNOWN_FLOOR
        self.lane = _lane(m)
        free = _free(m, ops)
        top = [o for o in ops if not o.parent_id]
        soon = [o for o in top if o.short and now - (o.started_at or o.granted_at) <= SHORT_SECS]
        self.cur = _View(free, self.lane, top)
        self.back = _View(free + sum(_hold(o) for o in soon), self.lane, [o for o in top if o not in soon])
        self._would: dict[str, bool] = {}

    def would(self, y: dict) -> bool:
        """Whether waiter y would start were the short work running now done (its memory back) — then nothing short starts ahead of it: it keeps its turn."""
        t = y["ticket"]
        if t not in self._would:
            ok = "want" in y and not (y.get("host_wait") and self.now < float(y.get("host_retry_at") or 0))
            if ok:
                need = _asks(y, self.alone, self.live, self.now)
                floor = min(y["min_need"], need) if y.get("min_need") else need
                ok = _turn(self, {**y, "need": need, "floor": floor}, y, back=True)[0] is not None
            self._would[t] = ok
        return self._would[t]

    def blocker(self, ys: list[dict]) -> dict | None:
        """The first of the waiters `ys` (in their turn) that would start with the short work's memory back."""
        return next((y for y in sorted(ys, key=lambda y: (-y["priority"], y["since"])) if self.would(y)), None)


def _turn(q: _Now, x: dict, me: dict | None, back: bool = False) -> tuple[int | None, list[dict], str]:
    v = q.back if back else q.cur
    stall = q.stall and not back
    ahead = _lane_ahead(_ahead(me, x["priority"], x["since"], q.alone, q.live, q.now), x.get("lane"))
    light, short = bool(x.get("light")), bool(x.get("short"))
    pool = v.light if light else v.heavy
    heads: list[dict] = []
    line = ahead
    if light:
        own = [y for y in ahead if y.get("light")]
        held = _held(own, q.alone, q.live, q.now)
        if not stall and x["need"] <= v.light - held and v.light_hold + held + x["need"] <= q.lane:
            return x["need"], [], "light"
        if short:
            line = [y for y in ahead if y.get("light") or y["kind"] in ("p34", "p34_build")]
            heads = [y for y in ahead if not (y.get("light") or y["kind"] in ("p34", "p34_build"))]
    grant = _decide(kind=x["kind"], need=x["need"], floor=x["floor"], ahead=line,
                    held=_held(line, q.alone, q.live, q.now), free=pool, alone=q.alone, live=q.live, solo=v.solo,
                    stall=stall, fit_before=bool(x.get("peak")) and x["peak"] <= q.alone, waited=q.now - x["since"],
                    unknown=bool(x.get("unknown")))
    if grant is not None:
        if not heads or back:
            return grant, [], ""
        y = q.blocker(heads)
        return (grant, [], "backfill") if y is None else (None, [y], "")
    if (back or not short or stall or not ahead or x["need"] > pool
            or any(y["kind"] in ("p34", "p34_build") for y in ahead)):
        return None, line or heads, ""
    first = sorted((y for y in ahead if y.get("short") and _held([y], q.alone, q.live, q.now) <= pool),
                   key=lambda y: (-y["priority"], y["since"]))
    if x["need"] > pool - _held(first, q.alone, q.live, q.now):
        return None, first[:1], ""
    y = q.blocker(ahead)
    if y is not None:
        return None, [y], ""
    return x["need"], [], "backfill"


FITS_WHY = "{free} is free now, enough for it — it starts at its next try"


def _raised_words(kind: str, name: str, declared: int, want: int, k: dict) -> str:
    """Why an operation asks for more than it declared (_lease: what a kill taught) — the kill, when, and under which name when that was another (a renamed retry of the same command line)."""
    what = "command" if kind == "robot" else KIND_WORDS.get(kind, kind)
    at = time.strftime("%Y-%m-%d %H:%M UTC", time.gmtime(float(k.get("ended_at") or 0)))
    other = f" (as `{clean(k['name'])}`)" if k.get("name") and k["name"] != name else ""
    return (f"it asks for {fmt(want)}, not the {fmt(declared)} " + ("its --expect declares" if kind == "robot" else
                                                                     "it declared")
            + f": the kernel stopped this {what} at its memory limit of {fmt(k['cap'])} at {at}{other} — it needs more "
              "than that, so it waits for room instead of being stopped there again")


def _taught(x: dict, why: str) -> str:
    """A waiter's reason, after what a kill taught it when that raised what it asks for (_raised_words) — or, never measured, what its guess comes from (_guess)."""
    first = x.get("raised") or x.get("guessed")
    return f"{first}; {why}" if first else why


def _review(m: dict | None, now: float | None = None, *, room: bool = False) -> None:
    """Every waiter looked at again with the memory of now — memory came back (an operation ended: finish; a waiter gave up: cancel) or the watchdog's check (step)."""
    if m is None or not _waiting:
        return
    now = now or time.time()
    bells = []
    try:
        with _lock:
            _expire(now)
            ops = list(_ops.values())
            hold = _held_for_host(now)
            stall = ((m.get("psi") or {}).get("full") or 0) >= PSI_STALL or hold > 0
            q = _Now(m, ops, now, stall)
            for x in list(_waiting.values()):
                if "want" not in x:
                    continue
                need = _asks(x, q.alone, q.live, now)
                floor = min(x["min_need"], need) if x.get("min_need") else need
                grant, behind, _how = _turn(q, {**x, "need": need, "floor": floor}, x)
                free = q.cur.light if x.get("light") else q.cur.heavy
                if grant is None:
                    x["fits_since"] = None
                    x["why"] = _taught(x, _why_wait(m, ops, need, free, behind, stall, x["business_id"], x["kind"],
                                                    hold, x))
                    continue
                if x.get("host_wait"):
                    x["fits_since"] = None
                    x["why"] = x.get("host_why") or x.get("why", "")
                    if not room and now < float(x.get("host_retry_at") or 0):
                        continue
                    if not x.get("woken"):
                        x["woken"] = now
                        if x["ticket"] in _bells:
                            bells.append(_bells[x["ticket"]])
                    continue
                x["fits_since"] = x.get("fits_since") or now
                x["why"] = FITS_WHY.format(free=fmt(max(0, free)))
                if not x.get("woken"):
                    x["woken"] = now
                    if x["ticket"] in _bells:
                        bells.append(_bells[x["ticket"]])
    except Exception:
        pass
    for bell in bells:
        bell.set()


def _freed(*, room: bool = False) -> None:
    if not _waiting or not enabled():
        return
    try:
        m = machine()
    except Exception:
        return
    _review(m, room=room)


def woken(business_id: str | None, kind: str) -> set[str]:
    """The names of a business's collectors (kind 'collector') or monitors that wait for memory which is free now (_review): scheduler_scripts.due runs them at once, not after their back-off."""
    with _lock:
        return {w["name"] for w in _waiting.values()
                if w.get("woken") and w["business_id"] == business_id and w["kind"] == kind}


def lease(*, business_id: str | None, kind: str, name: str, command: str = "", expect: int | None = None,
          cap: int | None = None, min_need: int | None = None, note: str = "", run_id: str | None = None,
          ticket: str | None = None, force: bool = False, parent: str | None = None,
          bell: threading.Event | None = None, lane: str | None = None, size: int | None = None,
          urgent: bool = False, guess: int | None = None, asked_since: float | None = None) -> dict:
    """Ask for the memory of one operation."""
    got = _lease(business_id=business_id, kind=kind, name=name, command=command, expect=expect, cap=cap,
                 min_need=min_need, note=note, run_id=run_id, ticket=ticket, force=force, parent=parent, bell=bell,
                 lane=lane, size=size, urgent=urgent, guess=guess, asked_since=asked_since)
    ask = got.pop("_host", None)
    return _host_confirm(got["op"], ask) if ask else got


def _lease(*, business_id: str | None, kind: str, name: str, command: str, expect: int | None, cap: int | None,
           min_need: int | None, note: str, run_id: str | None, ticket: str | None, force: bool, parent: str | None,
           bell: threading.Event | None, lane: str | None = None, size: int | None = None,
           urgent: bool = False, guess: int | None = None, asked_since: float | None = None) -> dict:
    """lease()'s decision, under _lock — never any host I/O here: a grant whose excess the shared host must lend carries `_host` (what to ask it: lease asks outside the lock, _host_confirm)."""
    key = op_key(business_id, kind, name)
    now = time.time()
    prio = _priority(key, kind, urgent, now)
    note = one_line(note)
    m = machine() if enabled() else None
    hc = host_arbiter.client() if m is not None and m.get("guarantee") else None
    strict = enabled() and host_admission_required(m)
    draining = _drain_for_enforcement() if strict else False
    asking = hc is not None and hc.active()
    with _lock:
        _expire(now)
        w = _waiting.get(ticket) if ticket else None
        if w is None and kind != "robot":
            w = next((x for x in _waiting.values() if x["key"] == key), None)
        if (name in LAST and prio <= PRIORITY.get(kind, 1)
                and now - min(w["since"] if w else now, asked_since or now) < LAST_FOR):
            prio = 0
        ops = list(_ops.values())
        host = _ops.get(parent or "")
        if host is not None and not host.killed:
            c = min(int(cap), host.cap) if cap and host.cap else int(cap or host.cap or 0)
            op = _grant(key=key, business_id=business_id, kind=kind, name=name, command=command,
                        run_id=run_id, need=0, cap=c, partial=False,
                        note=note or f"inside {label(host, business_id)}", m=m, w=w, now=now, ops=ops, free=None)
            op.parent_id = host.id
            return {"op": op}
        if m is None:
            if strict:
                w = w or {"ticket": db.new_id("ramw"), "key": key, "business_id": business_id, "kind": kind,
                          "name": name, "priority": prio, "since": now, "tries": 0, "run_id": run_id}
                need = int(expect or UNKNOWN_FLOOR)
                w.update(need=need, floor=int(min_need or need), want=need, unknown=not expect, cap=int(cap or 0),
                         seen=now, tries=w["tries"] + 1, woken=None, retry_after=5.0, host_wait=True,
                         host_retry_at=now + 5, why="local memory cannot be measured; new work waits for admission")
                _waiting[w["ticket"]] = w
                if bell is not None:
                    _bells[w["ticket"]] = bell
                return {"wait": True, "ticket": w["ticket"], "retry_after": 5.0, "why": w["why"],
                        "need": need, "free": 0, "position": 1, "host_wait": True}
            op = _grant(key=key, business_id=business_id, kind=kind, name=name, command=command, run_id=run_id,
                        need=int(expect or 0), cap=int(cap or 0), partial=False, note=note, m=None, w=w, now=now,
                        ops=ops, free=None)
            op.own_cap, op.ceiling = bool(cap), int(cap or 0)
            return {"op": op}
        own_cap = bool(cap) and int(cap) < m["op_max"]
        cap_ = min(int(cap), m["op_max"]) if cap else m["op_max"]
        if strict and kind == "p34":
            cap_ = min(cap_, 256 * MIB)
        if strict and hc is not None:
            maximum = int((hc.hello or {}).get("operation_max_mb") or 0)
            if maximum:
                cap_ = min(cap_, maximum * MIB)
        est = estimate(key, command if kind in ("collector", "monitor") else None,
                       work=command if kind == "robot" else None)
        lane_max = hc.interactive_limit() * MIB if lane == "interactive" and strict and hc is not None else 0
        proposed = int(expect or est["need"] or cap_)
        lane = "interactive" if (lane == "interactive" and lane_max and kind == "profile"
                                 and name.startswith("analyst-") and not name.startswith("analyst-export")
                                 and proposed <= lane_max) else None
        if lane:
            cap_ = min(cap_, lane_max)
        alone = _alone(m, ops)
        live = alone >= UNKNOWN_FLOOR
        unknown = not expect and not est["need"]
        want = int(expect) if expect else int(est["need"]) if est["need"] else None
        guessed = ""
        if unknown:
            g = (int(guess), f"never measured: it asks for {fmt(guess)} by the size of its tables") if guess else \
                _guess(business_id=business_id, kind=kind, name=name, command=command, key=key, size=size)
            if g:
                want, guessed = g
        if cap_ and want is not None and want > cap_:
            if expect and not (min_need and min_need <= cap_):
                most = (f"its own --max of {fmt(cap_)}" if own_cap else
                        f"what one operation may use here ({fmt(cap_)} of the service's {fmt(m['limit'])})")
                return {"too_big": f"it asks for {fmt(want)}, more than {most} — make it need less: read in chunks, "
                                   "keep fewer columns, smaller chunks (a sample only for analysis, never the P34 "
                                   "tables — skills/ram.md); or give --min"}
            want = cap_
        known = int(est["need"]) if est["killed"] and est["need"] else 0
        raised = ""
        if expect and known > int(expect) and (min(known, cap_) if cap_ else known) > want:
            want = min(known, cap_) if cap_ else known
            raised = _raised_words(kind, name, int(expect), want, est["killed"])
        if known and min_need:
            min_need = max(int(min_need), known)
        kill_cap = int(est["killed"].get("cap") or 0) if est["killed"] and est["streak"] else 0
        if kind == "monitor" and est["streak"] >= 2 and est["killed"].get("partial") and not cap:
            kill_cap = max(kill_cap, min(cap_ - 1, int(kill_cap * (1 + MARGIN))))
        since = w["since"] if w else now
        x = {"kind": kind, "since": since, "want": want, "cap": cap_, "unknown": unknown, "kill_cap": kill_cap,
             "min_need": int(min_need) if min_need else None}
        need = _asks(x, alone, live, now)
        full = _asks(x, alone, live, now, shrink=False)
        floor = min(int(min_need), need) if min_need else need
        ahead = _lane_ahead(_ahead(w, prio, since, alone, live, now), lane)
        hold = _held_for_host(now)
        stall = ((m.get("psi") or {}).get("full") or 0) >= PSI_STALL or hold > 0 or draining
        q = _Now(m, ops, now, stall)
        timed = kind in REPEATING and lane is None and not unknown and not expect and est["secs"] is not None
        short = timed and est["secs"] <= SHORT_SECS
        light = timed and est["secs"] <= LIGHT_SECS and need <= min(LIGHT_NEED, q.lane)
        free = q.cur.light if light else q.cur.heavy
        fit = None if est["streak"] else est["peak"]
        if force and not strict and kind not in ("p34", "p34_build"):
            grant, behind, how = need, [], ""
        else:
            grant, behind, how = _turn(q, {"kind": kind, "priority": prio, "since": since, "need": need,
                                           "floor": floor, "peak": fit, "lane": lane, "light": light,
                                           "short": short, "unknown": unknown}, w)
        fields = {"need": need, "floor": floor, "unknown": unknown, "want": want, "cap": cap_,
                  "min_need": int(min_need) if min_need else None, "peak": fit, "lane": lane,
                  "light": light, "short": short, "raised": raised, "guessed": guessed, "kill_cap": kill_cap,
                  "priority": prio}
        if grant is not None:
            ask = None
            if strict:
                whole = -(-grant // HOST_ROUND) * HOST_ROUND
                low = -(-min(floor, grant) // HOST_ROUND) * HOST_ROUND
                ask = {"mb": whole // MIB, "min_mb": max(HOST_ROUND, low) // MIB, "g_free": 0,
                       "floor": floor, "since": since, "w": w, "bell": bell, "force": False,
                       "scope": "operation",
                       "heavy": unknown and not guess or kind == "p34_build" or grant >= 1024 * MIB,
                       "lane": lane,
                       "attempt": int((w or {}).get("host_tries") or 0), "duration_s": _duration(key),
                       "fields": fields, "free": free, "position": len(ahead) + 1}
            elif asking:
                g_free = _guarantee_free(m, ops)
                excess = _excess(grant, g_free)
                if excess:
                    low = _excess(min(floor, grant), g_free) if floor < grant else excess
                    ask = {"mb": excess // MIB, "min_mb": max(HOST_ROUND, low) // MIB, "g_free": max(0, g_free or 0),
                           "floor": floor, "since": since, "w": w, "bell": bell, "force": force,
                           "attempt": int((w or {}).get("host_tries") or 0), "duration_s": _duration(key),
                           "fields": fields, "free": free, "position": len(ahead) + 1}
            op = _grant(key=key, business_id=business_id, kind=kind, name=name, command=command, run_id=run_id,
                        need=grant, cap=cap_, partial=grant < full, note=note, m=m, w=w, now=now, ops=ops, free=free)
            op.operation_scope = strict
            op.ceiling, op.own_cap = cap_, own_cap and cap_ == int(cap or 0)
            op.short, op.light = short, light
            op.lane = "interactive" if lane else how
            op.raised = raised
            return {"op": op, **({"_host": ask} if ask else {})}
        if w is None:
            w = {"ticket": db.new_id("ramw"), "key": key, "business_id": business_id, "kind": kind, "name": name,
                 "priority": prio, "since": now, "tries": 0, "run_id": run_id}
            _waiting[w["ticket"]] = w
        w.update(fields, seen=now, tries=w["tries"] + 1, woken=None, host_wait=False)
        if bell is not None:
            _bells[w["ticket"]] = bell
        w["why"] = _taught(w, "existing workers are winding down before shared-host enforcement can admit new work"
                           if draining else _why_wait(m, ops, need, free, behind, stall, business_id, kind, hold,
                                                      fields))
        most = ROBOT_RETRY_MAX if kind == "robot" else RETRY_MAX
        w["retry_after"] = round(min(most, RETRY_MIN * 1.5 ** min(w["tries"] - 1, 6)) * random.uniform(0.75, 1.25), 1)
        w["never_since"] = (w.get("never_since") or now) if _never(x, alone, live) else None
        return {"wait": True, "ticket": w["ticket"], "retry_after": w["retry_after"], "why": w["why"], "need": need,
                "free": max(0, free), "position": len(behind) + 1, "reason": "local_capacity",
                "wait_reason": "pressure" if stall else "memory" if need > free else "priority",
                **({"never": True} if w["never_since"] and now - w["never_since"] >= REFUSE_AFTER else {})}


def _grant(*, key: str, business_id: str | None, kind: str, name: str, command: str, run_id: str | None,
           need: int, cap: int, partial: bool, note: str, m: dict | None, w: dict | None, now: float,
           ops: list[Op], free: int | None) -> Op:
    op = Op(business_id=business_id, kind=kind, name=name, key=key, command=command, run_id=run_id, need=need,
            cap=cap, partial=partial, note=note, asked_at=w["since"] if w else now, m=m)
    op.free_at_start = free
    op.others = [{"name": o.name, "business_id": o.business_id, "kind": o.kind, "using": o.using} for o in ops]
    if w:
        op.host_tries = int(w.get("host_tries") or 0)
        op.host_wait_s = round(now - w["host_since"], 1) if w.get("host_since") else 0.0
        op.host_reason = w.get("host_reason") or ""
    _ops[op.id] = op
    if w:
        _waiting.pop(w["ticket"], None)
    if m is not None:
        ensure_watchdog()
    return op


HOST_OUTCOME = {"ok": "ok", "failed": "failed", "timeout": "failed", "killed_cap": "stopped",
                "killed_pressure": "stopped", "stopped": "stopped", "yielded": "yielded", "unused": "unused"}


def _host_note(what: str, kind: str, name: str, business_id: str | None, **kw) -> None:
    _host_log.append({"at": time.time(), "what": what, "kind": kind, "name": name, "business_id": business_id, **kw})


def _host_confirm(op: Op, ask: dict) -> dict:
    """Ask outside _lock and bind the grant to a capped worker before returning it."""
    c = host_arbiter.client()
    operation = ask.get("scope") == "operation"
    if c is None and not operation:
        return {"op": op}
    t0 = time.time()
    unavailable = _host_unready() if operation else None
    worker = None
    host_name = (f"{clean(op.name)[:46]}-{hashlib.sha256(op.key.encode()).hexdigest()[:12]}"
                 if ask.get("lane") == "interactive" else clean(op.name))
    if operation:
        from . import ram_cgroup
        worker = ram_cgroup.worker_rel(op.id)
    try:
        ans = None if unavailable or c is None else c.acquire(
                        mb=ask["mb"], min_mb=ask["min_mb"], duration_s=ask["duration_s"], kind=op.kind,
                        name=host_name, started_at=ask["since"], attempt=ask["attempt"],
                        yieldable=op.kind != "p34", scope=ask.get("scope", "burst"),
                        heavy=ask.get("heavy", False), worker=worker, lane=ask.get("lane"))
    except Exception:
        ans = None
    took = time.time() - t0
    if ans is None:
        _host_note("unavailable", op.kind, op.name, op.business_id)
        if not operation:
            return {"op": op}
        ans = host_arbiter.Deny(reason="no_room", why=unavailable or
                               "the shared host did not confirm admission; no process was started",
                               retry_after_s=5.0, attempt=ask["attempt"])
    if isinstance(ans, host_arbiter.Grant):
        with _lock:
            alive = op.id in _ops and not op.killed and not (not operation and host_admission_required())
            if alive:
                op.host_lease, op.host_mb, op.host_would = ans.lease, ans.mb * MIB, ans.would
                op.operation_scope = operation
                if ans.would and ans.would.get("granted") is False:
                    op.host_reason = f"would:{ans.would.get('reason') or 'no_room'}"
                if ans.mb < ask["mb"]:
                    op.need = (min(op.need, ans.mb * MIB) if operation else
                               max(int(ask["floor"]), op.need - (ask["mb"] - ans.mb) * MIB))
                    op.partial = True
                if operation:
                    op.cap = min(op.cap or op.need, op.need, ans.mb * MIB)
        if not alive:
            c.release(ans.lease, 0, "unused")
            _give_back(op)
            return {"gave_up": "the operation stopped or host enforcement changed before admission completed",
                    "reason": "admission_changed"}
        c.track(ans.lease, op.id, kind=op.kind, name=host_name, mb=ans.mb, min_mb=ask["min_mb"],
                duration_s=ask["duration_s"], started_at=ask["since"], yieldable=op.kind != "p34",
                scope=ask.get("scope", "burst"), heavy=ask.get("heavy", False), ttl_s=ans.ttl_s, worker=worker,
                lane=ask.get("lane"))
        would = ans.would if ans.would and ans.would.get("granted") is False else None
        _host_note("would" if would else "granted", op.kind, op.name, op.business_id, mb=ans.mb,
                   wait_s=float((would or {}).get("retry_after_s") or 0), reason=(would or {}).get("reason"))
        if operation:
            try:
                from . import ram_cgroup
                op.cgroup_path = ram_cgroup.prepare(op.id, op.cap)
            except Exception as exc:
                _give_back(op)
                words = f"the worker's kernel memory limit could not be prepared; no command started: {exc}"
                _host_note("gave_up", op.kind, op.name, op.business_id, reason="worker_limit_unavailable")
                return {"gave_up": words, "why": words, "reason": "worker_limit_unavailable"}
            with _lock:
                usable = _ops.get(op.id) is op and not op.killed
            if not usable:
                _give_back(op)
                c.release(ans.lease, 0, "unused")
                ram_cgroup.remove(op.cgroup_path)
                return {"gave_up": "the operation ended before its memory limit was prepared",
                        "reason": "admission_changed"}
        return {"op": op}
    d: host_arbiter.Deny = ans
    if not operation and ask["floor"] < op.need and ask["floor"] <= ask["g_free"]:
        with _lock:
            if op.id in _ops:
                op.need, op.partial, op.host_reason = max(int(ask["floor"]), int(ask["g_free"])), True, d.reason
        _host_note("denied", op.kind, op.name, op.business_id, mb=ask["mb"], reason=d.reason, started=True)
        return {"op": op}
    now = time.time()
    w = ask["w"] or {"ticket": db.new_id("ramw"), "key": op.key, "business_id": op.business_id, "kind": op.kind,
                     "name": op.name, "priority": PRIORITY.get(op.kind, 1), "since": ask["since"], "tries": 0,
                     "run_id": op.run_id}
    words = _taught(ask["fields"], f"it waits for the shared host: {d.why}" if d.why else
                    "it waits for the shared host: no burst room above your plan's guarantee now")
    gave_up = d.final
    with _lock:
        _ops.pop(op.id, None)
        w.update(ask["fields"], seen=now, tries=int(w.get("tries") or 0) + 1, woken=None, host_wait=True,
                 host_name=host_name,
                 host_since=w.get("host_since") or ask["since"], host_reason=d.reason,
                 wait_reason=d.wait_reason,
                 host_tries=max(d.attempt, int(w.get("host_tries") or 0) + 1), tries_left=d.tries_left,
                 host_retry_at=now + d.retry_after_s, host_why=words, why=words, fits_since=None,
                 retry_after=round(max(1.0, d.retry_after_s), 1), host_ask_s=round(took, 3))
        if not gave_up:
            _waiting[w["ticket"]] = w
            if ask["bell"] is not None:
                _bells[w["ticket"]] = ask["bell"]
        else:
            _waiting.pop(w["ticket"], None)
            _bells.pop(w["ticket"], None)
    _freed()
    if gave_up:
        if c is not None:
            c.cancel(op.kind, host_name)
        out = _gave_up(op, w, d, ask["fields"]["need"], now)
        _host_note("gave_up", op.kind, op.name, op.business_id, mb=ask["mb"], reason=d.reason,
                   tries=w["host_tries"], wait_s=round(now - w["host_since"], 1))
        return out
    _host_note("denied", op.kind, op.name, op.business_id, mb=ask["mb"], reason=d.reason,
               wait_s=round(d.retry_after_s, 1))
    return {"wait": True, "ticket": w["ticket"], "retry_after": w["retry_after"], "why": words,
            "need": ask["fields"]["need"], "free": max(0, ask["free"]), "position": ask["position"], "host_wait": True,
            "tries_left": d.tries_left, "reason": d.reason, "wait_reason": d.wait_reason}


def plan_size() -> str | None:
    hl = host_info.live()
    return host_info._size(int(hl["baseline_mb"])) if hl else None


def _gave_up(op: Op, w: dict, d: host_arbiter.Deny, need: int, now: float) -> dict:
    """The shared host refused the operation its tries: this run does not happen."""
    tries, waited = int(w.get("host_tries") or 0), now - float(w.get("host_since") or now)
    g = plan_size() or "its guaranteed memory"
    why = f" ({d.why.rstrip('.')})" if d.why else ""
    if d.reason == "too_big":
        words = (f"{clean(op.name)} cannot run here: it needs {fmt(need)}, more than this shared machine can ever "
                 f"lend above your plan's {g}{why}. Make it fit in $HCB_RAM_MB (smaller chunks).")
    else:
        words = (f"{clean(op.name)} gave up after {tries} {'try' if tries == 1 else 'tries'} ({_dur(waited)}): it "
                 f"needs {fmt(need)} and your plan guarantees {g}; the shared host had no burst room{why}. Make it "
                 "fit in $HCB_RAM_MB (smaller chunks), or try again later.")
    return {"gave_up": words, "why": d.why, "reason": d.reason, "tries": tries, "waited_s": round(waited, 1),
            "need": need, "guarantee": g, "wait_reason": d.wait_reason, "short": op.short, "light": op.light}


def cancel(ticket: str | None) -> None:
    """A waiting operation gave up (`hcb ram run` past its --max-wait): those behind it may start now (_review); one that waited for the shared host tells it (statistics)."""
    with _lock:
        gone = _waiting.pop(ticket or "", None)
        _bells.pop(ticket or "", None)
    if gone is not None:
        if gone.get("host_wait"):
            c = host_arbiter.current()
            if c is not None:
                c.cancel(gone["kind"], gone.get("host_name") or clean(gone["name"]))
        _freed()


def drop_wait(key: str, reason: str) -> bool:
    bells = []
    with _lock:
        for t, w in _waiting.items():
            if w["key"] == key and t in _bells:
                _dropped[t] = reason
                bells.append(_bells[t])
    for bell in bells:
        bell.set()
    return bool(bells)


def wait_for(*, business_id: str | None, kind: str, name: str, command: str = "", max_wait: float = P34_MAX_WAIT,
             deadline: float | None = None, on_wait: Callable[[dict], None] | None = None, **kw) -> Op:
    """Wait for admission, bounded by max_wait and the menu deadline."""
    if threading.current_thread().name == SUPERVISOR_THREAD:
        max_wait = 0
    t0, ticket = time.time(), None
    last: dict = {}
    bell = threading.Event()
    try:
        while True:
            with _lock:
                why = _dropped.pop(ticket, None) if ticket else None
            why = why or _held_off(business_id)
            if why:
                if ticket:
                    cancel(ticket)
                    ticket = None
                raise Stopped(why)
            if deadline is not None and time.time() >= deadline:
                if ticket:
                    cancel(ticket)
                    ticket = None
                raise PastDeadline(f"{name or kind}: its admission deadline passed; no process was started",
                                   **_admission_details(last, time.time() - t0))
            bell.clear()
            got = lease(business_id=business_id, kind=kind, name=name, command=command, ticket=ticket,
                        bell=bell, **kw)
            with _lock:
                why = _dropped.pop(ticket, None) if ticket else None
            if why:
                if "op" in got:
                    _give_back(got["op"])
                elif got.get("ticket") and got["ticket"] != ticket:
                    cancel(got["ticket"])
                raise Stopped(why)
            if "too_big" in got:
                raise HostRefused(got["too_big"], reason="too_big", **_admission_details(got, time.time() - t0,
                                                                                      include_reason=False))
            if got.get("never"):
                ticket = got["ticket"]
                raise HostRefused(got["why"], reason="never_free",
                                  **_admission_details(got, time.time() - t0, include_reason=False))
            if "op" in got and _held_off(business_id):
                _give_back(got["op"])
                continue
            if "op" in got:
                if deadline is not None and time.time() >= deadline:
                    _give_back(got["op"])
                    raise PastDeadline(f"{name or kind}: its admission deadline passed; no process was started",
                                       **_admission_details(last, time.time() - t0))
                return got["op"]
            if "gave_up" in got:
                ticket = None
                raise HostRefused(got["gave_up"], **_admission_details(got, time.time() - t0))
            ticket = got["ticket"]
            last = got
            if on_wait is not None:
                try:
                    on_wait({**_admission_details(got, time.time() - t0), "why": got.get("why", "")})
                except Exception:
                    pass
            if time.time() - t0 >= max_wait:
                raise HostRefused(f"{name or kind}: its admission wait ended; no process was started",
                                  **_admission_details(last, time.time() - t0))
            until = max_wait - (time.time() - t0) + 0.5
            if deadline is not None:
                until = min(until, deadline - time.time() + 0.05)
            bell.wait(max(0.05 if deadline is not None else 0.5, min(got["retry_after"], until)))
    finally:
        if ticket:
            cancel(ticket)
            with _lock:
                _dropped.pop(ticket, None)


def _held_off(business_id: str | None) -> str | None:
    from . import codex_runner
    if codex_runner.SHUTTING_DOWN.is_set():
        return "the app is stopping"
    if not business_id:
        return None
    try:
        b = db.business(business_id)
    except Exception:
        return None
    if b is None:
        return "the business was deleted"
    return {"archived": "the business was archived", "paused": "DATA was switched off"}.get(b["status"])


def owns(pid: int, lease_id: str) -> bool:
    """A process `hcb ram run` started for this lease: it leads its own process group and carries HCB_RAM_LEASE=<lease> in its environment — a robot cannot point the watchdog at any other process."""
    if not _safe(pid):
        return False
    e = resources.proc_entry(PROC, pid)
    if not e or e[1] != pid:
        return False
    return f"HCB_RAM_LEASE={lease_id}" in (resources._text(f"{PROC}/{pid}/environ") or "").split("\0")


def started(op: Op, pid: int, *, wrapper_pid: int | None = None) -> None:
    op.pid = op.pgid = int(pid)
    op.wrapper_pid = int(wrapper_pid) if wrapper_pid else None
    op.started_at = time.time()
    _sample(op, first=True)


def _sample(op: Op, *, first: bool = False) -> None:
    """One measurement of one operation outside the watchdog's checks (its start, a short one's first seconds); its peak kept."""
    try:
        _measure(op, _service_table(), first=first)
    except Exception:
        pass


def get(op_id: str | None) -> Op | None:
    with _lock:
        return _ops.get(op_id or "")


def finish(op: Op, exit_code: int | None = None, *, maxrss: int = 0, outcome: str | None = None,
           reason: str = "") -> dict:
    """The operation ended: its memory goes back, and what it used is recorded (`ram_ops`)."""
    if (op.operation_scope or op.enforcement_drain) and _operation_alive(op):
        with _lock:
            op.pending_finish = {"exit_code": exit_code, "maxrss": maxrss, "outcome": outcome, "reason": reason}
        out = op.killed or outcome or ("ok" if exit_code == 0 else "failed")
        return {"id": op.id, "outcome": out, "reason": op.reason or reason, "peak": op.peak,
                "peak_rss": op.peak_rss, "peak_swap": op.peak_swap, "peak_source": "watchdog",
                "seconds": round(time.time() - (op.started_at or op.granted_at), 1), "said": "",
                "advice": "", "recorded": False}
    with _lock:
        mine = _ops.pop(op.id, None) is not None
    if mine:
        _freed()
    now = time.time()
    secs = now - (op.started_at or op.granted_at)
    quick = secs < EXIT_WINDOW
    source = "watchdog" if op.started_at or op.peak else ""
    own = maxrss > 0 and (op.spawn_hwm is None or maxrss > op.spawn_hwm + EXIT_SLACK)
    if own and maxrss > op.peak_rss and (not op.peak or quick):
        op.peak = max(op.peak, maxrss + op.peak_swap)
        op.peak_rss = maxrss
        source = "exit"
    elif op.started_at and quick and not op.seen and not own:
        op.peak = op.peak_rss = op.peak_swap = 0
        source = "short"
    elif op.started_at and quick and op.hwm + op.peak_swap > op.peak:
        op.peak, op.peak_rss = op.hwm + op.peak_swap, op.hwm
    at_limit = 0
    under = False
    if mine and op.cgroup_path and op.cap and not op.killed and exit_code != 0:
        from . import ram_cgroup
        if ram_cgroup.oom_killed(op.cgroup_path):
            op.peak, op.peak_rss = max(op.peak, op.cap), max(op.peak_rss, op.cap)
            source = "watchdog"
            if op.ceiling and op.cap >= op.ceiling and outcome in (None, "failed"):
                outcome, at_limit = "killed_cap", op.cap
                reason = _at_limit_words(op) + (f" ({reason})" if reason else "")
            else:
                reason = (f"the kernel stopped it at its memory limit of {fmt(op.cap)} — its next run reserves more"
                          + (f" ({reason})" if reason else ""))
                under = outcome in (None, "failed")
    if op.cgroup_path and op.cap and op.peak > op.cap and op.killed not in ("killed_cap", "killed_pressure"):
        _log.warning("memory: %s read at %s, over its kernel limit of %s (source %s) — recorded at that limit",
                     label(op, op.business_id), fmt(op.peak), fmt(op.cap), source)
        op.peak_rss = min(op.peak_rss, op.cap)
        op.peak_swap = min(op.peak_swap, op.cap - op.peak_rss)
        op.peak = op.peak_rss + op.peak_swap
    out = op.killed or outcome or ("ok" if exit_code == 0 else "failed")
    why = op.reason or reason
    try:
        if not mine:
            raise _Ended()
        db.insert("ram_ops", {
            "id": op.id, "business_id": op.business_id, "kind": op.kind, "name": op.name, "key": op.key,
            "command": op.command, "run_id": op.run_id, "need": op.need, "cap": op.cap, "partial": int(op.partial),
            "asked_at": op.asked_at, "started_at": op.started_at, "ended_at": now,
            "waited_s": round(op.granted_at - op.asked_at, 1), "peak": op.peak, "peak_rss": op.peak_rss,
            "peak_swap": op.peak_swap, "peak_source": source, "exit_code": exit_code, "outcome": out,
            "reason": why[:500],
            "limit_bytes": op.limit, "in_use_at_start": op.in_use_at_start, "free_at_start": op.free_at_start,
            "others": db.jdump(op.others[:8]), "note": op.note,
            "host_mb": op.host_mb, "host_wait_s": op.host_wait_s, "host_tries": op.host_tries,
            "host_reason": op.host_reason[:100], "lane": op.lane})
        db.x("DELETE FROM ram_ops WHERE key=? AND id NOT IN (SELECT id FROM ram_ops WHERE key=? "
             "ORDER BY ended_at DESC LIMIT ?)", (op.key, op.key, HISTORY_KEEP))
    except _Ended:
        pass
    except Exception as e:
        events.emit("error", f"memory: could not record {label(op, op.business_id)}: {e}", business_id=op.business_id)
    if mine and op.host_lease:
        c = host_arbiter.current()
        if c is not None:
            c.release(op.host_lease, int(op.peak / MIB), HOST_OUTCOME.get(out, "stopped"))
    if mine and op.cgroup_path:
        from . import ram_cgroup
        ram_cgroup.remove(op.cgroup_path)
    tip = advice(op.kind, out, op.peak, op.cap, op.need)
    if under and out == "failed" and mine and op.kind == "robot":
        tip = _regrow_advice(op) or tip
    return {"id": op.id, "outcome": out, "reason": why, "peak": op.peak, "peak_rss": op.peak_rss,
            "peak_swap": op.peak_swap, "peak_source": source, "seconds": round(secs, 1),
            "said": _said(op, out, why, secs, source),
            "advice": tip, "recorded": mine,
            **({"at_limit": at_limit, "own_cap": op.own_cap} if at_limit else {}),
            **({"under_reserved": True, "partial": op.partial} if under and out == "failed" else {})}


def _regrow_advice(op: Op) -> str:
    try:
        nxt = estimate(op.key, work=op.command)["need"]
    except Exception:
        return ""
    if not nxt:
        return ""
    nxt = min(int(nxt), op.ceiling) if op.ceiling else int(nxt)
    return (f"The kernel stopped it at its memory limit of {fmt(op.cap)}: it needs more. Run it again as it is — its "
            f"next run waits for {fmt(nxt)}, under this name or another (a lower --expect does not lower that); or "
            "make it lighter (read in chunks, fewer columns, compact dtypes — skills/ram.md).")


def kill_retry_at(op: Op, end: dict, now: float | None = None) -> float | None:
    if op.kind not in ("collector", "monitor") or not end.get("under_reserved") or end.get("partial"):
        return None
    try:
        streak = estimate(op.key, op.command)["streak"]
    except Exception:
        return None
    return (now or time.time()) + KILL_RETRY_S if 0 < streak <= KILL_RETRIES else None


class _Ended(Exception):
    """finish() of an operation that was ended (and recorded) already."""


OWN_LIMIT = {"collector": ("--mem", "register it again with a higher one (`hcb collector add --name … --cmd … "
                                    "--every … --mem SIZE`)"),
             "robot": ("--max", "run it with a higher `--max SIZE`")}


def _at_limit_words(op: Op) -> str:
    if op.own_cap:
        flag, how = OWN_LIMIT.get(op.kind, ("", "give it a higher limit"))
        return (f"the kernel stopped it at its own memory limit of {fmt(op.cap)}" + (f" (its {flag})" if flag else "")
                + f" — it needs more, and every run gets that same limit: make it lighter, or {how}")
    return (f"the kernel stopped it at what one operation may use here ({fmt(op.cap)}"
            + (f" of the service's {fmt(op.limit)}" if op.limit else "")
            + ") — it needs more, and no run gets more here: make it lighter")


TOO_SHORT = "too short to measure its memory"


def _peak_words(peak: int, rss: int, swap: int) -> str:
    return f"{fmt(peak)} (RAM {fmt(rss)} + swap {fmt(swap)})" if swap >= MB else fmt(peak)


def _said(op: Op, out: str, why: str, secs: float, source: str = "") -> str:
    """The operation's end in a line, for its own business (its robot's `hcb ram run`, its console)."""
    peak = _peak_words(op.peak, op.peak_rss, op.peak_swap)
    what = label(op, op.business_id)
    if out in STOPPED:
        return (f"{what} {OUTCOME_WORDS[out]} after {_brief(secs)} "
                + (f"({TOO_SHORT})" if source == "short" else f"at {peak}") + f": {why}")
    return (f"{what} {OUTCOME_WORDS.get(out, out)} in {_brief(secs)}; "
            + (TOO_SHORT if source == "short" else f"memory peak {peak}")
            + (f" (it was given {fmt(op.need)} of the {fmt(op.cap)} it may use)" if op.partial else
               f"; it may use up to {fmt(op.cap)}" if op.cap else ""))


def advice(kind: str, outcome: str, peak: int, cap: int, need: int) -> str:
    """What the robot does about it, in a sentence or two ('' when nothing)."""
    lighter = ("read the input in chunks (pyarrow iter_batches, pandas chunksize), keep only the columns and rows you "
               "use, compact dtypes (float32, category), write the output as you go, or (an analysis only — never the "
               "P34 tables) sample down — skills/ram.md")
    if outcome == "killed_cap":
        return (f"It needs less memory to run here (its limit is {fmt(cap)}): {lighter}. Then run it again"
                + (" (`hcb collector run NAME` measures it)." if kind in ("collector", "monitor") else "."))
    if outcome == "killed_pressure":
        return (f"The machine ran out of memory, and this was furthest over what it reserved ({fmt(need)}): its next "
                f"run waits for {fmt(peak)} to be free. Make it lighter, or declare what it needs (--expect).")
    if outcome == "yielded":
        return ("The shared host needed the memory it lent back. Make it resumable — write its output as it goes "
                "and skip what is done when HCB_RAM_ATTEMPT > 1 — and run it with `hcb ram run --retry 3`; or make "
                "it fit in the plan's guarantee ($HCB_RAM_MB, smaller chunks) so it never borrows — skills/ram.md.")
    if outcome in ("ok", "failed") and need and peak > need + OVER_SLACK:
        return f"It used more than it reserved ({fmt(need)}); its next run reserves what it used."
    return ""



def _tail(fh, keep: int | None) -> str:
    fh.flush()
    size = fh.seek(0, os.SEEK_END)
    fh.seek(max(0, size - keep * 4) if keep else 0)
    text = fh.read().decode("utf-8", "replace")
    return text[-keep:] if keep else text


def _reap(proc: subprocess.Popen, timeout: float | None, op: Op | None = None) -> tuple[int, int, bool]:
    start = sampled = time.monotonic()
    deadline = start + timeout if timeout else None
    timed_out, termed = False, None
    nap, gap = 0.05, FAST_FIRST
    while True:
        try:
            pid, status, ru = os.wait4(proc.pid, os.WNOHANG)
        except ChildProcessError:
            return (proc.returncode if proc.returncode is not None else -1), 0, timed_out
        if pid:
            code = os.waitstatus_to_exitcode(status)
            proc.returncode = code
            return code, ru.ru_maxrss * (1 if sys.platform == "darwin" else 1024), timed_out
        now = time.monotonic()
        wake = nap
        if op is not None and now - start < FAST_FOR:
            if now - sampled >= gap:
                _sample(op)
                sampled = now = time.monotonic()
                gap = min(FAST_EVERY, gap * 1.5)
            wake = min(nap, max(0.005, sampled + gap - now))
        if deadline and now > deadline and termed is None:
            timed_out, termed = True, now
            _signal_group(proc.pid, signal.SIGTERM)
        elif termed is not None and now - termed > KILL_GRACE:
            _signal_group(proc.pid, signal.SIGKILL)
            termed = float("inf")
        time.sleep(wake)
        nap = min(0.5, nap * 1.5)


def _end_group(pgid: int, grace: float = KILL_GRACE) -> None:
    """A stopped operation's process group is gone within `grace` (KILL_GRACE), or it is SIGKILLed — also when its leader (a shell) ended first and left a child that ignores SIGTERM."""
    deadline = time.monotonic() + grace
    while time.monotonic() < deadline:
        try:
            os.killpg(pgid, 0)
        except (ProcessLookupError, PermissionError):
            return
        time.sleep(0.2)
    _signal_group(pgid, signal.SIGKILL)


OOM_SELF = "/proc/self/oom_score_adj"
OPERATION_OOM_ADJ = 1000


def burst_adj() -> int | None:
    c = host_arbiter.current()
    o = (c.oom() if c is not None else None) or ((host_info.live() or {}).get("oom") or {})
    v = o.get("burst_adj")
    return v if isinstance(v, int) and not isinstance(v, bool) and 0 <= v <= 1000 else None


def _oom_shim(args: Any, shell: bool, adj: int) -> list:
    if shell:
        inner = ["/bin/sh", "-c", args]
    elif isinstance(args, (str, bytes, os.PathLike)):
        inner = [args]
    else:
        inner = list(args)
    return ["/bin/sh", "-c", f'{{ echo {int(adj)} > {shlex.quote(OOM_SELF)}; }} 2>/dev/null; exec "$@"', "sh", *inner]


def run_process(op: Op | None, args: Any, *, shell: bool = False, cwd: str | None = None, env: dict | None = None,
                timeout: float | None = None, input_text: str | None = None, stderr_apart: bool = False,
                keep: int | None = 4000) -> dict:
    env = dict(env if env is not None else os.environ)
    if op is not None:
        if op.killed or get(op.id) is not op:
            raise Stopped(op.reason or "its memory reservation ended before the command started")
        env["HCB_RAM_LEASE"] = op.id
        env["HCB_RAM_MB"] = str(max(1, int((op.cap or op.need) / MB)))
        op.launcher = "sh" if shell else None
    where = env.get("TMPDIR") if os.path.isdir(env.get("TMPDIR") or "") else None
    with tempfile.TemporaryFile(dir=where) as fo, tempfile.TemporaryFile(dir=where) as fe:
        hwm = _hwm()
        adj = burst_adj() if op is not None and op.host_lease and host_enforcing() else None
        if op is not None and op.operation_scope and op.cgroup_path and op.host_lease:
            adj = OPERATION_OOM_ADJ
        if adj is not None:
            args, shell, op.launcher = _oom_shim(args, shell, adj), False, "sh"
        if op is not None and op.cgroup_path:
            from . import ram_cgroup
            args, shell = ram_cgroup.wrap(args, shell, op.cgroup_path), False
        with _lock:
            if op is not None and (op.killed or _ops.get(op.id) is not op):
                raise Stopped(op.reason or "its memory reservation ended before the command started")
            proc = subprocess.Popen(args, shell=shell, cwd=cwd, env=env,
                                    stdin=subprocess.PIPE if input_text is not None else subprocess.DEVNULL,
                                    stdout=fo, stderr=fe if stderr_apart else subprocess.STDOUT, start_new_session=True)
            if op is not None:
                op.pid = op.pgid = proc.pid
                op.started_at = time.time()
        if op is not None:
            after = _hwm()
            op.spawn_hwm = None if hwm is None and after is None else max(hwm or 0, after or 0)
            started(op, proc.pid)
        if input_text is not None:
            try:
                assert proc.stdin is not None
                proc.stdin.write(input_text.encode())
                proc.stdin.close()
            except (BrokenPipeError, OSError):
                pass
        code, maxrss, timed_out = _reap(proc, timeout, op)
        if timed_out or (op is not None and op.killed):
            _end_group(proc.pid, op.kill_grace if op is not None and op.killed else KILL_GRACE)
        return {"code": code, "out": _tail(fo, keep), "err": _tail(fe, keep) if stderr_apart else "",
                "maxrss": maxrss, "timed_out": timed_out}



def _stop(op: Op, outcome: str, reason: str, *, grace: float | None = None, told: str | None = None) -> bool:
    """SIGTERM to its process group now, SIGKILL `grace` s later (the watchdog; KILL_GRACE unless a yield gave it time to save its work)."""
    with _lock:
        if op.id not in _ops or op.killed:
            return False
        op.killed, op.reason, op.kill_at = outcome, reason, time.time()
        op.stopped_at = op.kill_at
        op.kill_grace = max(KILL_GRACE, float(grace or 0))
    _signal_group(op.pgid, signal.SIGTERM)
    events.emit("supervisor", f"memory: {label(op, op.business_id)} stopped — {reason}", business_id=op.business_id,
                run_id=op.run_id)
    if op.kind == "robot":
        notice(op.business_id, told or (f"The app stopped your command `{op.name}`: {reason}. "
                                        + advice(op.kind, outcome, op.using, op.cap, op.need)), run_id=op.run_id)
    return True


def _give_back(op: Op) -> None:
    """A grant whose operation will not start after all (wait_for: its business changed meanwhile): its memory and any lease of the shared host go back at once."""
    with _lock:
        mine = _ops.pop(op.id, None) is not None
    if mine and op.host_lease:
        c = host_arbiter.current()
        if c is not None:
            c.release(op.host_lease, 0, "unused")
    if mine and op.cgroup_path:
        from . import ram_cgroup
        ram_cgroup.remove(op.cgroup_path)
    _freed()


def give_back(op: Op) -> None:
    _give_back(op)


def _admission_details(got: dict, waited: float, *, include_reason: bool = True) -> dict:
    """Bounded structured admission context; never a process command, a workspace path or a peer's identity."""
    out = {k: got.get(k) for k in ("reason", "wait_reason", "need", "free") if got.get(k) is not None}
    if not include_reason:
        out.pop("reason", None)
    out["waited_s"] = round(max(0, waited), 1)
    out["why"] = one_line(got.get("why") or "", 500)
    return out


class AdmissionFailure(Exception):
    """Admission refused or timed out before a child started, with optional structured diagnostics."""

    def __init__(self, message: str, **details):
        super().__init__(message)
        self.details = details


class PastDeadline(AdmissionFailure):
    pass


class Stopped(Exception):
    """wait_for: the operation was stopped while it waited for memory — its business was archived, switched off or deleted (stop_business), or the app is stopping (codex_runner.SHUTTING_DOWN)."""


class HostRefused(AdmissionFailure):
    """wait_for: admission could not be obtained (its wait ended, or it cannot safely grant that much)."""


def stop_business(business_id: str, reason: str, *, keep: tuple[str, ...] = ()) -> int:
    bells, dropped, host_waiters = [], 0, []
    with _lock:
        ops = [o for o in _ops.values() if o.business_id == business_id and not o.killed and o.kind != "p34" and
               o.name not in keep]
        for t, w in list(_waiting.items()):
            if w["business_id"] == business_id:
                _waiting.pop(t, None)
                if w.get("host_wait") and w.get("lane") == "interactive":
                    host_waiters.append(w)
                dropped += 1
                if t in _bells:
                    _dropped[t] = reason
                    bells.append(_bells[t])
    for bell in bells:
        bell.set()
    c = host_arbiter.current() if host_waiters else None
    if c is not None:
        for w in host_waiters:
            c.cancel(w["kind"], w.get("host_name") or clean(w["name"]))
    for o in ops:
        _stop(o, "stopped", reason)
    if dropped:
        _freed()
    return len(ops)


def stop_all(reason: str) -> int:
    with _lock:
        ops = [o for o in _ops.values() if not o.killed and o.kind != "p34"]
    for o in ops:
        _stop(o, "stopped", reason)
    return len(ops)



def host_yield(lease: str | None, mb: int, deadline_s: float, reason: str, why: str, final: bool = False,
               kill_in_s: float | None = None) -> str | None:
    """The shared host asks for memory back within `deadline_s` (its `yield` event, or a renew's reply)."""
    now = time.time()
    deadline_s = max(1.0, float(deadline_s or 30))
    enforcing = host_enforcing()
    if not lease:
        if enforcing:
            _light_yield(int(mb or 0), deadline_s, reason, why, now)
        else:
            _host_note("would_light", "-", "-", None, mb=int(mb or 0), reason=reason or "unleased_burst")
        return None
    with _lock:
        op = next((o for o in _ops.values() if o.host_lease == lease), None)
    if op is None or op.killed or op.kind == "p34":
        return None
    if not enforcing:
        _would(op, reason or "host")
        return None
    with _lock:
        op.host_reason = f"yield:{reason or 'host'}"
    grace = max(KILL_GRACE, deadline_s - 5)
    if final:
        grace = max(0.5, min(grace, float(kill_in_s if kill_in_s is not None else deadline_s) - 2))
        _host_note("final_warning", op.kind, op.name, op.business_id, mb=op.host_mb // MIB, reason=reason)
    g = plan_size() or "its guaranteed memory"
    because = f" ({why.rstrip('.')})" if why else ""
    words = (f"the shared host needed memory back{because}: it gave back the {fmt(op.host_mb)} it borrowed above your "
             f"plan's {g}")
    told = (f"The shared host needed memory back for workspaces that were using it first{because}, so your command "
            f"`{clean(op.name)}` ({fmt(op.using)}, {fmt(op.host_mb)} above your plan's {g}) was asked to stop: SIGTERM "
            f"now, SIGKILL in {grace:.0f} s — save its work. `hcb ram run --retry N` runs it again after the host's "
            f"wait ($HCB_RAM_ATTEMPT says which try); or make it fit in {g} ($HCB_RAM_MB, smaller chunks).")
    if not _stop(op, "yielded", words, grace=grace, told=told):
        return None
    _host_note("yielded", op.kind, op.name, op.business_id, mb=op.host_mb // MIB, reason=reason)
    return op.id


def _light_yield(mb: int, deadline_s: float, reason: str, why: str, now: float) -> None:
    _wd["host_hold_until"] = max(float(_wd.get("host_hold_until") or 0), now + deadline_s)
    did = []
    try:
        closed = resources.close_idle_browsers(cloud=False)
    except Exception:
        closed = {}
    n = int(closed.get("local") or 0)
    if n:
        did.append(f"closed {n} idle browser{'s' if n != 1 else ''}")
    else:
        try:
            m = machine()
            if m:
                table = _table(m)
                with _lock:
                    ops = list(_ops.values())
                cmds = [c for c in _robot_commands(table, ops) if c["using"] >= UNLEASED_STOP]
                if cmds:
                    c = max(cmds, key=lambda x: x["using"])
                    _stop_cmd(c, m, table, now, reason=(
                        f"it used {fmt(c['using'])} outside `hcb ram run` when the shared host needed memory back"
                        + (f" ({why.rstrip('.')})" if why else "")))
                    did.append(f"stopped a robot's command of {fmt(c['using'])} run outside `hcb ram run`")
        except Exception:
            pass
    did.append(f"new heavy work waits {_dur(deadline_s)}")
    try:
        events.emit("supervisor", f"memory: the shared host asked this workspace for {mb} MB back within "
                                  f"{_dur(deadline_s)}" + (f" ({why.rstrip('.')})" if why else "") + " — "
                                  + "; ".join(did))
    except Exception:
        pass
    _host_note("light", "-", "-", None, mb=mb, reason=reason or "unleased_burst")


def _host_room(room_mb: int | None = None, epoch: int | None = None) -> None:
    _freed(room=True)


def _host_using(op_id: str) -> int | None:
    """What a leased operation uses now (MiB), for its renew; None once it ended."""
    op = get(op_id)
    return None if op is None else int(op.using / MIB)


def _host_relet(op_id: str, old: str, new: str, mb: int) -> None:
    """The host had lost a lease (`unknown_lease`) and lent it again: the operation holds the new one."""
    with _lock:
        op = _ops.get(op_id)
        kept = op is not None and op.host_lease == old
        if kept:
            op.host_lease, op.host_mb = new, int(mb) * MIB
    if not kept:
        c = host_arbiter.current()
        if c is not None:
            c.release(new, 0, "unused")


def _host_lost(op_id: str, lease: str) -> None:
    """A lost operation reservation must be reacquired or yielded before work can continue."""
    with _lock:
        op = _ops.get(op_id)
        if op is not None and op.host_lease == lease:
            op.host_lease, op.host_mb, op.host_reason = None, 0, "lost"
        else:
            op = None
    if op is not None and op.operation_scope:
        _stop(op, "yielded", "the shared host lost its reservation and could not admit it again", grace=KILL_GRACE)


host_arbiter.HANDLERS.update({"yield": host_yield, "room": _host_room, "using": _host_using, "relet": _host_relet,
                              "lost": _host_lost})


def host_shutdown() -> None:
    """The app stops; host operation reservations remain until worker memory is confirmed gone."""
    try:
        host_arbiter.shutdown()
    except Exception:
        pass



def _operation_alive(op: Op, table: dict | None = None) -> bool:
    if op.cgroup_path:
        from . import ram_cgroup
        return ram_cgroup.alive(op.cgroup_path)
    if not op.pgid:
        return False
    return any(_alive(pid) for pid in _tree(_table(machine()) if table is None else table, op.pgid))


def _measure(op: Op, table: dict, *, first: bool = False) -> int:
    """Its processes' RAM + swap now (its peak kept); the number of its processes still there."""
    if not op.pgid:
        return 0
    rss = swap = 0
    seen = False
    marks: list[tuple[int, int, int]] = []
    pids = _tree(table, op.pgid)
    me = _kb(f"{PROC}/self/status")
    for p in pids:
        st = _kb(f"{PROC}/{p}/status")
        if p == os.getpid() or _as_big_as_app(st, me):
            if _app_image(p):
                continue
            st = _kb(f"{PROC}/{p}/status")
        r, s = _usage(p, st)
        rss += r
        swap += s
        if "VmRSS" not in st:
            continue
        marks.append((p, st.get("VmHWM", 0), st.get("RssFile", 0)))
        if not op.launcher or table[p][2] != op.launcher:
            seen = True
    with _lock:
        op.using = rss + swap
        if op.using > op.peak:
            op.peak, op.peak_rss, op.peak_swap = op.using, rss, swap
        for p, top, file in marks:
            file = op.files[p] = max(op.files.get(p, 0), file)
            op.hwm = max(op.hwm, top - file)
        op.seen = op.seen or (seen and not first)
    return len(pids)


def _agent_pids(table: dict, root: int, args: tuple[str, ...]) -> set[int]:
    way, pid = {root}, root
    argv = (resources._text(f"{PROC}/{root}/cmdline") or "").split("\0")[:-1]
    while len(args) > 1 and tuple(argv[1:]) != args and tuple(argv[-len(args):]) == args:
        for kid in sorted(p for p, (ppid, _, _) in table.items() if ppid == pid and p not in way):
            argv = (resources._text(f"{PROC}/{kid}/cmdline") or "").split("\0")[:-1]
            if tuple(argv[-len(args):]) == args:
                pid = kid
                way.add(kid)
                break
        else:
            break
    return way


def _robot_commands(table: dict, ops: list[Op]) -> list[dict]:
    from . import codex_runner
    with codex_runner._lock:
        agents = {rid: p for rid, p in codex_runner._procs.items() if p.poll() is None}
    roots = {rid: p.pid for rid, p in agents.items()}
    if not roots:
        return []
    leased: set[int] = set()
    for o in ops:
        if o.pgid:
            leased |= _tree(table, o.pgid)
    marks = ",".join("?" for _ in roots)
    bids = {r["id"]: r["business_id"] for r in db.q(f"SELECT id, business_id FROM runs WHERE id IN ({marks})",
                                                     list(roots))}
    out = []
    for rid, root in roots.items():
        for pid in _tree(table, root) - leased - _agent_pids(table, root, getattr(agents[rid], "agent_args", ())):
            r, s = _usage(pid)
            if r + s >= UNLEASED:
                out.append({"run_id": rid, "business_id": bids.get(rid), "pid": pid, "using": r + s,
                            "comm": table.get(pid, (0, 0, ""))[2], "cmd": _cmdline(pid)})
    return out


def _tell_unleased(cmds: list[dict], now: float) -> None:
    told = _wd["told"]
    for pid in [p for p, at in told.items() if now - at > 3600]:
        told.pop(pid, None)
    for c in cmds:
        if c["using"] >= UNLEASED and c["pid"] not in told:
            told[c["pid"]] = now
            notice(c["business_id"], f"Your command `{one_line(c['cmd'], 120)}` (pid {c['pid']}) uses {fmt(c['using'])} "
                                     "outside `hcb ram run`. When the service runs short of memory it can be stopped. "
                                     f"{HOW}", run_id=c["run_id"])


def _victim(ops: list[Op], cmds: list[dict]) -> tuple[str, Any] | None:
    over = [o for o in ops if not o.killed and o.pgid and o.kind != "p34" and o.using > o.need + OVER_SLACK]
    if over:
        return "op", max(over, key=lambda o: o.using - o.need)
    if cmds:
        return "cmd", max(cmds, key=lambda c: c["using"])
    return None


def _stop_cmd(c: dict, m: dict, table: dict, now: float, *, reason: str | None = None) -> None:
    pids = {c["pid"]} | resources.descendants(table, c["pid"])
    _signal_pids(pids, signal.SIGTERM)
    _wd["kill"].update({p: now for p in pids})
    reason = reason or (f"it used {fmt(c['using'])} outside `hcb ram run` when the service was short of memory "
                        f"({_in_use_words(m)} of {fmt(m['limit'])})")
    events.emit("supervisor", f"memory: a robot's command stopped (pid {c['pid']}: {c['cmd'][:100]}) — {reason}",
                business_id=c["business_id"], run_id=c["run_id"])
    notice(c["business_id"], f"The app stopped your command `{one_line(c['cmd'], 120)}`: {reason}. Run it again through "
                             "`hcb ram run --name N -- CMD`, lighter (skills/ram.md).", run_id=c["run_id"])


def host_enforcing(m: dict | None = None) -> bool:
    c = host_arbiter.current()
    if c is None or not c.enforcing():
        return False
    hl = (m or {}).get("host") if m is not None else host_info.live()
    return ((hl or {}).get("arbiter") or {}).get("enforced") is not False


def _collision(m: dict | None) -> bool:
    """The shared host reports a collision now (memory.json `pressure.collision`; its `pressure.enforced` not false) and enforces for this container."""
    pr = (((m or {}).get("host") or {}).get("pressure") or {})
    return bool(pr.get("collision")) and pr.get("enforced") is not False and host_enforcing(m)


def _would_collide(m: dict | None) -> bool:
    """memory.json reports a collision while the host does not enforce for this container (an older host published it in report mode too: the app only observes it)."""
    pr = (((m or {}).get("host") or {}).get("pressure") or {})
    return bool(pr.get("collision")) and not _collision(m)


def _would(op: Op, reason: str) -> None:
    with _lock:
        if op.host_reason == f"would:{reason}":
            return
        op.host_reason = f"would:{reason}"
    _host_note("would_yield", op.kind, op.name, op.business_id, mb=op.host_mb // MIB, reason=reason)


def _yield_grace() -> float:
    """SIGTERM → SIGKILL for an operation that gives its memory back by itself: the host's yield deadline (hello `policy.yield_grace_s`) less 5 s, at least KILL_GRACE."""
    c = host_arbiter.current()
    g = (c.policy().get("yield_grace_s") if c is not None else None) or 30
    return max(KILL_GRACE, float(g) - 5)


def step(now: float | None = None) -> dict:
    now = now or time.time()
    m = machine()
    _wd["m"] = m
    if m and m.get("guarantee"):
        try:
            host_arbiter.client()
        except Exception:
            pass
    if enabled() and host_admission_required(m):
        _drain_for_enforcement()
    table = _table(m) if m is not None else _service_table()
    with _lock:
        ops = list(_ops.values())
    for op in ops:
        if get(op.id) is None:
            continue
        n = _measure(op, table)
        if op.pending_finish is not None and not _operation_alive(op, table):
            finish(op, **op.pending_finish)
            continue
        if op.enforcement_drain and not _operation_alive(op, table):
            finish(op, None, outcome="yielded", reason=op.reason)
            continue
        c = host_arbiter.current()
        if (op.operation_scope and op.host_lease and not op.killed
                and (c is None or c.valid_until(op.host_lease) <= now + KILL_GRACE + WATCH_EVERY)):
            _stop(op, "yielded", "the shared host could not renew its memory reservation", grace=KILL_GRACE)
        if op.kind == "robot" and op.pgid and not n and (
                not _alive(op.wrapper_pid) or (op.killed and now - (op.stopped_at or now) > 15)):
            finish(op, None, outcome=op.killed or "stopped",
                   reason=op.reason or "its `hcb ram run` ended before it reported")
            continue
        if op.killed:
            if op.kill_at is not None and now - op.kill_at >= op.kill_grace:
                _signal_group(op.pgid, signal.SIGKILL)
                if op.cgroup_path:
                    from . import ram_cgroup
                    ram_cgroup.kill(op.cgroup_path)
                op.kill_at = None
            continue
        if op.cap and op.using > op.cap:
            _stop(op, "killed_cap", f"it used {fmt(op.using)}, over its limit of {fmt(op.cap)}")
        elif op.host_lease and op.kind != "p34" and op.using > op.need + OVER_SLACK and _collision(m):
            with _lock:
                op.host_reason = "yield:outgrown"
            _stop(op, "yielded", f"it grew to {fmt(op.using)}, past the {fmt(op.need)} it was given, while the "
                                 "shared host was short of memory — it gave its memory back before the host had to "
                                 "ask", grace=_yield_grace())
        elif op.host_lease and op.kind != "p34" and op.using > op.need + OVER_SLACK and _would_collide(m):
            _would(op, "outgrown")
            if op.wrapper_pid and not _alive(op.wrapper_pid):
                _stop(op, "stopped", "the robot command that started it ended")
        elif op.wrapper_pid and not _alive(op.wrapper_pid):
            _stop(op, "stopped", "the robot command that started it ended")
        elif op.kind == "robot" and op.pgid is None and now - op.granted_at > ATTACH_TTL:
            finish(op, None, outcome="unused", reason="its command never started")
        elif op.kind != "robot" and op.pgid is None and now - op.granted_at > APP_START_TTL:
            finish(op, None, outcome="unused", reason="it never started its process")
    for pid, at in list(_wd["kill"].items()):
        if now - at >= KILL_GRACE:
            _signal_pids([pid], signal.SIGKILL)
            _wd["kill"].pop(pid, None)
    if m is None:
        return {}
    _review(m, now)
    try:
        _robots_oom_check()
    except Exception:
        pass
    over = short(m)
    _wd["over"] = _wd["over"] + 1 if over else 0
    _wd["over_since"] = (_wd["over_since"] or now) if over else None
    _wd["checks"] += 1
    cmds: list[dict] = []
    if over or _wd["checks"] % 5 == 1:
        try:
            cmds = _robot_commands(table, ops)
            _tell_unleased(cmds, now)
        except Exception:
            cmds = []
    stopped = None
    if _wd["over"] >= OVER_CHECKS and now - _wd["last_stop"] >= PRESSURE_GAP:
        v = _victim(ops, cmds)
        if v:
            _wd["last_stop"] = now
            if v[0] == "op":
                op = v[1]
                _stop(op, "killed_pressure", f"the service was short of memory ({_in_use_words(m)} of "
                                             f"{fmt(m['limit'])}) and it used {fmt(op.using)}, the furthest over "
                                             f"what it reserved ({fmt(op.need)})")
                stopped = op.id
            else:
                _stop_cmd(v[1], m, table, now)
                stopped = v[1]["pid"]
    return {"over": over, "level": level(m), "stopped": stopped, "ops": len(ops), "commands": len(cmds)}


class Watchdog(threading.Thread):
    def __init__(self) -> None:
        super().__init__(daemon=True, name="ram-watchdog")
        self.stopping = threading.Event()

    def run(self) -> None:
        while not self.stopping.wait(WATCH_EVERY):
            try:
                step()
            except Exception:
                if time.time() - _wd["errors"] > 600:
                    _wd["errors"] = time.time()
                    events.emit("error", "memory watchdog failed:\n" + traceback.format_exc()[-1500:])


_watch: Watchdog | None = None


def ensure_watchdog() -> None:
    """Started with the orchestrator, and by the first operation given memory; once."""
    global _watch
    if not enabled():
        return
    with _lock:
        if _watch is None or not _watch.is_alive():
            _watch = Watchdog()
            _watch.start()
    try:
        host_arbiter.client()
    except Exception:
        pass



def notice(business_id: str | None, text: str, *, run_id: str | None = None) -> None:
    """A line the robots of a business read in their next `hcb` reply (`ram_notice`) — only `run_id`'s when given; each run reads each once, for NOTICE_TTL."""
    if not business_id:
        return
    with _lock:
        lst = _notices.setdefault(business_id, [])
        lst.append({"at": time.time(), "text": text, "run": run_id, "seen": set()})
        del lst[:-20]


def take_notice(business_id: str | None, run_id: str | None) -> str | None:
    """What the robot of `run_id` has not read yet, and — at most every TIGHT_TELL_EVERY — that memory is tight now."""
    if not business_id or not run_id:
        return None
    now = time.time()
    out = []
    with _lock:
        lst = _notices.get(business_id) or []
        lst[:] = [n for n in lst if now - n["at"] < NOTICE_TTL]
        for n in lst:
            if n["run"] in (None, run_id) and run_id not in n["seen"]:
                n["seen"].add(run_id)
                out.append(n["text"])
        m = _wd.get("m")
        lv = level(m) if m and enabled() else "ok"
        told = _wd["tight_told"]
        if lv in ("tight", "over", "stalling") and now - told.get(run_id, 0) > TIGHT_TELL_EVERY:
            told[run_id] = now
            out.append(f"Memory is {LEVEL_WORDS[lv]}: {_in_use_words(m)} of {fmt(m['limit'])} in use, "
                       f"{fmt(max(0, _heavy_free(m, list(_ops.values()))))} free for heavy work. Do not start anything "
                       "big outside `hcb ram run` (`hcb ram status`).")
        for r in [r for r, at in told.items() if now - at > 4 * TIGHT_TELL_EVERY]:
            told.pop(r, None)
    return "\n".join(out) or None



HOST_COUNTED = ("granted", "would", "denied", "gave_up", "yielded", "light", "would_yield", "would_light",
                "unavailable", "final_warning")


def host_view(now: float | None = None) -> dict | None:
    """The shared host as the member and the robots read it (the Resources panel's card, `hcb ram status`, `hcb whoami`, every run's memory block) — None outside a container."""
    hl = host_info.live()
    c = host_arbiter.current()
    snap = c.snapshot() if c is not None else None
    if not hl and not (snap and snap["connected"]):
        return None
    now = now or time.time()
    mode = snap["mode"] if snap and snap["connected"] else "none"
    enforcing = host_enforcing()
    base = (hl or {}).get("baseline_mb") or (snap or {}).get("baseline_mb")
    g = host_info._size(int(base)) if base else "its guaranteed memory"
    gk = (snap or {}).get("guarantee") or (hl or {}).get("guarantee")
    with _lock:
        leased = [o for o in _ops.values() if o.host_lease]
        waits = [dict(w) for w in _waiting.values() if w.get("host_wait")]
    day = [e for e in list(_host_log) if now - e["at"] < 86400]
    n = {k: sum(1 for e in day if e["what"] == k) for k in HOST_COUNTED}
    asked = n["granted"] + n["would"] + n["denied"] + n["gave_up"]
    longest = max((float(e.get("wait_s") or 0) for e in day if e["what"] == "would"), default=0.0)
    lent = sum(o.host_mb for o in leased)
    collision = bool(((hl or {}).get("pressure") or {}).get("collision"))
    if mode == "none" and host_arbiter.switch() == "off":
        line = (f"Shared host: this app does not ask it (HCB_HOST_ARBITER=off) — heavy work above your plan's {g} "
                "runs without asking, as before.")
    elif mode == "none":
        line = ("Shared host: memory admission is unavailable; new heavy work waits."
                if host_admission_required() else
                f"Shared host: no memory arbiter answers here — heavy work above your plan's {g} runs without asking "
                "it, as before.")
    elif mode == "off":
        line = f"Shared host: its memory arbiter is off — heavy work above your plan's {g} runs without asking it."
    elif not enforcing:
        took = n["would_yield"] + n["would_light"]
        line = (f"Shared host: watching — heavy work above your plan's {g} asks it first and never waits; "
                + (f"{n['would']} of the last {asked} asks (24 h) would have waited for it (longest "
                   f"{_dur(round(longest))})"
                   if n["would"] else f"none of the last {asked} asks (24 h) would have waited for it" if asked else
                   "nothing was asked in the last 24 h")
                + (f"; it would have asked for memory back {took} time{'s' if took != 1 else ''} (nothing was "
                   "stopped)." if took else "."))
    else:
        line = ("Shared host: all heavy work reserves physical memory before starting and waits when it has no room"
                + (f"; {fmt(lent)} reserved now" if lent else "")
                + f". Last 24 h: {asked} asked, {n['denied'] + n['gave_up']} refused, {n['yielded']} gave memory back, "
                  f"{n['gave_up']} gave up.")
    lines = [line]
    if enforcing:
        lines.append(f"Your plan's {g} sets its priority and capacity; each operation still needs free host memory.")
    elif gk and gk.get("kind") == "elastic":
        lines.append(f"Your plan's {g} is elastic: protected while the shared host has room; paid plans' guarantees "
                     "come first.")
    elif gk and gk.get("kind") == "firm":
        lines.append(f"Your plan's {g} is guaranteed (firm); only what heavy work borrows above it is shared.")
    if collision:
        lines.append("The shared host is short of memory right now: borrowed memory may be asked back.")
    if leased:
        lines.append("Borrowed now: " + "; ".join(f"{label(o)} {fmt(o.host_mb)}" for o in leased[:4]) + ".")
    if waits:
        lines.append("Waiting for the shared host: " + "; ".join(label(w) for w in waits[:4]) + ".")
    return {"mode": mode, "enforced": enforcing, "class": (hl or {}).get("mem_class") or (snap or {}).get("class"),
            "interactive_max_mb": (snap or {}).get("interactive_max_mb", 0),
            "interactive_slots": (snap or {}).get("interactive_slots", 0),
            "guarantee": gk, "plan": g, "collision": collision, "leased": lent,
            "leases": [{"label": label(o), "business_id": o.business_id, "mb": o.host_mb, "since": o.granted_at}
                       for o in leased],
            "waiting": [{"label": label(w), "business_id": w["business_id"], "why": w.get("why", ""),
                         "tries": w.get("host_tries"), "since": w.get("host_since") or w["since"]} for w in waits],
            "last_24h": {"asked": asked, **n}, "longest_would_s": round(longest, 1), "line": line, "lines": lines}


def _host_said(b: dict | None = None) -> str:
    """The robots' sentence about the shared host ('' outside a container, or with no arbiter asking): every run's memory block, `hcb whoami`."""
    hv = host_view()
    if not hv or hv["mode"] not in ("report", "enforce"):
        return ""
    return (("All heavy work reserves physical memory with the shared host first" if hv["enforced"] else
             f"Heavy work above your plan's {hv['plan']} asks the shared host first")
            + (" and waits its turn when it has no room" if hv["enforced"] else " (it only watches for now)")
            + (f"; it lends {fmt(hv['leased'])} now" if hv["leased"] else "")
            + ". It may ask for that memory back (outcome yielded): make long commands resumable and run them with "
              "`hcb ram run --retry 3` (skills/ram.md).")


def _machine_view(m: dict | None, ops: list[Op]) -> dict:
    if not m:
        return {"pressure": LEVEL_WORDS["unknown"]}
    free = max(0, _heavy_free(m, ops))
    return {"limit": fmt(m["limit"]), "limit_mb": int(m["limit"] / MB),
            "in_use": _in_use_words(m), "in_use_mb": int(m["in_use"] / MB),
            "free_for_heavy_work": fmt(free), "free_mb": int(free / MB),
            "one_operation_at_most": fmt(m["op_max"]), "op_max_mb": int(m["op_max"] / MB),
            "pressure": LEVEL_WORDS[level(m)],
            **({"stalled_pct_last_10s": (m.get("psi") or {}).get("full")} if m.get("psi") else {}),
            **({"files_in_tmp": files_line(m), "files_in_tmp_mb": int(m["files"] / MB)} if files_line(m) else {}),
            **_robots_view()}


def _robots_view() -> dict:
    """The robots' cap (ram_cgroup's robots leaf): what every robot's commands outside `hcb ram run` may use together — the kernel kills a command over it, never the app."""
    from . import ram_cgroup
    cap = ram_cgroup.robots_cap()
    return {"robots_commands_together_at_most": fmt(cap), "robots_cap_mb": int(cap / MB)} if cap else {}


ROBOTS_OOM_NEAR_S = 60.0


def robots_oom_lately() -> bool:
    """The kernel killed a process at the robots' cap just now: since the watchdog's last look, or in a look of the last ROBOTS_OOM_NEAR_S."""
    from . import ram_cgroup
    k = ram_cgroup.robots_oom_kills()
    prev = _wd.get("robots_oom")
    if k is None or prev is None:
        return False
    return k > prev or time.time() - float(_wd.get("robots_oom_at") or 0) <= ROBOTS_OOM_NEAR_S


def _robots_oom_check() -> None:
    from . import ram_cgroup
    k = ram_cgroup.robots_oom_kills()
    if k is None:
        return
    prev = _wd.get("robots_oom")
    if prev is not None and k > prev:
        _wd["robots_oom_at"] = time.time()
    _wd["robots_oom"] = k
    if prev is not None and k > prev:
        n = k - prev
        cap = ram_cgroup.robots_cap()
        events.emit("supervisor", f"memory: the kernel stopped {n} process{'es' if n != 1 else ''} of the robots (a "
                                  f"robot's command, or a robot itself) at the robots' cap ({fmt(cap) if cap else '?'})"
                                  ": outside `hcb ram run` the robots needed more than they may use together — the app "
                                  "kept its own memory and goes on")


def _op_line(o: Op, own: str | None) -> dict:
    return {"what": label(o, own), "yours": bool(own) and o.business_id == own, "using": fmt(o.using),
            "reserved": fmt(o.need), "limit": fmt(o.cap) if o.cap else None, "since": _dur(time.time() - o.granted_at),
            **({"note": o.note} if o.note and own and o.business_id == own else {})}


def _wait_line(w: dict, own: str | None) -> dict:
    return {"what": label(w, own), "yours": bool(own) and w["business_id"] == own, "needs": fmt(w["need"]),
            "since": _dur(time.time() - w["since"]), "why": w.get("why", "")}


def peak_text(r: dict) -> str:
    """A ram_ops row's peak in a few words: the figure when it was measured, else why there is none."""
    if too_short(r):
        return "too short to measure"
    if not measured(r):
        return "not measured"
    return fmt(int(r["peak"] or 0))


def _summary(r: dict, now: float) -> str:
    took = _brief((r["ended_at"] or now) - (r["started_at"] or r["ended_at"] or now))
    out = r["outcome"]
    when = f"{OUTCOME_WORDS.get(out, out)} {_ago(r['ended_at'], now)}"
    if r["started_at"] is None and not r["peak_source"]:
        s = when + ("" if out == "unused" else " — its process never started")
    elif too_short(r):
        s = f"{when} after {took} — {TOO_SHORT}"
    elif not trusted(r):
        s = f"{when} after {took}"
    else:
        peak = _peak_words(int(r["peak"] or 0), int(r["peak_rss"] or 0), int(r["peak_swap"] or 0))
        s = f"peak {peak} in {took}, {when}"
    s += f" ({r['reason']})" if out in STOPPED and r["reason"] else ""
    if r["waited_s"] and r["waited_s"] >= 30:
        s += f"; it waited {_dur(r['waited_s'])} for its turn"
    s += LANE_WORDS.get(r.get("lane") or "", "")
    if r["partial"]:
        s += f"; it was given {fmt(r['need'])} and sampled down"
    if r["note"]:
        s += f"; note: {r['note']}"
    return s


def yours(bid: str | None, *, days: int = 14) -> list[dict]:
    if not bid:
        return []
    now = time.time()
    rows = db.q(f"SELECT * FROM ram_ops WHERE business_id=? AND ended_at>? AND {TRUSTED_SQL} ORDER BY ended_at DESC "
                "LIMIT 300", (bid, now - days * 86400))
    by: dict[str, list[dict]] = {}
    for r in rows:
        by.setdefault(r["key"], []).append(r)
    held = {c["name"]: c for c in db.q("SELECT name, mem_held_at, mem_max FROM collectors WHERE business_id=? AND "
                                       "mem_held_at IS NOT NULL", (bid,))}
    out = []
    for key, rs in list(by.items())[:12]:
        r = rs[0]
        peaks = [int(x["peak"] or 0) for x in rs[:5] if measured(x)]
        e = {"operation": label(r, bid), "kind": r["kind"], "name": r["name"], "summary": _summary(r, now),
             "last_peak_mb": int((r["peak"] or 0) / MB) if measured(r) else None, "runs": len(rs),
             "highest_recent": fmt(max(peaks)) if peaks else peak_text(r),
             "limit": fmt(r["cap"]) if r["cap"] else None}
        others = db.jload(r["others"], []) or []
        if others:
            e["beside_it"] = "; ".join(f"{label(o, bid)} {fmt(o.get('using'))}" for o in others[:3])
        if r["free_at_start"] is not None:
            e["free_when_it_started"] = fmt(max(0, r["free_at_start"]))
        if r["kind"] == "collector" and r["name"] in held:
            e["state"] = (f"held since {_ago(held[r['name']]['mem_held_at'], now)} — it waits for you to make it "
                          "lighter (then `hcb collector add` it again, or `hcb collector run` it to test)")
        out.append(e)
    return out


def status(b: dict | None) -> dict:
    """`hcb ram status` and `hcb context`: the machine's memory now, what runs and waits, and this business's heavy operations with what each used."""
    m = machine()
    own = b["id"] if b else None
    with _lock:
        ops, waiting = list(_ops.values()), list(_waiting.values())
    out = {"machine": _machine_view(m, ops), "running": [_op_line(o, own) for o in ops],
           "waiting": [_wait_line(w, own) for w in waiting], "yours": yours(own), "how": HOW}
    hv = host_view()
    if hv:
        out["shared_host"] = {"said": " ".join(hv["lines"]), "mode": hv["mode"], "last_24h": hv["last_24h"]}
    return out


def line(b: dict | None = None) -> str:
    """One line for `hcb whoami`."""
    m = machine()
    if not m:
        return LEVEL_WORDS["unknown"]
    with _lock:
        ops = list(_ops.values())
    files = files_line(m)
    hv = host_view()
    host = (("; All heavy work reserves physical memory with the shared host first" if hv["enforced"] else
             f"; above your plan's {hv['plan']} it asks the shared host first") if hv and hv["mode"] in
            ("report", "enforce") else "")
    return (f"{fmt(max(0, _heavy_free(m, ops)))} free for heavy work of {fmt(m['limit'])} ({LEVEL_WORDS[level(m)]}); "
            f"one operation at most {fmt(m['op_max'])}"
            + (f"; {fmt(m['files'])} of files in /tmp held in memory/swap" if files else "") + host
            + " — `hcb ram status`")


RAM_HEADER = "\n\n## Machine memory (RAM) now\n"


def prompt_block(b: dict) -> str:
    """The run's instructions end with the machine's memory now and what this business's heavy work used."""
    m = machine()
    if not m:
        return ""
    with _lock:
        ops, waiting = list(_ops.values()), list(_waiting.values())
    lines = [f"Shared by every business on this machine: {fmt(m['limit'])} before the service is throttled and "
             f"swaps; {_in_use_words(m)} in use, {fmt(max(0, _heavy_free(m, ops)))} free for heavy work "
             f"({LEVEL_WORDS[level(m)]}). "
             f"One operation may use at most {fmt(m['op_max'])}."]
    files = files_line(m)
    if files:
        lines.append(files)
    host = _host_said(b)
    if host:
        lines.append(host)
    if ops:
        lines.append("Running: " + "; ".join(f"{label(o, b['id'])} {fmt(o.using)}" for o in ops[:4]) + ".")
    if waiting:
        lines.append("Waiting: " + "; ".join(f"{label(w, b['id'])} (needs {fmt(w['need'])})" for w in waiting[:4]) + ".")
    mine = yours(b["id"])[:6]
    if mine:
        lines.append("Your heavy operations, last run (`hcb ram status` for more):")
        lines += [f"- {e['operation']}: {e['summary']}" + (f" — {e['state']}" if e.get("state") else "") for e in mine]
    lines.append(HOW)
    return RAM_HEADER + "\n".join(lines)


def attach(run: dict, b: dict | None) -> dict:
    """codex_runner._start: every robot run of a business ends its instructions with prompt_block — the run before it (a replayed prompt) had its own block replaced."""
    try:
        if not b or not enabled() or run.get("kind") not in ("main", "subtask"):
            return run
        block = prompt_block(b)
        if not block:
            return run
        prompt = run.get("prompt") or ""
        i = prompt.find(RAM_HEADER)
        if i >= 0:
            j = prompt.find("\n\n## ", i + len(RAM_HEADER))
            prompt = prompt[:i] + (prompt[j:] if j >= 0 else "")
        fields = {"prompt": prompt + block}
        db.update("runs", "id", run["id"], fields)
        return {**run, **fields}
    except Exception as e:
        events.emit("error", f"adding the machine's memory to the run failed: {e}", run_id=run.get("id"),
                    business_id=run.get("business_id"))
        return run


RAN_SLACK = 60.0


def _ran(c: dict, r: dict | None, now: float) -> tuple[str, bool]:
    at = c.get("last_at")
    if r is not None and not (at and at > (r["ended_at"] or 0) + RAN_SLACK):
        return f"Last run: {_summary(r, now)}.", True
    if at:
        code = c.get("last_exit")
        how = "ran" if code is None else "finished" if code == 0 else f"failed (exit {code})"
        return f"Last run: {how} {_ago(at, now)}.", False
    return "", False


def collector_memory(b: dict, rows: list[dict]) -> dict[int, dict]:
    """The Data tab's Memory column (and `hcb collector list`, the state review's screen): per collector id {text, tip, level ok|warn|bad} — every word here."""
    now = time.time()
    with _lock:
        ops = {o.key: o for o in _ops.values()}
        waits = {w["key"]: w for w in _waiting.values()}
    out = {}
    for c in rows:
        key = op_key(b["id"], "collector", c["name"])
        last = last_measured(key)
        cap = c.get("mem_max")
        if key in ops:
            o = ops[key]
            out[c["id"]] = {"text": f"running · {fmt(o.using)}", "level": "ok",
                            "tip": f"Using {fmt(o.using)} now; it reserved {fmt(o.need)}"
                                   + (f" and is stopped above {fmt(o.cap)}." if o.cap else ".")}
            continue
        if c.get("mem_held_at"):
            peak = fmt(last["peak"]) if last else "too much"
            reached = bool(last and last["cap"] and last["outcome"] == "killed_cap" and last["peak"] <= last["cap"])
            out[c["id"]] = {"text": "held — too much memory", "level": "bad",
                            "tip": f"Stopped {_ago(c['mem_held_at'], now)} "
                                   + (f"at its memory limit of {fmt(last['cap'])}: it needed more" if reached else
                                      f"at {peak}, over its memory limit"
                                      + (f" of {fmt(last['cap'])}" if last and last["cap"] else ""))
                                   + ". A robot was asked to make it lighter; it runs again when the robot changes "
                                   f"it, when you press Run now, or by itself {_dur(c['mem_held_at'] + HOLD_RETRY_S - now)} "
                                   "from now."}
            continue
        if key in waits:
            w = waits[key]
            out[c["id"]] = {"text": "waiting for memory", "level": "warn",
                            "tip": f"Waiting {_dur(now - w['since'])} for its turn: {w.get('why', '')}."}
            continue
        newest = last_run(key)
        ran, is_row = _ran(c, newest, now)
        lead = ran + " " if ran else ""
        if last:
            peak = int(last["peak"] or 0)
            near = bool(last["cap"]) and peak > 0.8 * last["cap"]
            apart = not (is_row and newest["id"] == last["id"])
            latest = newest if is_row else last
            out[c["id"]] = {"text": f"{fmt(peak)} peak", "level": "warn" if latest["outcome"] == "yielded" else
                            "bad" if latest["outcome"] in STOPPED else "warn" if near else "ok",
                            "tip": (ran + (" " if ran and apart else "")
                                    + (f"Last measured: {_summary(last, now)}." if apart else ""))
                                   + (f" It may use up to {fmt(last['cap'])}." if last["cap"] else "")
                                   + (" Close to its limit." if near else "")}
            continue
        source = estimate(key, c.get("command"))["source"]
        if source == "short":
            out[c["id"]] = {"text": "too short to measure", "level": "ok",
                            "tip": lead + "Its runs end before the app can measure them, so it reserves "
                                   f"{fmt(min(SHORT_NEED, cap or SHORT_NEED))}"
                                   + (f" and is stopped above {fmt(cap)}." if cap else ".")}
        elif source == "legacy":
            out[c["id"]] = {"text": "not measured yet", "level": "ok",
                            "tip": lead + "Its memory is measured on its next run: its earlier runs were too short "
                                   f"for the app to measure. Until then it reserves "
                                   f"{fmt(min(LEGACY_NEED, cap or LEGACY_NEED))}"
                                   + (f" and is stopped above {fmt(cap)}." if cap else ".")}
        else:
            out[c["id"]] = {"text": "not measured yet", "level": "ok",
                            "tip": lead + "Its memory is measured on its next run. Until then it reserves as much as "
                                   "one operation may use, so it cannot crowd out other work."
                                   + (f" It is stopped above {fmt(cap)}." if cap else "")}
    return out


def view() -> dict:
    m = machine()
    now = time.time()
    with _lock:
        ops, waiting = list(_ops.values()), list(_waiting.values())
    lv = level(m)
    out: dict[str, Any] = {"enabled": enabled(), "level": lv, "level_words": LEVEL_WORDS[lv]}
    if m:
        free = max(0, _heavy_free(m, ops))
        lane, light = _lane(m), sum(_hold(o) for o in ops if o.light)
        most = max(0, _alone(m, ops))
        standing = sum(_hold(o) for o in ops if _standing(o) and not o.parent_id)
        out.update(limit=m["limit"], in_use=m["in_use"], ram=m["ram"], swap=m["swap"], free=free, op_max=m["op_max"],
                   headroom=m["headroom"], stalled_pct=(m.get("psi") or {}).get("full"), files=m.get("files") or 0,
                   files_swap=m.get("files_swap") or 0, files_line=panel_files_line(m) or None,
                   lane=lane, lane_used=light, most_free=most, services_hold=standing, ui_room=_ui_room(m),
                   line=f"{fmt(free)} free for heavy work; the service slows down above {fmt(m['limit'])} and holds "
                        f"{_in_use_words(m)}; one operation may use at most {fmt(m['op_max'])}"
                        + (f" — at most {fmt(most)} can be free for it while the services that always run hold "
                           f"{fmt(standing)}" if standing else "")
                        + f"; light collectors and monitors also have {fmt(lane)} of their own "
                          f"({fmt(min(light, lane))} in use)"
                        + f", and {fmt(_ui_room(m))} is kept for what you wait for on the page (your chat's answers).")
    out["running"] = [{"label": label(o), "business_id": o.business_id, "using": o.using, "need": o.need,
                       "cap": o.cap, "since": o.granted_at, "lane": o.lane,
                       "tip": f"Reserved {fmt(o.need)}" + (f", stopped above {fmt(o.cap)}" if o.cap else "")
                       + f"; running {_dur(now - o.granted_at)}" + LANE_WORDS.get(o.lane, "") + "."}
                      for o in ops]
    out["waiting"] = [{"label": label(w), "business_id": w["business_id"], "need": w["need"], "since": w["since"],
                       "tip": w.get("why", ""), "fits_since": w.get("fits_since")} for w in waiting]
    recent = db.q("SELECT * FROM ram_ops ORDER BY ended_at DESC LIMIT 12")
    out["recent"] = [{"label": label(r), "business_id": r["business_id"], "peak": r["peak"] if measured(r) else None,
                      "peak_words": peak_text(r), "ended_at": r["ended_at"],
                      "outcome": r["outcome"], "words": OUTCOME_WORDS.get(r["outcome"], r["outcome"]),
                      "level": "warn" if r["outcome"] in ("failed", "timeout", "yielded") else
                      "bad" if r["outcome"] in STOPPED else "ok", "tip": _summary(r, now)} for r in recent]
    out["held"] = [{"label": label({"kind": "collector", "name": c["name"], "business_id": c["business_id"]}),
                    "business_id": c["business_id"], "since": c["mem_held_at"]}
                   for c in db.q("SELECT c.name, c.business_id, c.mem_held_at FROM collectors c JOIN businesses b ON "
                                 "b.id=c.business_id WHERE c.mem_held_at IS NOT NULL AND c.status='active' AND "
                                 "b.status!='archived'")]
    out["over_since"] = _wd.get("over_since")
    out["host"] = host_view(now)
    return out


def snapshot() -> dict:
    """Compact, for reconcile.screen() and support tickets."""
    v = view()
    return {k: v.get(k) for k in ("enabled", "level", "limit", "in_use", "swap", "free", "op_max", "stalled_pct",
                                  "over_since", "files", "files_swap")} | {
        "running": [{"label": r["label"], "using": r["using"], "need": r["need"]} for r in v["running"]],
        "waiting": [{"label": w["label"], "need": w["need"], "since": w["since"], "fits_since": w["fits_since"]}
                    for w in v["waiting"]],
        "stopped_lately": [r["label"] + ": " + r["tip"] for r in v["recent"] if r["outcome"] in STOPPED][:5],
        "held": [h["label"] for h in v["held"]],
        "host": ({k: v["host"][k] for k in ("mode", "enforced", "class", "leased", "last_24h", "collision")}
                 if v.get("host") else None)}



SCRATCH_KEEP_DAYS = 2
TMPFS_ROOTS = ("/tmp", "/dev/shm")
TMP_FILES_REPORT = 200 * MB
TMP_ENTRY_SHOWN = 10 * MB
TMP_WALK_S = 3.0
TMP_FILES_TTL = 60.0
_tmp_seen: dict[str, Any] = {"at": 0.0, "out": None}
SORT_QUIET_S = 600.0
_SORT_NAME = re.compile(r"key-sort-[a-z0-9_]{8}")
_SORT_FILE = re.compile(r"[0-9]+|merge-[0-9]+-[0-9]+")
_sorts_lock = threading.Lock()


def scratch_root() -> str:
    from . import config
    return os.path.join(str(config.HOME), "tmp")


def scratch_dir(business_id: str | None) -> str | None:
    if not business_id or not re.fullmatch(r"[\w.-]+", business_id) or business_id.strip(".") == "":
        return None
    root = scratch_root()
    d = os.path.join(root, business_id)
    try:
        os.makedirs(root, mode=0o700, exist_ok=True)
        os.makedirs(d, mode=0o700, exist_ok=True)
        if os.stat(d).st_mode & 0o077:
            os.chmod(d, 0o700)
        return d
    except OSError:
        return None


def scratch_env(business_id: str | None) -> dict[str, str]:
    """TMPDIR, TMP and TEMP for one business's robots and scripts (scratch_dir); {} when it has none."""
    d = scratch_dir(business_id)
    return {"TMPDIR": d, "TMP": d, "TEMP": d} if d else {}


def _fstype(path: str, mounts: str) -> str | None:
    """The filesystem type of the mount `path` lives on (the longest mount point above it), from /proc's mounts."""
    best, kind = "", None
    p = os.path.realpath(path)
    for line in mounts.splitlines():
        f = line.split()
        if len(f) < 3:
            continue
        mp = f[1].replace("\\040", " ")
        if (p == mp or p.startswith(mp.rstrip("/") + "/")) and len(mp) >= len(best):
            best, kind = mp, f[2]
    return kind


def changed_at(st: os.stat_result) -> float:
    """When a file was last written or put where it is: the newer of its mtime and ctime."""
    return max(st.st_mtime, st.st_ctime)


def _entry_size(path: str, deadline: float) -> tuple[int, float, bool]:
    """(bytes it occupies — in RAM or swap, on a tmpfs —, its newest change, partial) of one file or folder, never following a link, stopping at `deadline` (time.monotonic)."""
    try:
        st = os.lstat(path)
    except OSError:
        return 0, 0.0, False
    total, newest = getattr(st, "st_blocks", 0) * 512, changed_at(st)
    if not os.path.isdir(path) or os.path.islink(path):
        return total, newest, False
    stack = [path]
    while stack:
        if time.monotonic() > deadline:
            return total, newest, True
        try:
            it = os.scandir(stack.pop())
        except OSError:
            continue
        with it:
            for e in it:
                try:
                    s = e.stat(follow_symlinks=False)
                except OSError:
                    continue
                total += getattr(s, "st_blocks", 0) * 512
                newest = max(newest, changed_at(s))
                if e.is_dir(follow_symlinks=False):
                    stack.append(e.path)
    return total, newest, False


def tmp_files(*, fresh: bool = False, roots: tuple | None = None, uid: int | None = None) -> dict:
    now = time.time()
    if not fresh and roots is None and _tmp_seen["out"] is not None and now - _tmp_seen["at"] < TMP_FILES_TTL:
        return _tmp_seen["out"]
    mounts = resources._text(f"{PROC}/mounts") or resources._text(f"{PROC}/self/mounts") or ""
    uid = os.getuid() if uid is None else uid
    deadline = time.monotonic() + TMP_WALK_S
    out: dict[str, Any] = {"total": 0, "roots": [], "entries": [], "partial": False, "at": now}
    env = os.environ.get("HCB_TMPFS_ROOTS")
    for root in roots or (TMPFS_ROOTS if env is None else tuple(x.strip() for x in env.split(",") if x.strip())):
        if _fstype(root, mounts) != "tmpfs":
            continue
        out["roots"].append(root)
        try:
            with os.scandir(root) as it:
                ents = list(it)
        except OSError:
            continue
        for e in ents:
            try:
                if e.stat(follow_symlinks=False).st_uid != uid:
                    continue
                folder = e.is_dir(follow_symlinks=False)
            except OSError:
                continue
            n, newest, partial = _entry_size(e.path, deadline)
            out["total"] += n
            out["partial"] = out["partial"] or partial
            out["entries"].append({"path": e.path + ("/" if folder else ""), "bytes": n,
                                   "age_s": max(0, int(now - newest)) if newest else None, "partial": partial})
    out["entries"].sort(key=lambda x: -x["bytes"])
    if roots is None:
        _tmp_seen.update(at=now, out=out)
    return out


def tmp_where(t: dict) -> str:
    roots = [r for r in t.get("roots") or []
             if any(str(e.get("path") or "").startswith(r.rstrip("/") + "/") for e in t.get("entries") or [])]
    return " and ".join(roots or (t.get("roots") or ["/tmp"])[:1])


def tmp_files_words(t: dict, n: int = 6) -> str:
    if not t.get("total"):
        return ""
    big = [e for e in t["entries"] if e["bytes"] >= TMP_ENTRY_SHOWN][:n]
    rest = len(t["entries"]) - len(big)
    names = "; ".join(f"{os.path.basename(e['path'].rstrip('/'))}{'/' if e['path'].endswith('/') else ''} "
                      f"{fmt(e['bytes'])}{'+' if e['partial'] else ''} ({_dur(e['age_s'])} old)" for e in big)
    return (f"{fmt(t['total'])}{'+' if t['partial'] else ''} of files owned by the robots' user in "
            f"{tmp_where(t)} (memory on this machine)"
            + (f": {names}" if names else "")
            + (f"; {rest} smaller {'entry' if rest == 1 else 'entries'}" if rest and names else ""))


def _sort_open(name: str) -> bool:
    try:
        pids = [p for p in os.listdir(PROC) if p.isdigit()]
    except OSError:
        return True
    if str(os.getpid()) not in pids:
        return True
    for pid in pids:
        try:
            if os.stat(f"{PROC}/{pid}").st_uid != os.getuid():
                continue
            state = (resources._text(f"{PROC}/{pid}/stat") or "").rpartition(")")[2].split()
            cmd = resources._text(f"{PROC}/{pid}/cmdline")
            if state[:1] in (["T"], ["t"]) and (not cmd or "python" in cmd):
                return True
            for fd in os.listdir(f"{PROC}/{pid}/fd"):
                try:
                    if f"/{name}/" in os.readlink(f"{PROC}/{pid}/fd/{fd}"):
                        return True
                except FileNotFoundError:
                    continue
        except (FileNotFoundError, ProcessLookupError):
            continue
        except OSError:
            if state[:1] == ["Z"]:
                continue
            if not cmd or "python" in cmd:
                return True
    return False


def _sort_run(d: int, f: str) -> bool:
    """Whether the file `f` of the open folder `d` starts as the grouping kit writes its runs (_write_run): empty, or a line's length (4 bytes, big-endian) and that line with its two separators."""
    with open(os.open(f, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=d), "rb") as src:
        head = src.read(4)
        n = int.from_bytes(head, "big")
        return not head or (n < MB and src.read(n).count(b"\x1f") >= 2)


def _clear_sorts_in(root: int, now: float) -> tuple[int, int]:
    """The dead sort folders right under the open folder `root` (clear_dead_sorts' rules): deleted file by file, each through its own folder's descriptor, never through a link."""
    n = size = 0
    for name in os.listdir(root):
        if not _SORT_NAME.fullmatch(name):
            continue
        d = -1
        try:
            d = os.open(name, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=root)
            st = os.fstat(d)
            if st.st_uid != os.getuid() or st.st_mode & 0o077:
                continue
            files = {f: os.stat(f, dir_fd=d, follow_symlinks=False) for f in os.listdir(d)}
            if not all(_SORT_FILE.fullmatch(f) and stat.S_ISREG(s.st_mode) and s.st_uid == st.st_uid
                       for f, s in files.items()):
                continue
            newest = max(changed_at(s) for s in (st, *files.values()))
            if newest >= STARTED_AT or now - newest < SORT_QUIET_S or not all(_sort_run(d, f) for f in files) \
                    or _sort_open(name):
                continue
            for f in files:
                os.unlink(f, dir_fd=d)
            os.rmdir(name, dir_fd=root)
            n += 1
            size += sum(getattr(s, "st_blocks", 0) * 512 for s in files.values())
        except OSError:
            continue
        finally:
            if d >= 0:
                os.close(d)
    return n, size


def clear_dead_sorts(now: float | None = None) -> list[dict]:
    """The app's own unfinished sorts, deleted: the one thing it deletes under /tmp."""
    out: list[dict] = []
    if not _sorts_lock.acquire(blocking=False):
        return out
    try:
        from . import config
        now = time.time() if now is None else now
        places: list[tuple] = []
        env = os.environ.get("HCB_TMPFS_ROOTS")
        if env != "":
            named = ["/tmp"] if env is None else [x.strip() for x in env.split(",") if x.strip()]
            places += [(None, t, t, 0) for t in dict.fromkeys([tempfile.gettempdir(), *named])]
        work = os.path.realpath(config.WORKDIR).rstrip("/") + "/"
        for b in db.q("SELECT id, folder FROM businesses"):
            f = b["folder"] or ""
            if f and not os.path.islink(f) and os.path.realpath(f).startswith(work):
                places.append((b["id"], "data/", os.path.join(f, "data"), os.O_NOFOLLOW))
        for bid, where, path, flags in places:
            try:
                root = os.open(path, os.O_RDONLY | os.O_DIRECTORY | flags)
            except OSError:
                continue
            try:
                n, size = _clear_sorts_in(root, now)
            except OSError:
                continue
            finally:
                os.close(root)
            if n:
                out.append({"business_id": bid, "where": where, "folders": n, "bytes": size})
                events.emit("system", f"removed {n} unfinished sort folder{'' if n == 1 else 's'} the app left in "
                                      f"{where} when it was stopped ({fmt(size)})", business_id=bid)
    except Exception:
        _log.warning("memory: clearing the app's unfinished sorts failed", exc_info=True)
    finally:
        _sorts_lock.release()
    return out



def collector_ended(b: dict, row: dict, end: dict) -> dict:
    """After a collector's run: the collectors fields to write."""
    fields: dict[str, Any] = {"mem_peak": None if end.get("peak_source") == "short" else end["peak"]}
    last2 = history(op_key(b["id"], "collector", row["name"]), 2)
    twice = len(last2) == 2 and all(r["outcome"] == "killed_pressure" for r in last2)
    if end["outcome"] == "killed_cap" or (end["outcome"] == "killed_pressure" and twice):
        now = time.time()
        fields.update(mem_held_at=now, next_at=now + HOLD_RETRY_S, failures=0)
        asked = request_repair(b, row, end)
        why = ("over its limit" if end["outcome"] == "killed_cap" else
               "and it was stopped twice in a row because the machine ran short of memory while it ran")
        used = (f"it needed more memory than its limit of {fmt(end['at_limit'])}" if end.get("at_limit") else
                f"it used {fmt(end['peak'])} of memory, {why}")
        fix = "makes it lighter or raises its limit" if end.get("own_cap") else "makes it lighter"
        db.notify(b["id"], "warn", f"“{b['name']}”: collector {clean(row['name'])} was stopped — {used}. "
                                   + (f"A robot {fix}; its data waits until then." if asked else
                                      "Its data waits until a robot makes it lighter (none can start now; the state "
                                      "review asks again) — or press Run now on the Data tab to try it as it is."))
    elif row.get("mem_held_at") and end["outcome"] in ("ok", "failed"):
        fields["mem_held_at"] = None
    return fields


def yielded_retry_at(now: float | None = None) -> float:
    """When a collector or monitor that gave its memory back to the shared host asks again: in a few seconds — the host's own backoff (its retry_after, when it refuses) decides from there."""
    return (now or time.time()) + random.uniform(*YIELD_RETRY)


def tell_gave_up(b: dict, kind: str, name: str, got: dict, next_at: float) -> bool:
    key = op_key(b["id"], kind, name)
    now = time.time()
    with _lock:
        if now - _host_told.get(key, 0.0) < HOST_TOLD_EVERY:
            return False
        _host_told[key] = now
    g = got.get("guarantee") or "its guaranteed memory"
    at, nxt = (time.strftime("%H:%M UTC", time.gmtime(t)) for t in (now, next_at))
    words = (f"“{b['name']}”: {KIND_WORDS.get(kind, kind).capitalize()} `{clean(name)}` did not run at {at}: this "
             f"shared machine had no memory to spare beyond your plan's {g} for the {_dur(got.get('waited_s'))} it "
             f"waited (other workspaces were using it). It runs again at {nxt}. To run it without waiting, make it "
             f"fit in {g} — or upgrade for a bigger guarantee.")
    try:
        db.notify(b["id"], "warn", words)
        events.emit("supervisor", f"memory: {words}", business_id=b["id"])
    except Exception:
        pass
    return True


_monitor_lock = threading.RLock()


def monitor_incident(row: dict) -> dict | None:
    old = db.jload(row.get("ram_repair"), {}) or {}
    if old and old.get("script") == row["script"]:
        return old
    if not row.get("script") or row.get("last_exit") not in (-9, 137):
        return None
    past = db.q("SELECT * FROM ram_ops WHERE key=? AND started_at>=? AND outcome!='unused' "
                "ORDER BY ended_at DESC LIMIT 2", (op_key(row["business_id"], "monitor", row["name"]),
                                                   row["created_at"]))
    if len(past) != 2 or not all(r["command"] == row["script"] and r["partial"] and killed_at_limit(r)
                                 and r["exit_code"] in (-9, 137) and
                                 r["reason"].startswith("the kernel stopped it at its memory limit") for r in past):
        return None
    return {"incident": past[0]["id"], "script": row["script"], "since": past[0]["ended_at"],
            "caps": [r["cap"] for r in past], "attempts": 0}


def monitor_ended(row: dict, fields: dict, end: dict, *, verification: str | None = None) -> None:
    """Apply with the rest of the scheduler's last-run update."""
    incident = monitor_incident({**row, **fields})
    if not incident:
        return
    if end.get("outcome") == "ok" and end.get("recorded") and end.get("peak", 0) > 0:
        if (verification != incident["incident"] and row["kind"] in ("data", "labels") and incident.get("run")
                and db.q1("SELECT 1 FROM runs WHERE id=? AND business_id=? AND role='data_monitor' "
                          "AND status IN ('queued','running')", (incident["run"], row["business_id"]))):
            fields["ram_repair"] = db.jdump(incident)
            return
        run = db.q1("SELECT * FROM ram_ops WHERE id=? AND key=?", (end["id"], op_key(
            row["business_id"], "monitor", row["name"])))
        if (run and measured(run) and run["outcome"] == "ok" and run["exit_code"] == 0
                and run["command"] == row["script"] and run["started_at"] >= incident["since"]
                and 0 < run["peak"] <= min(incident["caps"])):
            fields["ram_repair"] = None
            return
    fields["ram_repair"] = db.jdump(incident)


def queue_monitor_repair(b: dict, mid: int, now: float) -> str | None:
    """Serialize scheduler and reconciliation."""
    from . import flags, orchestrator, prompts, safety
    with _monitor_lock:
        row = db.q1("SELECT * FROM monitors WHERE id=? AND business_id=? AND status='active'", (mid, b["id"]))
        if not row or not row.get("script"):
            return None
        issue = monitor_incident(row)
        if not issue:
            return None
        if db.jload(row.get("ram_repair"), {}) != issue:
            db.update("monitors", "id", mid, {"ram_repair": db.jdump(issue)})
        if issue["attempts"] >= 2 or now - issue.get("asked_at", 0) < 3600:
            return None
        b = db.business(b["id"]) or b
        if not flags.run_on(b) or not safety.allow("run", b)[0]:
            return None
        if any(r["role"] == "data_monitor" for r in orchestrator.active_runs(b["id"], ("subtask",))):
            return None
        name = clean(row["name"])
        limit = min(issue["caps"])
        verify = (f"use `hcb monitor verify {name}` (at most {fmt(limit)})"
                  if row["kind"] in ("data", "labels") else "check the next scheduled run without forcing it")
        task = (f"Repair the memory use of the scheduled monitor `{name}` ({one_line(row['script'], 300)}). "
                f"Two partial grants ended in kernel OOM at {fmt(issue['caps'][1])} and {fmt(issue['caps'][0])}. "
                "These are lower bounds. Read skills/ram.md and check the active script and its dependencies, "
                "including the current full build if the monitor now only refreshes its results. Coordinate with "
                "the main run and avoid concurrent writers. Keep the business's data sources and all rows. "
                "Rewrite the expensive stage to bound memory all the way through grouping and verification. "
                "For grouped history use G.record_menus with complete menu pairs. Never edit the shared kit or "
                "manifest. Measure the full build with hcb ram run. Once safe to run the actual script, "
                f"{verify}, inspect the resulting tables and grouping, "
                "and record input sizes, peak and elapsed time in the status. A sample, an increased budget or "
                "a code change alone cannot close the repair. If you cannot safely verify, report the blocker. "
                "Do not place orders, send messages, spend money or launch a fit for this test.")
        rid = orchestrator.queue_subtask(b, "data_monitor", f"Repair monitor {name} memory use",
                                         prompts.action_prompt(task, None),
                                         meta={"ram_repair": {"monitor": mid, "incident": issue["incident"]}})
        if rid:
            issue.update(run=rid, asked_at=now, attempts=issue["attempts"] + 1)
            db.update("monitors", "id", mid, {"ram_repair": db.jdump(issue)})
        return rid


def repair_text(b: dict, row: dict, end: dict | None = None) -> str:
    m = machine()
    hist = history(op_key(b["id"], "collector", row["name"]), 5, trusted=True)
    runs = "\n".join(f"- {_summary(r, time.time())}" for r in hist) or "- (no run recorded)"
    how = ("twice in a row because the machine ran short of memory while it ran"
           if end and end["outcome"] == "killed_pressure" else "over its memory limit")
    own = bool(end and end.get("own_cap"))
    room = (f" How much more than its {fmt(end['at_limit'])} it needs is not known (it was stopped there): a higher "
            f"--mem — at most {fmt(m['op_max']) if m else '?'} here — lets `hcb collector run NAME` measure it."
            if own else "")
    return (f"Collector `{clean(row['name'])}` (`{one_line(row['command'], 300)}`) was stopped {how}: "
            f"{end['reason'] if end else 'it used more than its limit'}. Its data waits until it is lighter"
            + (" or has more room" if own else "") + f".{room}\n"
            f"This machine: {fmt(m['limit']) if m else '?'} for the whole app — every business, robot and browser — and "
            f"one operation may use at most {fmt(m['op_max']) if m else '?'}. Its last runs:\n{runs}\n"
            "Make it fit (skills/ram.md): read the input in chunks (pyarrow.parquet.ParquetFile.iter_batches, pandas "
            "read_csv chunksize), keep only the columns and rows you need, compact dtypes (float32, int32, category), "
            "write the output as you go (pyarrow.parquet.ParquetWriter), split one big job into steps or several "
            "collectors (a sample only for analysis — the P34 tables keep every deal) — and never build a whole cross "
            "product in memory. Measure it with "
            "`hcb collector run NAME` (it runs in turn, reports its memory peak, and a run that finishes ends the hold), "
            "then register it with room to spare: `hcb collector add --name … --cmd … --every … --mem SIZE`, SIZE its "
            "measured peak + 30% — never less than it used, or it is stopped again. Update the status when done.")


def request_repair(b: dict, row: dict, end: dict | None = None) -> str | None:
    """A data_monitor robot reworks a collector held over its memory limit (one at a time per business)."""
    from . import orchestrator, prompts, safety
    try:
        if not safety.allow("run", db.business(b["id"]) or b)[0]:
            return None
        return orchestrator.queue_subtask(b, "data_monitor", f"Make collector {clean(row['name'])} use less memory",
                                          prompts.action_prompt("refresh_status", None, repair_text(b, row, end)),
                                          meta={"ram_repair": True})
    except Exception as e:
        events.emit("error", f"memory: asking a robot to rework collector {row['name']} failed: {e}",
                    business_id=b["id"])
        return None
