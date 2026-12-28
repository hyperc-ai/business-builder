from __future__ import annotations

import statistics
import time
from typing import Any

from . import db, events, p34
from . import unsettled as _us

DAY = 86400.0
SWEEP_KEEP_S = 14 * DAY
GROWTH_DAYS = 14
GROWTH_MIN_SPAN_S = 3 * DAY
GROWTH_DROP = 0.10
GROWTH_JUMP = 3.0
MATURITY_MENUS = 2000
SCHEDULE_FRESH_S = 2 * DAY
CADENCE_DAYS = 14
GAP_MIN_MENUS = 5
GAP_SHARE = 0.10
GROWTH_IDLE_DAYS = 3
DELAYS = (3, 7, 14, 30)
FLOOR_MENUS, FLOOR_MENUS_GOOD = 10, 50
FLOOR_PER_MENU = 20
WORDS = {
    "sweep_lower": ("P34's confidence sweep: {n0} picks at the applied selectivity {a}, {n} pick{s} (predicted profit "
                    "{p}) at {c}"),
    "sweep_none": "P34's confidence sweep: no picks at any selectivity from {lo} to {hi}",
    "sweep_applied": "P34's confidence sweep: {n} pick{s} at the applied selectivity {a}",
    "thin": ("P34's deeper analysis ({model}) did not look at this menu: {how} — no verdict that nothing pays"),
    "thin_how": {"refused": "it found too little history to learn from",
                 "unavailable": "its kept context had found too little history to learn from",
                 "held": "it is held after finding too little history to learn from"},
    "thin_scored": "; {scored} scored it and selected nothing",
}


def _sel(v: Any) -> str:
    try:
        x = float(v)
    except (TypeError, ValueError):
        return "P34's default"
    return "0" if abs(x) < 1e-9 else f"{x:+g}".replace("-", "−")


def _num(v: Any) -> float | None:
    try:
        return float(v) if v is not None and not isinstance(v, bool) else None
    except (TypeError, ValueError):
        return None



def sweep(fit: dict | None) -> list[dict] | None:
    """The fit's confidence sweep as [{correction, n, profit, applied}] by rising correction — None when its result carries none (most do not: only a step that honours the selectivity writes it)."""
    try:
        if not fit:
            return None
        raw = cc = None
        if fit.get("id"):
            r = db.q1("SELECT CASE WHEN json_valid(result) THEN json_extract(result, '$.confidence_sweep') END s, "
                      "CASE WHEN json_valid(result) THEN json_extract(result, '$.confidence_correction') END c "
                      "FROM fits WHERE id=?", (fit["id"],))
            if r:
                raw, cc = r["s"], r["c"]
        if raw is None:
            res = db.jload(fit.get("result"), {}) if isinstance(fit.get("result"), str) else (fit.get("result") or {})
            if isinstance(res, dict):
                raw, cc = res.get("confidence_sweep"), res.get("confidence_correction")
        xs = db.jload(raw, None) if isinstance(raw, str) else raw
        if not isinstance(xs, list):
            return None
        out = []
        for x in xs:
            c = _num(x.get("correction")) if isinstance(x, dict) else None
            if c is None:
                continue
            n = _num(x.get("n_selected"))
            if n is None:
                n = _num(x.get("n_keys_positive"))
            if n is None:
                n = 1.0 if (_num(x.get("total_predicted_profit")) or 0) > 0 else 0.0
            out.append({"correction": c, "n": int(n), "profit": _num(x.get("total_predicted_profit")) or 0.0,
                        "applied": bool(x.get("applied"))})
        if not out:
            return None
        out.sort(key=lambda p: p["correction"])
        if not any(p["applied"] for p in out):
            want = _num(cc) or 0.0
            best = min(out, key=lambda p: abs(p["correction"] - want))
            best["applied"] = True
        return out
    except Exception:
        return None


def sweep_lower(points: list[dict] | None) -> dict | None:
    """The applied selectivity selected nothing and a lower one would have: the nearest such point — {correction, n, profit, applied} — else None."""
    if not points:
        return None
    at = next((p for p in points if p["applied"]), None)
    if not at or at["n"] > 0:
        return None
    lower = [p for p in points if p["correction"] < at["correction"] - 1e-9 and p["n"] > 0]
    if not lower:
        return None
    best = max(lower, key=lambda p: p["correction"])
    return {"correction": best["correction"], "n": best["n"], "profit": best["profit"], "applied": at["correction"]}


def sweep_words(fit: dict | None, points: list[dict] | None = None) -> str:
    pts = points if points is not None else sweep(fit)
    if not pts:
        return ""
    at = next((p for p in pts if p["applied"]), pts[0])
    low = sweep_lower(pts)
    if low:
        return WORDS["sweep_lower"].format(n0=at["n"], a=_sel(at["correction"]), n=low["n"],
                                           s="" if low["n"] == 1 else "s", p=f"{low['profit']:,.2f}",
                                           c=_sel(low["correction"]))
    if not any(p["n"] > 0 for p in pts):
        return WORDS["sweep_none"].format(lo=_sel(pts[0]["correction"]), hi=_sel(pts[-1]["correction"]))
    return WORDS["sweep_applied"].format(n=at["n"], s="" if at["n"] == 1 else "s", a=_sel(at["correction"]))


