from __future__ import annotations

import json
import math
import pathlib
import threading
import time
from typing import Any

from . import db, events

HOST_DIR = pathlib.Path("/var/lib/p34-host")
MEMORY_JSON = HOST_DIR / "memory.json"
STORAGE_JSON = HOST_DIR / "storage.json"
READ_EVERY_S = 30.0
LIVE_EVERY_S = 2.0
GUARANTEE_KINDS = ("firm", "elastic")
DATA_STATES = ("enforced", "none", "absent", "not_a_directory", "wrong_project")
SIZED = "robots_plan_memory"

WORDS = {
    "resized": ("The workspace's plan memory changed ({old} → {new}): robots working at once follow it, {was} → "
                "{now} (Settings → Robots working at once)."),
    "resized_kept": ("The workspace's plan memory changed ({old} → {new}); robots working at once stay at your "
                     "{now} (Settings)."),
}

_lock = threading.Lock()
_cache: dict[str, tuple[float, Any]] = {}


def _num(v: Any) -> float | None:
    if isinstance(v, bool) or not isinstance(v, (int, float)):
        return None
    f = float(v)
    return f if math.isfinite(f) and f >= 0 else None


def _int(v: Any) -> int | None:
    f = _num(v)
    return int(f) if f is not None else None


def _read(path: pathlib.Path) -> dict | None:
    try:
        d = json.loads(path.read_text())
    except (OSError, ValueError, UnicodeDecodeError):
        return None
    return d if isinstance(d, dict) else None


def _cached(key: str, fn, force: bool = False, every: float | None = None) -> Any:
    now = time.monotonic()
    with _lock:
        hit = _cache.get(key)
        if hit and not force and now - hit[0] < (READ_EVERY_S if every is None else every):
            return hit[1]
    val = fn()
    with _lock:
        _cache[key] = (now, val)
    return val


def forget() -> None:
    """Read both files again at the next call (tests; a host that just rewrote them)."""
    with _lock:
        _cache.clear()


def memory(force: bool = False) -> dict | None:
    def read() -> dict | None:
        d = _read(MEMORY_JSON)
        base = _int((d or {}).get("baseline_mb"))
        if not d or not base:
            return None
        return {"baseline_mb": base, "burst_mb": _int(d.get("burst_mb")), "ceiling_mb": _int(d.get("ceiling_mb"))}
    return _cached("memory", read, force)


def _obj(v: Any) -> dict:
    return v if isinstance(v, dict) else {}


def live(force: bool = False) -> dict | None:
    def read() -> dict | None:
        d = _read(MEMORY_JSON)
        base = _int((d or {}).get("baseline_mb"))
        if not d or not base:
            return None
        g, o, p, a = _obj(d.get("guarantee")), _obj(d.get("oom")), _obj(d.get("pressure")), _obj(d.get("arbiter"))
        adj = [_int(o.get(k)) for k in ("baseline_adj", "burst_adj")]
        return {"baseline_mb": base, "burst_mb": _int(d.get("burst_mb")), "ceiling_mb": _int(d.get("ceiling_mb")),
                "effective_burst_mb": _int(d.get("effective_burst_mb")), "working_mb": _num(d.get("working_mb")),
                "pinned_mb": _num(d.get("pinned_mb")), "leased_mb": _num(d.get("leased_mb")),
                "mem_class": d.get("mem_class") if isinstance(d.get("mem_class"), str) else None,
                "guarantee": ({"kind": g["kind"], "protected_mb": _int(g.get("protected_mb"))}
                              if g.get("kind") in GUARANTEE_KINDS else None),
                "oom": ({"baseline_adj": adj[0], "burst_adj": adj[1]}
                        if adj[1] is not None and 0 <= adj[1] <= 1000 else None),
                "pressure": ({"host": p.get("host") if isinstance(p.get("host"), (str, bool)) else None,
                              "collision": p["collision"], "since": _num(p.get("since")),
                              "enforced": p.get("enforced") if isinstance(p.get("enforced"), bool) else None}
                             if isinstance(p.get("collision"), bool) else None),
                "arbiter": ({"mode": a["mode"], "fresh": a.get("fresh") if isinstance(a.get("fresh"), bool) else None,
                             "enforced": a.get("enforced") if isinstance(a.get("enforced"), bool) else None}
                            if a.get("mode") in ("off", "report", "enforce") else None),
                "state": d.get("state") if isinstance(d.get("state"), str) else None}
    return _cached("live", read, force, every=LIVE_EVERY_S)


def storage(force: bool = False) -> dict | None:
    def read() -> dict | None:
        d = _read(STORAGE_JSON)
        if not d or d.get("version") != 1:
            return None
        disk = d.get("disk") if isinstance(d.get("disk"), dict) else {}
        data = d.get("data") if isinstance(d.get("data"), dict) else None
        out_data = None
        if data is not None and data.get("state") in DATA_STATES:
            out_data = {"path": data.get("path") if isinstance(data.get("path"), str) else None,
                        "limit_mb": _int(data.get("limit_mb")) or None, "hard_mb": _int(data.get("hard_mb")) or None,
                        "used_mb": _num(data.get("used_mb")), "inodes": _int(data.get("inodes")),
                        "inodes_limit": _int(data.get("inodes_limit")), "state": data["state"]}
        return {"updated_at": d.get("updated_at") if isinstance(d.get("updated_at"), str) else None,
                "plan": d.get("plan") if isinstance(d.get("plan"), str) else None,
                "disk": {"limit_mb": _int(disk.get("limit_mb")), "plan_mb": _int(disk.get("plan_mb")),
                         "used_mb": _num(disk.get("used_mb"))},
                "data": out_data,
                "datagw": d.get("datagw") if isinstance(d.get("datagw"), bool) else None}
    return _cached("storage", read, force)



def runs_for_mb(mb: int) -> int:
    kb = int(mb) * 1024
    return 1 if kb < 3_000_000 else 2 if kb < 6_000_000 else 3


def _size(mb: int) -> str:
    return f"{mb / 1024:.1f}".rstrip("0").rstrip(".") + " GB" if mb >= 1024 else f"{mb} MB"


def follow_resize(now: float | None = None) -> dict | None:
    try:
        m = memory()
        if not m:
            return None
        base, now = int(m["baseline_mb"]), now or time.time()
        want = runs_for_mb(base)
        rec = db.get_setting(SIZED, None)
        if not isinstance(rec, dict) or not isinstance(rec.get("mb"), int):
            db.set_setting(SIZED, {"mb": base, "runs": want, "at": now})
            return None
        if rec["mb"] == base:
            return None
        from . import orchestrator
        cur = int(orchestrator.robot_slots() or 1)
        sized = int(rec.get("runs") or runs_for_mb(rec["mb"]))
        new = want if cur == sized or (base < rec["mb"] and cur > want) else cur
        db.set_setting(SIZED, {"mb": base, "runs": want, "at": now})
        words = (WORDS["resized"] if new != cur else WORDS["resized_kept"]).format(
            old=_size(rec["mb"]), new=_size(base), was=cur, now=new)
        if new != cur:
            db.set_setting("max_concurrent_runs", new)
            db.notify(None, "info", words)
        events.emit("system", words)
        return {"from_mb": rec["mb"], "to_mb": base, "was": cur, "now": new}
    except Exception:
        return None


_tick: dict[str, float] = {"last": 0.0}


def tick() -> None:
    """ops.tick: follow a resize at most every READ_EVERY_S (one small file read)."""
    now = time.time()
    if now - _tick["last"] < READ_EVERY_S:
        return
    _tick["last"] = now
    follow_resize(now)
