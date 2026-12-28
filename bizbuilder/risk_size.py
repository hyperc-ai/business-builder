from __future__ import annotations

import math
import threading
import time
from typing import Any

from . import db

LAM_TTL_S = 60.0
_lam_cache: dict[str, tuple[float, float | None]] = {}
_lam_lock = threading.Lock()
LOTS_TTL_S = 120.0
LOTS_KEPT = 256
_lots_cache: dict[tuple, tuple[float, frozenset, dict]] = {}
UNREAD = {"unread": True}


def _number(v: Any) -> float | None:
    """A finite number, or text holding one (the lines are stored verbatim) — never a bool."""
    if isinstance(v, bool):
        return None
    if isinstance(v, str):
        try:
            v = float(v.strip())
        except ValueError:
            return None
    if not isinstance(v, (int, float)):
        return None
    f = float(v)
    return f if math.isfinite(f) else None


def _lines(t: dict) -> list[dict]:
    """The portfolio's keyed lines, the first of each key (the engine reads the first: sizing.prepare)."""
    raw = t.get("lines")
    if isinstance(raw, str):
        raw = db.jload(raw, []) or []
    out, seen = [], set()
    for ln in raw or []:
        if not isinstance(ln, dict) or ln.get("key") in (None, ""):
            continue
        k = str(ln["key"])
        if k not in seen:
            seen.add(k)
            out.append(ln)
    return out


def rule_of(b: dict) -> dict:
    from . import risk
    if "risk_brief" not in b and b.get("id"):
        b = db.business(b["id"]) or b
    if not risk.brief(b):
        return {"rule": "p34", "n": None, "one_lot": False, "stored": False}
    lv = risk.levers(b) or {}
    sz = lv.get("size") or {}
    e = (lv.get("set") or {}).get("size.rule") if isinstance(lv.get("set"), dict) else None
    stored = isinstance(e, dict) and e.get("by_kind") not in (None, "", "default")
    rule = sz.get("rule") if sz.get("rule") in risk.SIZE_RULES else "p34"
    n = _number(sz.get("n")) if rule == "times" else None
    if rule == "times" and (n is None or n <= 1):
        rule, n = "min_lot", None
    return {"rule": rule, "n": n, "one_lot": bool(sz.get("one_lot")), "stored": bool(stored)}


def line_lots(lines: list[dict]) -> dict[str, float]:
    """{key: the smallest orderable quantity the LINE states} — the smallest good number of its `qty_options` (above 0, at most its quantity), for the lines that state one."""
    out: dict[str, float] = {}
    for ln in lines:
        opts = ln.get("qty_options")
        q = _number(ln.get("qty"))
        if not isinstance(opts, list) or q is None or q <= 0:
            continue
        good = [f for f in (_number(o) for o in opts) if f is not None and 0 < f <= q + 1e-9]
        if good:
            out[str(ln["key"])] = min(good)
    return out


def menu_lots(b: dict, t: dict, keys: list[str], *, cold: bool = True) -> dict[str, float]:
    mid = t.get("menu_id")
    if not mid or not keys:
        return {}
    ck = (str(b.get("id") or ""), t.get("id"), mid)
    now = time.monotonic()
    with _lam_lock:
        hit = _lots_cache.get(ck)
    if hit is not None and set(keys) <= hit[1] and (not cold or now - hit[0] < LOTS_TTL_S):
        return {k: hit[2][k] for k in keys if k in hit[2]}
    if not cold:
        return {}
    out = _menu_lots(b, t, keys)
    if out is not None:
        with _lam_lock:
            if len(_lots_cache) >= LOTS_KEPT:
                _lots_cache.clear()
            _lots_cache[ck] = (now, frozenset(keys), out)
    return out or {}


def _menu_lots(b: dict, t: dict, keys: list[str]) -> dict[str, float] | None:
    """menu_lots' read — None when it failed (nothing is kept then)."""
    mid = t.get("menu_id")
    try:
        from . import menu_items, menus
        m = menus.get(mid)
        if not m or m.get("business_id") != b.get("id"):
            return {}
        table = (menu_items._source(b, m) or {}).get("table")
        frame = (table or {}).get("frame")
        if frame is None or not len(frame) or "qmin" not in frame.columns:
            return {}
        col = frame["qmin"].reindex(keys)
        out = {}
        for k, v in zip(keys, col.tolist()):
            f = _number(v)
            if f is not None and f > 0:
                out[k] = f
        return out
    except Exception:
        return None


def lam_median(bid: str) -> float | None:
    """The score table's history-wide median `lam` (data_profile.scores.lam_median) — None without one."""
    now = time.monotonic()
    with _lam_lock:
        hit = _lam_cache.get(bid)
        if hit is not None and now - hit[0] < LAM_TTL_S:
            return hit[1]
    v = None
    try:
        from . import profile
        g = profile.scores(bid) or {}
        v = _number(g.get("lam_median")) if isinstance(g, dict) and not g.get("error") else None
        if v is not None and v < 0:
            v = None
    except Exception:
        v = None
    with _lam_lock:
        if len(_lam_cache) > 512:
            _lam_cache.clear()
        _lam_cache[bid] = (now, v)
    return v


def forget(bid: str | None = None) -> None:
    """Drop the kept median and menu lots (of one business, or all) — after a profile pass in a test."""
    with _lam_lock:
        if bid is None:
            _lam_cache.clear()
            _lots_cache.clear()
        else:
            _lam_cache.pop(bid, None)
            for k in [k for k in _lots_cache if k[0] == bid]:
                _lots_cache.pop(k, None)


def depths(b: dict, lines: list[dict]) -> tuple[dict[str, float], str]:
    lam = lam_median(str(b.get("id") or "")) if lines else None
    out: dict[str, float] = {}
    hinted = 0
    for ln in lines:
        k = str(ln["key"])
        v = _number(ln.get("expected_units"))
        if v is not None and v >= 0 and (lam is None or v < lam):
            out[k] = v
            hinted += 1
        elif lam is not None:
            out[k] = lam
    src = ("both" if hinted and lam is not None and hinted < len(lines) else "lines" if hinted else
           "history" if lam is not None else "")
    return out, src


def scales() -> bool:
    try:
        from . import portfolio
        return bool(getattr(portfolio, "SCALED_PLACEMENTS", False))
    except Exception:
        return False


def size_inputs(b: dict, t: dict, *, menu: bool = True) -> dict | None:
    if not isinstance(b, dict) or not isinstance(t, dict):
        return None
    try:
        from . import risk
        r = rule_of(b)
        on = bool(risk.enabled())
        k = _number(risk.CALIBRATION.get("depth_k"))
    except Exception:
        return dict(UNREAD)
    manual = r["rule"] != "p34" or r["one_lot"]
    if not manual and not (on and r["stored"]):
        return None
    try:
        lines = _lines(t)
        try:
            depth, src = depths(b, lines) if k is not None and 0 < k <= 1 else ({}, "")
        except Exception:
            depth, src = {}, ""
        if not manual and not depth:
            return None
        lots = line_lots(lines)
        if menu:
            rest = [str(ln["key"]) for ln in lines if str(ln["key"]) not in lots]
            lots.update(menu_lots(b, t, rest))
        return {"rule": r["rule"], "n": r["n"], "one_lot": r["one_lot"], "lots": lots, "depth": depth,
                "depth_k": k if depth else None, "depth_from": src,
                **({"scale": True} if r["one_lot"] and scales() else {})}
    except Exception:
        return dict(UNREAD) if manual else None