def note_sweep(b: dict, f: dict) -> dict | None:
    try:
        if f.get("engine") != "p34" or f.get("status") != "done":
            return None
        pts = sweep(f)
        if not pts:
            return None
        at = next((p for p in pts if p["applied"]), pts[0])
        doc = {"fit": f.get("id"), "menu": f.get("menu_id"), "at": float(f.get("submitted_at") or time.time()),
               "applied": at["correction"], "points": [[p["correction"], p["n"], round(p["profit"], 2)] for p in pts],
               "lower": sweep_lower(pts)}
        db.merge_meta(b["id"], sweep_last=doc)
        return doc
    except Exception as e:
        events.emit("error", f"keeping the confidence sweep of fit {f.get('id')} failed: {type(e).__name__}: {e}",
                    business_id=b.get("id"))
        return None


def _sweep_of_record(b: dict) -> dict | None:
    try:
        cur = db.business(b["id"]) or {}
        if "sweep_last" in (cur.get("meta") or {}):
            return cur["meta"]["sweep_last"]
        f = db.q1("SELECT id, business_id, engine, status, menu_id, submitted_at FROM fits WHERE business_id=? AND "
                  "engine='p34' AND status='done' AND submitted_at>? AND json_valid(result) AND "
                  "json_type(result, '$.confidence_sweep')='array' ORDER BY submitted_at DESC LIMIT 1",
                  (b["id"], time.time() - SWEEP_KEEP_S))
        doc = note_sweep({"id": b["id"]}, f) if f else None
        if not doc:
            db.merge_meta(b["id"], sweep_last={"fit": None, "at": time.time(), "points": [], "lower": None})
        return doc
    except Exception as e:
        events.emit("error", f"looking up the last confidence sweep failed: {type(e).__name__}: {e}",
                    business_id=(b or {}).get("id"))
        return None


def last_sweep(b: dict | None) -> dict | None:
    meta = (b or {}).get("meta") if isinstance((b or {}).get("meta"), dict) else {}
    d = meta.get("sweep_last")
    if d is None and (b or {}).get("id") and "sweep_last" not in meta:
        d = _sweep_of_record(b)
    if not isinstance(d, dict) or not isinstance(d.get("points"), list) or not d["points"]:
        return None
    try:
        if time.time() - float(d.get("at") or 0) > SWEEP_KEEP_S:
            return None
        pts = [{"correction": float(c), "n": int(n), "profit": float(p),
                "applied": abs(float(c) - float(d.get("applied") or 0.0)) < 1e-9} for c, n, p in d["points"]]
    except (TypeError, ValueError):
        return None
    return {**d, "points": pts}


def standing_lower(b: dict | None) -> dict | None:
    try:
        d = last_sweep(b)
        low = (d or {}).get("lower")
        if not d or not isinstance(low, dict):
            return None
        tried = db.q1("SELECT 1 FROM fits WHERE business_id=? AND engine='p34' AND submitted_at>? AND "
                      "json_valid(request) AND json_extract(request, '$.confidence_correction') IS NOT NULL AND "
                      "CAST(json_extract(request, '$.confidence_correction') AS REAL) <= ? LIMIT 1",
                      (b["id"], float(d["at"]), float(low["correction"]) + 1e-9))
        if tried:
            return None
        return {**low, "fit": d.get("fit"), "at": d.get("at")}
    except Exception:
        return None


def standing_words(low: dict) -> str:
    """standing_lower in the member's and the robots' words."""
    return (f"P34's confidence sweep on fit {str(low.get('fit') or '?')[:8]} showed {int(low['n'])} "
            f"pick{'' if int(low['n']) == 1 else 's'} (predicted profit {float(low['profit']):,.2f}) at selectivity "
            f"{_sel(low['correction'])}, none at the applied {_sel(low.get('applied'))}, and no fit has tried "
            f"{_sel(low['correction'])} since")



def thin(fit: dict | None) -> dict | None:
    try:
        if not fit or fit.get("engine") not in (None, "p34"):
            return None
        e = p34._end(fit)
        steps = e.get("steps") or []
        if not steps:
            return None
        last = steps[-1]
        end = p34.step_end(last, e.get("hold_cap"))
        code = str(last.get("error_code") or "")
        models = p34._models(e.get("models"))
        how = None
        if end == "refused" and code == p34.TOO_SMALL:
            how = "refused"
        elif end == "unavailable":
            m = models.get(str(last.get("model") or "")) or {}
            if str(m.get("state") or "") == "failed" and m.get("failure") == p34.TOO_SMALL:
                how = "unavailable"
        elif end == "held" and e.get("hold_code") == p34.TOO_SMALL:
            how = "held"
        if not how:
            return None
        instant = {name for name, m in models.items() if m.get("instant")}
        scored = [x for x in p34.answered_steps(steps) if x not in instant]
        return {"model": p34._step_name(last), "how": how, "scored": scored}
    except Exception:
        return None


def thin_hold(dec: dict | None) -> dict | None:
    try:
        if not dec or dec.get("code") != "data_refused" or not dec.get("context_id"):
            return None
        r = db.q1("SELECT CASE WHEN json_valid(p34) THEN json_extract(p34, '$.failures') END f FROM p34_contexts "
                  "WHERE id=?", (dec["context_id"],))
        fails = db.jload(r["f"], {}) if r and isinstance(r["f"], str) else {}
        if not isinstance(fails, dict):
            return None
        small = sorted(str(k) for k, c in fails.items() if str(c) == p34.TOO_SMALL)
        if not small or any(str(c) == "model_orders_nothing" for c in fails.values()):
            return None
        return {"model": ", ".join(small), "how": "unavailable", "scored": []}
    except Exception:
        return None


def thin_words(t: dict) -> str:
    return (WORDS["thin"].format(model=t.get("model") or "its last step", how=WORDS["thin_how"][t["how"]])
            + (WORDS["thin_scored"].format(scored=", ".join(t["scored"])) if t.get("scored") else ""))



def growth(samples: list[tuple[float, float]], now: float, cap: float | None = None) -> dict:
    """How fast one count of the history grows, from its samples [(ts, value)] of the last GROWTH_DAYS days: {per_day, span_days, idle_days, stopped, was, reset}."""
    out: dict[str, Any] = {"per_day": None, "span_days": None, "idle_days": 0, "stopped": False, "was": None,
                           "reset": False}
    by_day: dict[int, list[float]] = {}
    for ts, v in samples:
        k = int((now - ts) // DAY)
        if 0 <= k < GROWTH_DAYS:
            by_day.setdefault(k, []).append(float(v))
    pts = [(k, statistics.median(by_day[k])) for k in sorted(by_day, reverse=True)]
    start = 0
    for i in range(1, len(pts)):
        if pts[i][1] < pts[i - 1][1] * (1 - GROWTH_DROP) and pts[i - 1][1] - pts[i][1] >= 1:
            start = i
    out["reset"] = start > 0
    pts = pts[start:]
    if len(pts) < 2 or (pts[0][0] - pts[-1][0]) * DAY < GROWTH_MIN_SPAN_S:
        return out
    steps = [(pts[i - 1][0] - pts[i][0], pts[i][1] - pts[i - 1][1]) for i in range(1, len(pts))]
    rises = [inc / gap for gap, inc in steps if inc > 0]
    caps = [GROWTH_JUMP * statistics.median(rises)] if len(rises) >= 3 else []
    if cap is not None and cap > 0:
        caps.append(GROWTH_JUMP * float(cap))
    lim = min(caps) if caps else None
    span = sum(gap for gap, _ in steps)
    rate = max(0.0, sum(inc if lim is None else min(inc, lim * gap) for gap, inc in steps) / span)
    idle = pause = longest = 0
    seen = False
    for gap, inc in steps:
        if inc > 0:
            longest, pause, seen = max(longest, pause if seen else 0), 0, True
        else:
            pause += gap
    idle = pause if seen else span
    out.update(per_day=rate, span_days=float(span), idle_days=int(idle))
    if rate > 0 and idle >= max(GROWTH_IDLE_DAYS, 2 * longest + 1):
        out.update(stopped=True, was=rate, per_day=0.0)
    return out


def _amount(b: dict, history_rows: Any) -> dict:
    out: dict[str, Any] = {"scale": 1.0, "menus": None, "fixed": False, "words": ""}
    try:
        w = p34.window_of(b)
        if not w or "from" in w:
            return out
        if "share" in w and "rows" not in w:
            out["scale"] = max(0.0, min(1.0, float(w["share"]) / 100.0))
            out["words"] = (f"the fit data amount is {float(w['share']):g}% of the history: that share of its growth "
                            "is sent")
        elif "menus" in w:
            out["menus"] = int(w["menus"])
            out["words"] = (f"the fit data amount is the newest {int(w['menus']):,} menus: what P34 is sent stops "
                            "growing there — a delay adds history only up to it (the member can raise it on the Data "
                            "tab)")
        elif "rows" in w and (history_rows is None or float(history_rows) >= float(w["rows"])):
            out["fixed"] = True
            out["words"] = (f"the fit data amount is {int(w['rows']):,} rows, which the history already fills: what "
                            "P34 is sent does not grow with a delay (the member can raise it on the Data tab)")
    except Exception:
        pass
    return out


def _t_hours(b: dict, ref: dict | None) -> float | None:
    h = _num((ref or {}).get("t_unit_hours"))
    if h is not None and h > 0:
        return h
    try:
        from . import applicability
        u = applicability._unit_hours(b)
    except Exception:
        u = None
    return (float(u[0]) + float(u[1])) / 2 if u else None


def maturity(b: dict) -> dict | None:
    """The history's menus against the horizon their outcomes wait for."""
    try:
        from . import applicability, profile
        ms: list[tuple[float, int, int]] = []
        first_menu: tuple[float, Any] | None = None
        for m in profile.menus(b["id"], MATURITY_MENUS):
            t = _num(m.get("T"))
            if t is None:
                continue
            rows = int(m.get("rows") or 0)
            ms.append((t, rows, max(0, rows - int(m.get("none") or 0))))
            if ms[-1][2] > 0 and (first_menu is None or t < first_menu[0]):
                first_menu = (t, m.get("menu"))
        if not ms:
            return None
        ref = applicability.timing_ref(b)
        hours = _t_hours(b, ref)
        lab = [x for x in ms if x[2] > 0]
        horizon, by = _num((ref or {}).get("latest_exit_T")), "timing"
        if horizon is None or horizon < 0:
            horizon, by = (max(0.0, -max(x[0] for x in lab)), "labels") if lab else (None, None)
        per_t = rows_mean = None
        if hours:
            newest, oldest = max(x[0] for x in ms), min(x[0] for x in ms)
            span = min(CADENCE_DAYS * 24.0 / hours, newest - oldest)
            if span > 0:
                recent = [x for x in ms if x[0] > newest - span]
                per_t = len(recent) / span
                rows_mean = sum(x[1] for x in recent) / len(recent) if recent else None
        rows_lab, labelled = sum(x[1] for x in lab), sum(x[2] for x in lab)
        last = max(x[0] for x in lab) if lab else None
        timed = last is not None and horizon is not None and by == "timing"
        out = {"menus": ms, "horizon": horizon, "horizon_by": by, "t_hours": hours, "labelled_menus": len(lab),
               "labelled_rows": labelled, "share": labelled / rows_lab if rows_lab else None,
               "first": min(x[0] for x in lab) if lab else None, "last": last,
               "first_menu": first_menu[1] if first_menu else None,
               "per_t": per_t, "rows_mean": rows_mean, "h": p34.horizon_of(b) if by == "timing" else None}
        mat = matured(out)
        out["early"] = bool(timed and not matured(out, [last - 1.0])[0] and last - 1.0 != 0)
        out["stalled"] = sum(1 for x, ok in zip(ms, mat) if ok and x[2] == 0 and last < x[0]) if timed else 0
        return out
    except Exception as e:
        events.emit("error", f"reading when the history's outcomes arrive failed: {type(e).__name__}: {e}",
                    business_id=b.get("id"))
        return None


def _h(m: dict) -> int | None:
    if m.get("h"):
        return int(m["h"])
    if m.get("horizon_by") != "timing" or m.get("horizon") is None:
        return None
    try:
        import math
        v = float(m["horizon"])
        return int(math.floor(v)) + 1 if math.isfinite(v) and v >= 0 else None
    except (TypeError, ValueError):
        return None


def matured(m: dict | None, ts: Any = None) -> list[bool]:
    if not m:
        return []
    t = [x[0] for x in m.get("menus") or []] if ts is None else [float(v) for v in ts]
    h = _h(m)
    if h:
        late = p34.unsettled(t, h)
        return [bool(v != 0 and not u) for v, u in zip(t, late)]
    if m.get("horizon") is None:
        return [False] * len(t)
    horizon = float(m["horizon"])
    return [v <= -horizon for v in t]


def per_day(m: dict | None) -> float | None:
    """The menus a day the history adds by its menus' own dates (maturity's cadence) — None when not known."""
    if not m or not m.get("per_t") or not m.get("t_hours"):
        return None
    return float(m["per_t"]) * 24.0 / float(m["t_hours"])


def matured_by(m: dict | None, days: float) -> dict | None:
    if not m or m.get("horizon") is None or not m.get("t_hours") or m.get("share") is None:
        return None
    horizon, span = float(m["horizon"]), float(days) * 24.0 / float(m["t_hours"])
    now_ok = matured(m)
    then_ok = matured(m, [x[0] - span for x in m["menus"]])
    reach = [x for x, a, z in zip(m["menus"], now_ok, then_ok) if not a and z]
    crossing = [x for x in reach if x[2] == 0]
    settling = [x for x in reach if x[2] > 0]
    per_t = float(m.get("per_t") or 0.0)
    wait = float(_h(m) or horizon)
    fresh = per_t * max(0.0, span - wait)
    rows = sum(x[1] for x in crossing) + fresh * float(m.get("rows_mean") or 0.0)
    return {"menus": len(crossing) + fresh, "rows": rows * float(m["share"]), "new": per_t * span,
            "settling": {"menus": len(settling), "rows": sum(x[2] for x in settling)},
            "matured": len(reach) + fresh}


def coverage_gap(b: dict, m: dict | None = None) -> dict | None:
    try:
        m = m if m is not None else maturity(b)
        if not m or not m.get("labelled_menus") or m.get("horizon") is None:
            return None
        if not m.get("h") and m.get("horizon_by") == "timing":
            m = {**m, "h": p34.horizon_of(b)}
        horizon = float(m["horizon"])
        blank = [x for x, ok in zip(m["menus"], matured(m)) if ok and x[2] == 0 and x[0] < m["first"]]
        n, total = len(blank), len(m["menus"])
        if n < GAP_MIN_MENUS or n < GAP_SHARE * total:
            return None
        return {"menus": n, "older": n,
                "oldest": min(x[0] for x in blank), "newest": max(x[0] for x in blank), "first": m["first"],
                "last": m["last"], "edge": m.get("first_menu"), "labelled_menus": m["labelled_menus"],
                "history_menus": total, "horizon": horizon, "horizon_by": m["horizon_by"], "h": _h(m)}
    except Exception:
        return None


def outcome_span(b: dict, m: dict | None = None) -> dict | None:
    try:
        m = m if m is not None else maturity(b)
        if not m or not m.get("labelled_menus") or m.get("horizon_by") != "timing" or m.get("horizon") is None \
                or m.get("first") is None or m.get("last") is None:
            return None
        span, horizon = float(m["last"]) - float(m["first"]), float(m["horizon"])
        return {"span": span, "horizon": horizon, "short": span < horizon, "t_hours": m.get("t_hours"),
                "labelled_menus": m["labelled_menus"]}
    except Exception:
        return None


def span_words(t: Any, t_hours: Any = None) -> str:
    try:
        v = float(t)
        if t_hours:
            d = v * float(t_hours) / 24.0
            return f"{d:,.0f} days" if d >= 2 else f"{d * 24:,.0f} hours"
        return f"{_t(v)} T"
    except (TypeError, ValueError):
        return ""


def _t(v: Any) -> str:
    f = float(v)
    return f"{f:,.0f}" if float(f).is_integer() else f"{f:,.1f}"


def gap_words(g: dict) -> str:
    return GAP_WORDS["line"].format(n=f"{g['menus']:,}", total=f"{g['history_menus']:,}", oldest=_t(g["oldest"]),
                                    newest=_t(g["newest"]), k=f"{g['labelled_menus']:,}", first=_t(g["first"]),
                                    last=_t(g["last"]), horizon=_t(g["horizon"]),
                                    by=GAP_WORDS["by"][g.get("horizon_by") or "timing"])


GAP_WORDS = {
    "line": ("{n} of the history's {total} menus are past the horizon ({horizon} T{by}) and older than any menu with "
             "an outcome, but have none (T {oldest} to {newest}), while {k} have one (T {first} to {last}): no delay "
             "gives them outcomes — their evidence was never collected, or its sources have none"),
    "by": {"timing": ", the declared latest exit", "labels": ", as old as the newest menu with an outcome"},
    "ask": ("before proposing a delay, ask each source of the outcome evidence for its EARLIEST data — its start "
            "parameter at or before the history's first menu, paged by its per-call cap, never its default window — "
            "and either collect it (direction `backfill`) or show in the report's `sources_checked` that a source "
            "has nothing older (the request and the earliest date it returned)"),
}


LEARN_KEYS = ("menus", "labeled", "labeled_menus")


def _learns(cur: dict) -> tuple[dict, dict | None]:
    keys = {"menus": "menus_unsettled", "labeled": "labeled_unsettled", "labeled_menus": "labeled_menus_unsettled"}
    tot = {k: cur.get(k) for k in LEARN_KEYS}
    if cur.get("learned") or all(cur.get(v) is None for v in keys.values()):
        return tot, None
    part = {k: (int(cur[v]) if cur.get(v) is not None else None) for k, v in keys.items()}
    out = {k: (max(0, int(tot[k]) - part[k]) if tot[k] is not None and part[k] is not None else None)
           for k in LEARN_KEYS}
    return out, part


def _pending(b: dict, cur: dict) -> bool:
    try:
        if cur.get("learned"):
            return False
        if cur.get("split_pending"):
            return True
        keys = ("menus_unsettled", "labeled_unsettled", "labeled_menus_unsettled")
        return all(cur.get(k) is None for k in keys) and bool(p34.horizon_of(b))
    except Exception:
        return False


def projection(b: dict, days: Any = DELAYS, now: float | None = None) -> dict:
    now = now or time.time()
    out: dict[str, Any] = {"now": {"menus": None, "labeled": None, "labeled_menus": None},
                           "learns": {"menus": None, "labeled": None, "labeled_menus": None, "unsettled": None},
                           "per_day": {"menus": None, "labeled": None}, "span_days": None, "growth": {},
                           "amount": {"scale": 1.0, "menus": None, "fixed": False, "words": ""}, "arriving": None,
                           "basis": "line", "schedule": None, "gap": None, "at": {}}
    try:
        from . import p34_context
        out["now"] = dict(p34_context._measured(b))
        lrn, part = _learns(out["now"])
        pending = _pending(b, out["now"])
        if pending:
            lrn, part = {k: None for k in LEARN_KEYS}, None
        out["learns"] = {**lrn, "unsettled": part, **({"split_pending": True} if pending else {})}
        rows = db.q("SELECT ts, menus, labeled_rows, history_rows FROM data_samples WHERE business_id=? AND ts>? "
                    "ORDER BY ts", (b["id"], now - GROWTH_DAYS * DAY))
        amount = out["amount"] = _amount(b, rows[-1]["history_rows"] if rows else None)
        m = maturity(b)
        out["gap"] = coverage_gap(b, m)
        day_menus = per_day(m)
        caps = {"menus": day_menus,
                "labeled": day_menus * float(m["rows_mean"] or 0.0) * float(m["share"])
                if day_menus and m and m.get("share") is not None else None}
        for key, col in (("menus", "menus"), ("labeled", "labeled_rows")):
            g = out["growth"][key] = growth([(float(r["ts"]), float(r[col])) for r in rows if r[col] is not None], now,
                                            caps[key])
            if g["per_day"] is not None:
                out["per_day"][key] = 0.0 if amount["fixed"] else g["per_day"] * amount["scale"]
                out["span_days"] = max(out["span_days"] or 0.0, g["span_days"])
        pm, pl = out["per_day"]["menus"], out["per_day"]["labeled"]
        out["arriving"] = None if pl is None else pl > 0
        cur = out["now"]
        whole = amount["scale"] == 1.0 and amount["menus"] is None and not amount["fixed"]
        lag_max = max(GAP_MIN_MENUS, (day_menus or 0.0) * GROWTH_IDLE_DAYS)
        fresh = bool(rows) and now - float(rows[-1]["ts"]) <= SCHEDULE_FRESH_S
        timed = fresh and bool(m) and out["arriving"] is not False and not m.get("early") \
            and m.get("stalled", 0) < lag_max
        if whole and timed and matured_by(m, 1) is not None:
            out["basis"] = "schedule"
            out["schedule"] = {"horizon": m["horizon"], "horizon_by": m["horizon_by"], "t_hours": m["t_hours"],
                               "per_day": day_menus,
                               "waiting": sum(1 for x, ok in zip(m["menus"], matured(m)) if x[2] == 0 and not ok)}
        for d in days or ():
            try:
                d = int(d)
            except (TypeError, ValueError):
                continue
            if d <= 0:
                continue
            if out["basis"] == "schedule":
                add = matured_by(m, d) or {"menus": 0.0, "rows": 0.0, "new": 0.0}
                base = {"menus": cur["menus"] if cur["menus"] is not None else len(m["menus"]),
                        "labeled": cur["labeled"] if cur["labeled"] is not None else m["labelled_rows"],
                        "labeled_menus": cur["labeled_menus"] if cur["labeled_menus"] is not None
                        else m["labelled_menus"]}
                at = {"menus": int(round(base["menus"] + add["new"])),
                      "labeled": int(round(base["labeled"] + add["rows"])),
                      "labeled_menus": int(round(base["labeled_menus"] + add["menus"]))}
                if part is not None:
                    at = _schedule_learns(at, lrn, m, add)
                    base = at.pop("_base")
                at["flat"] = at["labeled_menus"] <= base["labeled_menus"] and at["labeled"] <= base["labeled"]
                if pending:
                    at["pending"] = True
                out["at"][d] = at
                continue
            eff = float(d)
            if amount["menus"] is not None and cur["menus"] is not None and pm:
                eff = max(0.0, min(eff, (amount["menus"] - cur["menus"]) / pm))
            src = lrn if part is not None else cur
            at = {"menus": None if src["menus"] is None or pm is None else int(round(src["menus"] + pm * eff)),
                  "labeled": None if src["labeled"] is None or pl is None else int(round(src["labeled"] + pl * eff)),
                  "labeled_menus": None}
            if src.get("labeled_menus") is not None and pm is not None and pl is not None:
                n = int(round(src["labeled_menus"] + (pm * eff if pl > 0 else 0)))
                at["labeled_menus"] = n if at["menus"] is None else min(n, max(at["menus"], src["labeled_menus"]))
            shown = [k for k in ("labeled_menus" if at["labeled_menus"] is not None else "menus", "labeled")
                     if at[k] is not None]
            at["flat"] = bool(shown) and all(at[k] <= src[k] for k in shown)
            if part is not None:
                at["unsettled"] = dict(part)
            elif pending:
                at["pending"] = True
            out["at"][d] = at
    except Exception as e:
        events.emit("error", f"projecting the history's growth failed: {type(e).__name__}: {e}",
                    business_id=b.get("id"))
    return out


def _schedule_learns(at: dict, lrn: dict, m: dict, add: dict) -> dict:
    ts = [x[0] for x in m["menus"]]
    late = p34.unsettled(ts, _h(m)) if _h(m) else [False] * len(ts)
    kept = [x for x, u in zip(m["menus"], late) if not u]
    base = {"menus": lrn["menus"] if lrn.get("menus") is not None else len(kept),
            "labeled": lrn["labeled"] if lrn.get("labeled") is not None else sum(x[2] for x in kept),
            "labeled_menus": lrn["labeled_menus"] if lrn.get("labeled_menus") is not None
            else sum(1 for x in kept if x[2] > 0)}
    st = add.get("settling") or {"menus": 0, "rows": 0}
    out = {"menus": int(round(base["menus"] + float(add.get("matured") or 0.0))),
           "labeled": int(round(base["labeled"] + add["rows"] + float(st["rows"]))),
           "labeled_menus": int(round(base["labeled_menus"] + add["menus"] + float(st["menus"])))}
    out["unsettled"] = {k: max(0, int(at[k]) - out[k]) for k in LEARN_KEYS}
    out["_base"] = base
    return out


FLAT = "none arriving now — "


def _count(v: Any) -> str:
    return "not counted" if v is None else f"{int(v):,}"


def projected_words(at: dict | None, full: bool = False) -> str:
    at = at or {}
    parts = []
    mark = "" if at.get("flat") else "≈"
    late = at.get("unsettled") if isinstance(at.get("unsettled"), dict) else {}
    pend = bool(at.get("pending")) and not late

    def held(key: str) -> bool:
        v = late.get(key)
        return isinstance(v, (int, float)) and not isinstance(v, bool) and v > 0

    def said(key: str, one: str, many: str) -> None:
        n = int(at[key])
        parts.append(f"{mark}{n:,} {one if n == 1 else many}{_us.apart(late.get(key))}")
    first = "labeled_menus" if at.get("labeled_menus") is not None else "menus" if at.get("menus") is not None \
        else None
    if first == "labeled_menus":
        said("labeled_menus", "menu with outcomes", "menus with outcomes")
    elif first == "menus":
        said("menus", "menu", "menus")
    if at.get("labeled") is not None and (full or not first or not (held(first) or held("labeled"))) \
            and not (pend and first and not full):
        said("labeled", "outcome row", "outcome rows")
    if pend and parts:
        parts[-1] += PENDING_WORDS["delay" if full else "short"]
    return (FLAT if at.get("flat") and parts else "") + ", ".join(parts)


def _unsettled_line(b: dict, lr: dict) -> str:
    try:
        if lr.get("split_pending"):
            return PENDING_WORDS["line"]
        late = lr.get("unsettled") if isinstance(lr.get("unsettled"), dict) else None
        if late is None or not any(isinstance(v, int) and v > 0 for v in late.values()):
            return ""
        until = ""
        try:
            from . import profile
            until = profile.until_first(str(b.get("id") or ""), profile.block(str(b.get("id") or ""), b))
        except Exception:
            until = ""
        u = late.get("menus")
        if lr.get("menus") is not None and u is not None:
            menus = "of these menus " + (p34.HISTORY_WORDS["split_measure"].format(
                s=int(lr["menus"]), u=int(u), until=_us.out_until(until, u)) if u else f"{int(lr['menus']):,} settled")
        else:
            menus = "the history holds unsettled menus" + (_us.out_until(until) if until else "")
        lm, lb = lr.get("labeled_menus"), lr.get("labeled")
        sent = (f"the history sent has {_count(lm)} settled menus with an outcome{_us.apart(late.get('labeled_menus'))}"
                if lm is not None else "its settled menus with an outcome are not counted")
        rows = (f"{_count(lb)} rows with an outcome in them{_us.apart(late.get('labeled'))}" if lb is not None
                else "its rows with an outcome not counted")
        return (f"- unsettled: {menus} — P34 learns from settled rows only, each by its own T; by the same count, "
                f"{sent}, {rows}; each delay below counts them the same way then, the unsettled part apart")
    except Exception:
        return ""


SENT_WORDS = {
    "menus": " — every menu sent, its {u:,} unsettled menu{s} included",
    "rows": " — every row sent, those of unsettled menus included",
    "average": "- {avg:,.1f} outcome rows a settled menu with outcomes, on average (the unsettled menus left out)",
    "average_all": " (the unsettled menus included: their part is not measured)",
}

PENDING_WORDS = {
    "now": " — every menu sent, the unsettled ones included (the line below: not split yet)",
    "line": ("- unsettled: which of these menus are unsettled (their write-off still ahead: P34 leaves them out until "
             "they are written off) is counted with the next measure — until then what P34 learns of them is not "
             "counted; each delay below counts every menu sent, the unsettled ones included"),
    "delay": " (every menu sent: which menus are unsettled is counted with the next measure)",
    "short": " (incl. unsettled)",
}


def _late_part(lrn: dict) -> dict | None:
    """The unsettled part of projection's `learns` when it holds any (part F) — None unsplit, learned or empty."""
    late = lrn.get("unsettled") if isinstance(lrn.get("unsettled"), dict) else None
    if late is None or not any(isinstance(v, int) and not isinstance(v, bool) and v > 0 for v in late.values()):
        return None
    return late


def _sent_note(lrn: dict) -> str:
    try:
        if lrn.get("split_pending"):
            return PENDING_WORDS["now"]
        late = _late_part(lrn)
        if late is None:
            return ""
        u = late.get("menus")
        if isinstance(u, int) and u > 0:
            return SENT_WORDS["menus"].format(u=u, s="" if u == 1 else "s")
        return SENT_WORDS["rows"]
    except Exception:
        return ""


def _average_lines(cur: dict, lrn: dict) -> list[str]:
    try:
        if _late_part(lrn) is None:
            if cur.get("labeled") is not None and cur.get("labeled_menus"):
                return [f"- {cur['labeled'] / cur['labeled_menus']:,.1f} outcome rows a menu with outcomes, on "
                        "average" + (SENT_WORDS["average_all"] if lrn.get("split_pending") else "")]
            return []
        if lrn.get("labeled") is not None and lrn.get("labeled_menus") is not None:
            return [SENT_WORDS["average"].format(avg=lrn["labeled"] / lrn["labeled_menus"])] \
                if lrn["labeled_menus"] else []
        if cur.get("labeled") is not None and cur.get("labeled_menus"):
            return [f"- {cur['labeled'] / cur['labeled_menus']:,.1f} outcome rows a menu with outcomes, on average"
                    + SENT_WORDS["average_all"]]
        return []
    except Exception:
        return []


def projection_lines(b: dict, days: Any = DELAYS, now: float | None = None) -> list[str]:
    p = projection(b, days, now)
    cur, per = p["now"], p["per_day"]
    lrn = p.get("learns") or {}
    out = ["", "## The history: what P34 is sent now, and what arrives when",
           f"- now: {_count(cur.get('menus'))} menus, {_count(cur.get('labeled_menus'))} of them with an outcome, "
           f"{_count(cur.get('labeled'))} rows with an outcome" + _sent_note(lrn)]
    late_line = _unsettled_line(b, lrn)
    if late_line:
        out.append(late_line)
    out += _average_lines(cur, lrn)
    out.append(f"- what P34's documentation asks of a history: at least {FLOOR_MENUS} menus with outcomes "
               f"({FLOOR_MENUS_GOOD}+ recommended; its deeper analysis about {p34.DEEP_MENUS}), about "
               f"{FLOOR_PER_MENU}+ deals with an outcome a menu, and deals whose outcome changes with the order size. "
               "P34's models change and need less with each release: below these a fit is delayed, never given up")
    if p.get("gap"):
        ask = GAP_WORDS["ask"]
        out.append(f"- COVERAGE: {gap_words(p['gap'])}. {ask[:1].upper()}{ask[1:]}")
    sched = p.get("schedule")
    if sched:
        n = f"{sched['per_day']:,.1f}".removesuffix(".0") if sched.get("per_day") else ""
        out.append(f"- when outcomes arrive: a menu's outcome comes one horizon after it ({_t(sched['horizon'])} T"
                   f"{GAP_WORDS['by'][sched.get('horizon_by') or 'timing']}; one T is {sched['t_hours']:g} hours): "
                   f"{sched['waiting']:,} menus without an outcome are younger than that and reach it one by one"
                   + (f"; the history adds about {n} menu{'' if n == '1' else 's'} a day" if n else ""))
    if per.get("menus") is None and per.get("labeled") is None:
        out.append(f"- growth: not read yet (the data samples span less than {GROWTH_MIN_SPAN_S / DAY:g} days of the "
                   f"last {GROWTH_DAYS} — a history built or extended at once is no growth)")
        if not sched:
            return out
    else:
        out.append("- growth over the last " + (f"{p['span_days']:g}" if p.get("span_days") else str(GROWTH_DAYS))
                   + " days: " + ", ".join(x for x in (
                       f"{per['menus']:,.1f} menus a day" if per.get("menus") is not None else "",
                       f"{per['labeled']:,.0f} outcome rows a day" if per.get("labeled") is not None else "") if x))
    for key, what in (("menus", "menus"), ("labeled", "outcome rows")):
        g = (p.get("growth") or {}).get(key) or {}
        if g.get("stopped"):
            out.append(f"- {what}: none added in the last {g['idle_days']} days (about {g['was']:,.1f} a day "
                       "before) — it STOPPED: find why (a collector, the labelling, the market) — a delay alone adds "
                       "nothing")
        elif g.get("per_day") == 0:
            out.append(f"- {what}: none added over the days read — unless the first of them are still within their "
                       "horizon (say when they are due), a delay alone adds nothing: say what would make them arrive")
        if g.get("reset"):
            out.append(f"- {what}: the count fell by more than {GROWTH_DROP:.0%} within the last {GROWTH_DAYS} days (a "
                       "relabel or a rebuild) — the growth is read from the days after it")
    if (p.get("amount") or {}).get("words"):
        out.append(f"- {p['amount']['words']}")
    for d, at in p["at"].items():
        said = projected_words(at, full=True)
        if said:
            out.append(f"- in {d} days, " + ("as the menus reach the horizon" if sched else "on that growth")
                       + f": {said}")
    if sched:
        out.append("- by the menus' own dates, if their outcomes are built as the labelled menus' were — a delay adds "
                   "only the menus that reach the horizon by then, never the ones already past it without an outcome")
    else:
        out.append("- a straight line from the growth measured: outcomes arrive one horizon after their menu, so a "
                   "delay shorter than the horizon adds menus without outcomes — check the horizon before proposing "
                   "delays")
    return out
