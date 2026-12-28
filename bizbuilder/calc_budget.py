from __future__ import annotations

import json
import statistics
import time
from typing import Any

from fastapi import APIRouter, Body, HTTPException, Request

from . import caller, db, events, p34
from . import workflow_schema

router = APIRouter()

MODES = ("progress", "time")
UPDATES_MIN = 3
UPDATES_MAX = 5
TIME_MIN_S, TIME_MAX_S = 60, 7 * 86400
SOURCES = {"default": "the Builder default", "discovery": "the robot, at Discover",
           "description": "the market's description (optimized)", "member": "you",
           "agent": "your agent", "robot": "the robot", "experiment": "the budget experiment"}
CHOSEN = ("member", "agent", "robot", "description")
HF_INTERVAL_S = 4 * 3600
RESERVE_SHARE, RESERVE_MIN_S, RESERVE_MAX_S = 0.2, 60, 15 * 60
EXPERIMENT_FITS = 2
EXPERIMENT_TRIES_MAX = 4
EVIDENCE_DAYS = 30
EVIDENCE_FITS = 10
GAIN_MIN = 0.10
WHY_MAX = 600
EXP_STATES = ("planned", "running", "done", "skipped")



def _stored(b: dict | None) -> dict:
    raw = (b or {}).get("calc_budget")
    doc = db.jload(raw, {}) if isinstance(raw, str) else raw
    if not isinstance(doc, dict):
        return {}
    if doc.get("mode") == "progress" and doc.get("updates") in (1, 2, "1", "2"):
        return {**doc, "updates": UPDATES_MIN,
                "why": f"Update {doc['updates']} is disabled. New fits use the third update."}
    return doc


def tempo_s(b: dict) -> float:
    """How often this business's menus come (seconds): its saved schedule's next two runs, else its cadence, else a day (menus.menu_interval_s from now)."""
    from . import menus
    try:
        return float(menus.menu_interval_s(b, {"expires_at": time.time()}))
    except Exception:
        return float(menus.DEFAULT_VALID_S)


def high_frequency(b: dict) -> bool:
    """A market where options must be selected as soon as a menu is there: its offers last one session or tick (menus.session_market — t5market), or its menus come every HF_INTERVAL_S or more often."""
    from . import menus
    return bool(menus.session_market(b) or tempo_s(b) <= HF_INTERVAL_S)


def default(b: dict) -> dict:
    """The default for new and existing businesses at every menu cadence."""
    return {"mode": "progress", "updates": UPDATES_MIN, "source": "default",
            "why": "Use the third update starting with the first menu, even on fast markets."}


def get(b: dict) -> dict:
    """The business's effective budget, including any experiment on the default."""
    doc = _stored(b)
    if doc.get("mode") in MODES:
        return doc
    out = default(b)
    if isinstance(doc.get("experiment"), dict):
        out["experiment"] = doc["experiment"]
    return out


def norm(body: Any) -> tuple[dict, list[str]]:
    errs: list[str] = []
    if not isinstance(body, dict):
        return {}, ["a JSON object: {mode: progress, updates: 3-5 | max} or {mode: time, minutes: N}"]
    mode = body.get("mode")
    if mode is None:
        mode = "time" if any(k in body for k in ("minutes", "seconds")) else "progress"
    if mode not in MODES:
        return {}, ["mode: progress (wait for N portfolio updates) or time (stop after a time limit)"]
    if mode == "progress":
        u = body.get("updates", UPDATES_MIN)
        if isinstance(u, str) and u.strip().lower() in ("max", "all", "full", "exhausted", "0"):
            u = 0
        try:
            u = int(u)
        except (TypeError, ValueError, OverflowError):
            u = -1
        raw = body.get("updates")
        fractional = isinstance(raw, float) and not raw.is_integer()
        if isinstance(raw, bool) or fractional or (u != 0 and not UPDATES_MIN <= u <= UPDATES_MAX):
            errs.append(f"updates: {UPDATES_MIN}-{UPDATES_MAX} (default {UPDATES_MIN}) or max (until P34 has "
                        "nothing more to add)")
        return ({"mode": "progress", "updates": u} if not errs else {}), errs
    sec = body.get("seconds")
    if sec is None and body.get("minutes") is not None:
        try:
            sec = float(body["minutes"]) * 60
        except (TypeError, ValueError):
            sec = None
    try:
        sec = float(sec)
    except (TypeError, ValueError):
        sec = -1
    if isinstance(body.get("minutes"), bool) or isinstance(body.get("seconds"), bool) \
            or not TIME_MIN_S <= sec <= TIME_MAX_S:
        errs.append(f"minutes: {TIME_MIN_S // 60} to {TIME_MAX_S // 60:,} (the calculation is stopped that long after "
                    "the fit is sent, whatever it has)")
        return {}, errs
    return {"mode": "time", "seconds": int(round(sec))}, errs


def _span(s: float) -> str:
    from . import menus
    if 0 < float(s) < 59.5:
        return f"{max(1, int(round(float(s))))} s"
    return menus._span(s)


def _nth(n: int) -> str:
    return {1: "first", 2: "second", 3: "third", 4: "fourth", 5: "fifth"}.get(n, f"{n}th")


def _steps(n: int) -> str:
    return f"{n} analysis step{'s' if n != 1 else ''}"


def short(budget: dict) -> str:
    if budget.get("mode") == "time":
        return f"{_span(float(budget.get('seconds') or 0))} time limit"
    u = int(budget.get("updates") or 0)
    return "until P34 has nothing more to add" if u == 0 else f"{_nth(u)} update"


def words(budget: dict) -> str:
    if budget.get("mode") == "time":
        return (f"Stop the calculation {_span(float(budget.get('seconds') or 0))} after the fit is sent, whatever it "
                "has — the portfolio served by then is taken; none served: the fit is cancelled")
    u = int(budget.get("updates") or 0)
    if u == 0:
        return ("Wait until P34 has nothing more to add to the portfolio — the deepest analysis, slow and expensive")
    return f"Take P34's portfolio at its {_nth(u)} update"


def source_words(budget: dict) -> str:
    src = budget.get("source") or "default"
    who = budget.get("by")
    if src in ("member", "agent") and who:
        return caller.third_person(who) if src == "agent" else "you"
    return SOURCES.get(src, src)


def reserve_s(m: dict | None) -> float:
    """The time kept before menu `m`'s expiry to build the cart from a taken portfolio: a fifth of its validity (ready → expiry), within RESERVE_MIN_S and RESERVE_MAX_S."""
    if not m or not m.get("expires_at"):
        return float(RESERVE_MIN_S)
    start = next((float(m[k]) for k in ("ready_at", "created_at") if m.get(k) is not None), float(m["expires_at"]))
    valid = max(0.0, float(m["expires_at"]) - start)
    return float(min(max(valid * RESERVE_SHARE, RESERVE_MIN_S), RESERVE_MAX_S))


def use_by(m: dict | None) -> float | None:
    """When a portfolio served for menu `m` is taken whatever the budget: its expiry less reserve_s."""
    if not m or not m.get("expires_at"):
        return None
    return float(m["expires_at"]) - reserve_s(m)



def _experiment(b: dict) -> dict:
    e = _stored(b).get("experiment")
    return e if isinstance(e, dict) else {}


def experiment_state(b: dict) -> str:
    e = _experiment(b)
    if e.get("state") in EXP_STATES:
        return e["state"]
    return "skipped" if get(b).get("source") == "description" else "recommended"


def store(b: dict, budget: dict, *, source: str, who: str, why: str = "", optimized: bool = False,
          experiment: dict | None = None) -> dict:
    """Validate and set the business's budget."""
    budget, errors = norm(budget)
    if errors:
        raise ValueError("; ".join(errors))
    if optimized:
        source = "description"
    cur = _stored(b)
    exp = dict(experiment) if experiment is not None else dict(cur.get("experiment") or {})
    if source == "description" and exp.get("state") not in ("running", "done"):
        exp = {"state": "skipped", "at": time.time(), "why": "the budget came optimized with the market's description"}
    elif source == "discovery" and not exp.get("state"):
        exp = {"state": "planned", "want": EXPERIMENT_FITS, "at": time.time(), "by": "the robot, at Discover"}
    doc = {**budget, "source": source, "by": who, "why": (why or "").strip()[:WHY_MAX], "at": time.time()}
    if exp:
        doc["experiment"] = exp
    db.update_business(b["id"], calc_budget=json.dumps(doc))
    events.emit("user" if source in ("member", "agent") else "supervisor",
                f"{who} set the calculation budget: {short(doc)}" + (f" — {doc['why']}" if doc["why"] else ""),
                business_id=b["id"])
    events.state(b["id"], "menus")
    return doc


def _save_experiment(b: dict, exp: dict) -> None:
    """The experiment's record, inside the stored budget (a business on the default keeps the default: only the experiment is stored)."""
    cur = db.business(b["id"]) or b
    doc = _stored(cur)
    doc["experiment"] = exp
    db.update_business(b["id"], calc_budget=json.dumps(doc))
    events.state(b["id"], "menus")


def start_experiment(b: dict, who: str, want: int = EXPERIMENT_FITS) -> dict:
    from . import fit_burst
    if fit_burst.limited():
        return skip_experiment(b, "the app", fit_burst.WORDS["experiment_skipped"])
    exp = {"state": "planned", "want": max(1, min(int(want or EXPERIMENT_FITS), EXPERIMENT_TRIES_MAX)),
           "at": time.time(), "by": who, "fits": [], "complete": []}
    _save_experiment(b, exp)
    tail = " that reuse its cache" if measured_role(b) == "reuse" else ""
    events.emit("user" if caller.is_member(who) or who.startswith("your agent") else "supervisor",
                f"{who} started the calculation budget experiment: the next {exp['want']} P34 fits{tail} are taken at "
                "the budget as usual, and P34 calculates on to its end to measure what each further update adds",
                business_id=b["id"])
    return exp


def skip_experiment(b: dict, who: str, why: str = "") -> dict:
    exp = {**_experiment(b), "state": "skipped", "at": time.time(), "by": who, "why": why[:WHY_MAX]}
    _save_experiment(b, exp)
    events.emit("supervisor", f"{who} skipped the calculation budget experiment", business_id=b["id"])
    return exp



def for_fit(b: dict, *, progressive: bool, mock: bool = False, fit_id: str | None = None,
            role: str | None = None, held: bool = False) -> dict:
    bud = get(db.business(b["id"]) or b)
    snap = {k: bud.get(k) for k in ("mode", "updates", "seconds", "source") if bud.get(k) is not None}
    if not progressive:
        return snap
    exp = _experiment(db.business(b["id"]) or b)
    from . import fit_burst
    if fit_burst.limited():
        if exp.get("state") in ("planned", "running"):
            skip_experiment(b, "the app", fit_burst.WORDS["experiment_skipped"])
        return snap
    if not mock and not held and fit_id and exp.get("state") in ("planned", "running") and _experiment_fit(b, role):
        fits = list(exp.get("fits") or [])
        if len(exp.get("complete") or []) + _open_experiments(fits) < int(exp.get("want") or EXPERIMENT_FITS) \
                and len(fits) < EXPERIMENT_TRIES_MAX:
            snap["observe"] = True
            _save_experiment(b, {**exp, "state": "running", "fits": fits + [fit_id]})
    return snap


def _open_experiments(fids: list) -> int:
    if not fids:
        return 0
    marks = ",".join("?" * len(fids))
    r = db.q1(f"SELECT COUNT(*) n FROM fits WHERE id IN ({marks}) AND (status IN ('grounding','queued','processing') "
              "OR observing=1)", tuple(fids))
    return int((r or {}).get("n") or 0)


def _fit_budget(f: dict) -> dict:
    raw = f.get("budget")
    doc = db.jload(raw, {}) if isinstance(raw, str) else raw
    return doc if isinstance(doc, dict) else {}


def due(b: dict, f: dict, m: dict | None, now: float | None = None) -> dict | None:
    from . import menus
    now = now or time.time()
    if not f or f.get("status") not in p34.LIVE:
        return None
    if menus._team_holds(b, f):
        return None
    if p34.stop_pending(f, now):
        return None
    v2 = p34.progressive(f)
    if f.get("released_at"):
        return ({"op": "stop", "by": "expiry", "since": float(f["released_at"]),
                 "why": "its hold past the menu's expiry ended"} if v2 else None)
    sel = p34.served(f) if v2 else 0
    upd = int(p34.v2_state(f).get("update") or 0) if v2 else 0
    if m and m.get("status") == "fitting" and m.get("fit_id") == f["id"] and m.get("expires_at") \
            and float(m["expires_at"]) <= now:
        mode = menus.keep_mode(b, m)
        if mode == "warmup":
            from . import warmup
            return warmup.due(b, f, m, now)
        if mode == "first":
            if sel > 0:
                return {"op": "stop", "by": "keep", "since": float(f.get("changed_at") or now),
                        "why": f"its first portfolio ({sel} trade{'s' if sel != 1 else ''}) came after the menu's "
                               "expiry — the fit was kept until its first portfolio"}
            if v2 and p34.ready(f)[1]:
                return {"op": "stop", "by": "keep", "since": float(f.get("changed_at") or now),
                        "why": "its first analysis step with a trade finished after the menu's expiry — the fit "
                               "was kept until its first portfolio, which P34 issues when the calculation ends"}
            cap = float(m["expires_at"]) + menus.KEEP_FIRST_CAP_S
            if now >= cap:
                return {"op": "cancel_kept", "by": "keep", "since": cap,
                        "why": f"it was kept {_span(menus.KEEP_FIRST_CAP_S)} past the menu's expiry for its first "
                               "portfolio, and none came"}
        rec = (m.get("meta") or {}).get("cancel_refused")
        if mode == "off" and v2 and not (isinstance(rec, dict) and rec.get("fit_id") == f["id"]):
            return {"op": "expire", "by": "expiry", "since": float(m["expires_at"]),
                    "why": f"menu #{m['seq']} expired at {menus._utc(m['expires_at'])}"}
        return None
    snap = _fit_budget(f)
    bud = snap if snap.get("mode") in MODES else get(b)
    observe = bool(snap.get("observe")) and v2
    if bud.get("mode") == "time" and not (m and menus.keep_mode(b, m) == "warmup"):
        limit = float(bud.get("seconds") or 0)
        if limit and now - float(f.get("submitted_at") or now) >= limit:
            why = f"its time budget ({_span(limit)}) ran out"
            return {"op": "take" if observe and sel else "stop", "by": "time", "why": why,
                    "since": float(f.get("submitted_at") or now) + limit}
    steps, has = p34.ready(f) if v2 else (0, False)
    if steps:
        want = int(bud.get("updates") or 0) if bud.get("mode") == "progress" else 0
        if has and want and steps >= want:
            return {"op": "stop", "by": "budget", "since": float(f.get("changed_at") or now),
                    "why": f"its calculation budget was reached: {short(bud)} ({_steps(steps)} ready — P34 issues "
                           "this market's portfolio when the calculation ends)"}
        ub = use_by(m) if m and m.get("fit_id") == f["id"] and m.get("status") == "fitting" else None
        if ub and now >= ub and (has or menus.keep_mode(b, m) == "off"):
            return {"op": "stop", "by": "use_by", "since": ub,
                    "why": f"menu #{m['seq']} expires at {menus._utc(m['expires_at'])}: the calculation is ended "
                           f"with {_steps(steps)} ready, and the portfolio P34 issues from "
                           f"{'them' if steps != 1 else 'it'} is used, {_span(reserve_s(m))} before it, in time to "
                           "build the cart"}
        return None
    if not v2 or not upd:
        return None
    want = int(bud.get("updates") or 0) if bud.get("mode") == "progress" else 0
    if sel and want and upd >= want:
        return {"op": "take" if observe else "stop", "by": "budget", "since": float(f.get("changed_at") or now),
                "why": f"its calculation budget was reached: {short(bud)} ({sel} trade{'s' if sel != 1 else ''})"}
    ub = use_by(m) if m and m.get("fit_id") == f["id"] and m.get("status") == "fitting" else None
    if ub and now >= ub and (sel or menus.keep_mode(b, m) == "off"):
        got = (f"the portfolio served so far (update {upd}, {sel} trade{'s' if sel != 1 else ''}) is taken"
               if sel else f"P34's latest answer (update {upd}: nothing selected) is used")
        return {"op": "take" if observe else "stop", "by": "use_by", "since": ub,
                "why": f"menu #{m['seq']} expires at {menus._utc(m['expires_at'])}: {got} {_span(reserve_s(m))} "
                       "before it, in time to build the cart"}
    return None



def _curve(f: dict) -> list[dict]:
    raw = f.get("updates")
    c = db.jload(raw, []) if isinstance(raw, str) else raw
    return [u for u in c if isinstance(u, dict)] if isinstance(c, list) else []


def complete(f: dict) -> bool:
    return p34.v2_state(f).get("final_reason") == "complete"


def on_observed(b: dict, f: dict) -> None:
    exp = _experiment(db.business(b["id"]) or b)
    if exp.get("state") not in ("planned", "running") or f["id"] not in (exp.get("fits") or []):
        return
    done = list(exp.get("complete") or [])
    if complete(f) and f["id"] not in done and _measures(b, f):
        done.append(f["id"])
    exp = {**exp, "complete": done}
    tried = len(exp.get("fits") or [])
    if len(done) < int(exp.get("want") or EXPERIMENT_FITS) and tried < EXPERIMENT_TRIES_MAX:
        _save_experiment(b, exp)
        return
    rec = recommend(db.business(b["id"]) or b)
    exp.update(state="done", ended_at=time.time(), rec=rec)
    _save_experiment(b, exp)
    cur = db.business(b["id"]) or b
    bud = get(cur)
    applied = bool(rec and rec.get("budget") and bud.get("source") not in CHOSEN)
    if applied:
        store(cur, rec["budget"], source="experiment", who="the app", why=rec["why"],
              experiment={**exp, "applied": True})
    text = (f"the calculation budget experiment ended: {rec['why']}" if rec else
            "the calculation budget experiment ended without a complete measurement — the budget stays as it is")
    if rec and not applied and rec.get("budget"):
        text += f" — recommended: {short(rec['budget'])} (your choice, {short(bud)}, stays; apply it on the Menus tab)"
    elif applied:
        text += f" — the budget is now {short(rec['budget'])}"
    events.emit("supervisor", text, business_id=b["id"])
    db.notify(b["id"], "info", f"“{b['name']}”: {text}.")


def _validity_s(b: dict) -> float | None:
    """The median validity (ready → expiry) of this business's recent ready menus (never a late result's)."""
    rows = db.q("SELECT expires_at - ready_at d FROM menus WHERE business_id=? AND ready_at IS NOT NULL AND expires_at "
                "IS NOT NULL AND ready_at>? AND COALESCE(json_extract(CASE WHEN json_valid(meta) THEN meta END, "
                "'$.expires_by'), '')!='late_fit' ORDER BY ready_at DESC LIMIT 10",
                (b["id"], time.time() - EVIDENCE_DAYS * 86400))
    xs = [float(r["d"]) for r in rows if r["d"] is not None and float(r["d"]) > 0]
    return float(statistics.median(xs)) if xs else None


EVIDENCE_ROLES = ("all", "reuse", "build")


def measured_role(b: dict) -> str:
    from . import p34_context
    try:
        if p34.settings(b)["p34_api_mode"] not in (p34.API_V3, p34.API_AUTO):
            return "all"
    except Exception:
        pass
    if p34_context.mode(b) == "fresh":
        return "build"
    r = db.q1("SELECT 1 FROM fits WHERE business_id=? AND api='v3' AND engine='p34' AND submitted_at>? AND "
              "CASE WHEN json_valid(request) THEN json_extract(request, '$.context.role') END IN ('build','reuse') "
              "LIMIT 1", (b["id"], time.time() - EVIDENCE_DAYS * 86400))
    return "reuse" if r else "all"


def _experiment_fit(b: dict, role: str | None) -> bool:
    m = measured_role(b)
    if m == "reuse":
        return role == "reuse"
    if m == "build":
        return role in ("build", "full")
    return role != "build"


def _role_cond(role: str) -> str:
    from . import menus
    if role == "reuse":
        return f" AND api='v3' AND {menus.role_sql('reuse')}"
    if role == "build":
        return f" AND api='v3' AND {menus.role_sql('full')}"
    return ""


def _measures(b: dict, f: dict) -> bool:
    m = measured_role(b)
    if m == "all":
        return True
    from . import menus
    if m == "reuse":
        return menus.fit_role(f) == "reuse"
    return (f or {}).get("api") == "v3" and menus.fit_role(f) != "reuse"


def evidence(b: dict, role: str | None = None) -> list[dict]:
    role = role if role in EVIDENCE_ROLES else measured_role(b)
    rows = db.q("SELECT id, updates, progress FROM fits WHERE business_id=? AND api IN ('v2','v3') AND engine='p34' "
                f"AND updates IS NOT NULL AND submitted_at>?{_role_cond(role)} ORDER BY submitted_at DESC LIMIT ?",
                (b["id"], time.time() - EVIDENCE_DAYS * 86400, EVIDENCE_FITS))
    by: dict[int, list[dict]] = {}
    full = 0
    for r in rows:
        if complete(r):
            full += 1
        for u in _curve(r):
            if u.get("at_s") is not None:
                by.setdefault(int(u["update"]), []).append(u)
    out = []
    for k in sorted(by):
        us = by[k]
        out.append({"update": k, "fits": len(us), "complete": full,
                    "at_s": float(statistics.median(float(u["at_s"]) for u in us)),
                    "trades": float(statistics.median(float(u.get("n_selected") or 0) for u in us)),
                    "profit": float(statistics.median(float(u.get("profit") or 0) for u in us))})
    return out


def builds(b: dict) -> dict | None:
    if measured_role(b) != "reuse":
        return None
    ev = evidence(b, "build")
    if not ev:
        return None
    first = ev[0]
    n = int(first["fits"])
    return {"fits": n, "first_s": first["at_s"],
            "words": (f"A whole fit — P34's cache built or rebuilt, the history grounded and fitted — gave its first "
                      f"update ~{_span(first['at_s'])} after it was sent (the median of {n}). Whole fits come when "
                      "the cache is built or rebuilt, or P34 cannot use it for a menu: not what a menu's fit takes")}


MEASURED = {"reuse": "the fits that reuse P34's cache — what a menu's fit takes once the cache is there",
            "build": "the fits that build P34's cache — with “Always send full fits” every menu's fit is one",
            "all": "every P34 fit"}
NO_REUSE = (f"No fit that reused P34's cache was measured in the last {EVIDENCE_DAYS} days, so nothing measures what "
            "a menu's fit takes: a fit that reuses the cache is only scored, its updates in seconds to minutes. Never "
            "judge the budget by a whole fit's time. The first build of a business in setup is a warm-up: it may run "
            "past its menu's expiry (until a model can score, or its cap), then a fresh menu reuses the cache")


def recommend(b: dict, role: str | None = None) -> dict | None:
    role = role if role in EVIDENCE_ROLES else measured_role(b)
    ev = evidence(b, role)
    if not ev:
        return None
    sent = "a fit that reuses P34's cache is sent" if role == "reuse" else "the fit is sent"
    valid = _validity_s(b)
    window = (valid - min(max(valid * RESERVE_SHARE, RESERVE_MIN_S), RESERVE_MAX_S)) if valid else None
    fits_in = [e for e in ev if window is None or e["at_s"] <= window]
    minimum = {"mode": "progress", "updates": UPDATES_MIN}
    if not fits_in:
        return {"budget": minimum, "evidence": ev, "window_s": window,
                "why": (f"even P34's first portfolio takes ~{_span(ev[0]['at_s'])} after {sent}, longer than the "
                        f"~{_span(window or 0)} this market's menus leave. Keep the third update and review menu timing.")}
    pick = fits_in[0]
    for e in fits_in[1:]:
        prev = next((x for x in ev if x["update"] == e["update"] - 1), None)
        base = abs(prev["profit"]) if prev else 0.0
        if prev and e["profit"] - prev["profit"] >= GAIN_MIN * max(base, 1e-9) and e["trades"] >= prev["trades"]:
            pick = e
    if pick["update"] < UPDATES_MIN:
        return {"budget": minimum, "evidence": ev, "window_s": window,
                "why": (f"update {pick['update']} lands ~{_span(pick['at_s'])} after {sent}. The third update is "
                        "the earliest available budget. The menu's use-by still takes the latest answer.")}
    last = ev[-1]
    exhausted = pick is last and len(fits_in) == len(ev) and last["complete"] > 0
    budget = {"mode": "progress", "updates": 0 if exhausted else int(pick["update"])}
    deeper = next((e for e in ev if e["update"] == pick["update"] + 1), None)
    why = (f"update {pick['update']} lands ~{_span(pick['at_s'])} after {sent} with ~{pick['trades']:.0f} "
           f"trades (predicted {pick['profit']:,.2f})"
           + (f"; update {deeper['update']} would come at ~{_span(deeper['at_s'])}"
              + (" — after the menus' use-by" if window is not None and deeper["at_s"] > window else
                 " for too little more") if deeper else "")
           + (f" (menus leave ~{_span(window)})" if window else ""))
    return {"budget": budget, "evidence": ev, "window_s": window, "why": why}



GATE = ("no calculation budget set yet — use `hcb p34 budget set --updates 3 --why 'third update from the first menu'` "
        "by default at every cadence. Use --from-description only for an optimized market budget "
        "(3-5 updates, max, or --minutes N).")


def gate(b: dict) -> tuple[bool, str]:
    doc = _stored(b)
    if doc.get("mode") in MODES and doc.get("source") not in (None, "", "default"):
        return True, ""
    return False, GATE


def apply_market(b: dict) -> bool:
    """A business set up on a market whose definition carries an optimized `calc_budget` starts with it (source description: no experiment)."""
    if _stored(b).get("mode") in MODES:
        return False
    from . import markets
    try:
        mk = markets.get(b.get("market_id")) or {}
    except Exception:
        return False
    raw = mk.get("calc_budget") if isinstance(mk, dict) else None
    if not isinstance(raw, dict):
        return False
    bud, errs = norm(raw)
    if errs:
        return False
    store(b, bud, source="description", who="the market's definition",
          why=str(raw.get("why") or "the market's description states an optimized budget"))
    return True


OPTIONS = [{"id": "3", "label": "Third update", "tip": "Default for every market, starting with the first menu"},
           {"id": "max", "label": "Until exhausted", "tip": "Wait until P34 has nothing more to add — the slowest and "
                                                            "most expensive"},
           {"id": "time", "label": "Time limit", "tip": "Timing is critical: the calculation is stopped this long after "
                                                        "the fit is sent, whatever it has; none served: cancelled"}]


def _exp_view(b: dict) -> dict:
    e = _experiment(b)
    st = experiment_state(b)
    from . import fit_burst
    if fit_burst.limited() and st != "done":
        return {"state": "skipped", "text": fit_burst.WORDS["experiment_skipped"], "rec": None, "start": False,
                "skip": False, "start_label": "Run the experiment", "skip_label": "Skip"}
    want = int(e.get("want") or EXPERIMENT_FITS)
    n = len(e.get("complete") or [])
    tail = " that reuse P34's cache" if st in ("recommended", "planned", "running") and measured_role(b) == "reuse" \
        else ""
    rec = e.get("rec") if isinstance(e.get("rec"), dict) else None
    if rec and norm(rec.get("budget"))[1]:
        rec = None
    text = {"recommended": ("Recommended: measure what each further update adds and when it lands. The next "
                            f"{EXPERIMENT_FITS} fits{tail} are taken at the budget as usual — the menu is traded — and "
                            "P34 calculates on to its end (charged for that compute); then the app recommends the "
                            "budget."),
            "planned": f"Planned: the next {want} P34 fits{' that reuse its cache' if tail else ''} measure their "
                       "whole calculation.",
            "running": f"Running: {n} of {want} fits{tail} measured so far — P34 calculates on after each portfolio is "
                       "taken.",
            "skipped": ("Skipped — " + (e.get("why") or "the budget came optimized with the market's description")
                        if e.get("why") or get(b).get("source") == "description" else "Skipped."),
            "done": "Done — " + ((rec or {}).get("why") or
                                 ("previous recommendation unavailable" if e.get("rec") else
                                  "no complete measurement"))}[st]
    return {"state": st, "text": text, "rec": ({"budget": rec["budget"], "label": short(rec["budget"]),
                                                "why": rec.get("why")} if rec and rec.get("budget") else None),
            "start": st in ("recommended", "skipped", "done"), "skip": st in ("recommended", "planned", "running"),
            "start_label": "Run the experiment" if st == "recommended" else "Run it again",
            "skip_label": "Skip"}


def view(b: dict) -> dict:
    from . import menus
    bud = get(b)
    role = measured_role(b)
    ev = evidence(b, role)
    bl = builds(b)
    hf = high_frequency(b)
    chosen = ("max" if bud.get("mode") == "progress" and int(bud.get("updates") or 0) == 0 else
              "time" if bud.get("mode") == "time" else str(int(bud.get("updates") or UPDATES_MIN)))
    return {"title": "P34 calculation budget", "label": short(bud), "text": words(bud), "chosen": chosen,
            "minutes": round(float(bud.get("seconds") or 0) / 60, 1) if bud.get("mode") == "time" else None,
            "source": bud.get("source") or "default", "set_by": source_words(bud), "why": bud.get("why") or "",
            "tempo": ("high-frequency menus" if hf else "less frequent menus"),
            "reserve": "Whatever the budget, P34's latest answer is taken a fifth of the menu's validity (1–15 "
                       "minutes) before its expiry, in time to build the cart.",
            "cut": menus.cut_view(b),
            "hold": _hold_view(b),
            "options": OPTIONS, "experiment": _exp_view(b), "plan_fits": _plan_fits(),
            "evidence": [{"update": e["update"], "label": f"Update {e['update']}", "at": f"~{_span(e['at_s'])}",
                          "trades": round(e["trades"]), "profit": round(e["profit"], 2), "fits": e["fits"]}
                         for e in ev],
            "measured": f"Measured on {MEASURED[role]}." if role in ("reuse", "build") and ev else None,
            "builds": f"{bl['words']}." if bl else None,
            "no_reuse": (f"No fit that reused P34's cache was measured in the last {EVIDENCE_DAYS} days: a fit that "
                         "reuses it is only scored, its updates in seconds to minutes." if role == "reuse" and not ev
                         else None),
            "tip": ("P34 answers in updates: a fast first portfolio with the obvious trades, then deeper analysis adds "
                    "less obvious ones until it has nothing more to add — each update slower than the one before, "
                    "and each charged for its compute. The budget says when the app takes the portfolio and stops "
                    "the calculation.")}


def robot_view(b: dict) -> dict:
    """`hcb whoami` → calc_budget."""
    bud = get(b)
    e = _exp_view(b)
    return {"budget": short(bud), "rule": words(bud), "set_by": source_words(bud), "why": bud.get("why") or None,
            "use_by": ("P34's latest answer — a portfolio, or nothing selected — is taken a fifth of the menu's "
                       "validity (1–15 min) before its expiry, whatever the budget; a menu cut short of P34's full "
                       "calculation is warned about, never stopped"),
            "experiment": f"{e['state']}: {e['text']}",
            "plan_fits": _plan_fits(robot=True),
            "deep_step": _hold_view(b, robot=True),
            "change": "Default to `hcb p34 budget set --updates 3 --why …`. Respect member and agent choices."}


def _hold_view(b: dict, robot: bool = False) -> Any:
    """deep_step's part of the card (`view`: {text, lift, last} | None) or of `hcb whoami` (robot_text | None)."""
    from . import deep_step
    return deep_step.robot_text(b) if robot else deep_step.view(b)


def show(b: dict) -> dict:
    role = measured_role(b)
    ev = evidence(b, role)
    out = {**robot_view(b), "measured_on": MEASURED[role], "evidence": ev, "recommendation": recommend(b, role)}
    bl = builds(b)
    if bl:
        out["builds"] = bl
    if role == "reuse" and not ev:
        out["note"] = NO_REUSE
    return out


def _plan_fits(robot: bool = False) -> str | None:
    from . import fit_burst
    try:
        if not fit_burst.limited():
            return None
        return fit_burst.robot_view() if robot else ((fit_burst.window() or {}).get("summary") or None)
    except Exception:
        return None


def fit_words(f: dict) -> str | None:
    if not p34.progressive(f):
        return None
    v = p34.v2_state(f)
    st = db.jload(f.get("stopped"), {}) if isinstance(f.get("stopped"), str) else (f.get("stopped") or {})
    upd, n = int(v.get("update") or 0), int(v.get("n_selected") or 0)
    if f.get("status") in p34.LIVE:
        steps, has = p34.ready(f)
        if steps:
            return (f"{_steps(steps)} ready{'' if has else ' (nothing selected yet)'} — P34 issues this market's "
                    "portfolio when the calculation ends")
        if not upd:
            return "no portfolio yet — P34's first update is being calculated"
        return f"update {upd} · {n} trade{'s' if n != 1 else ''} so far — more expected"
    from . import fit_burst
    if v.get("final_reason") == fit_burst.CODE:
        return fit_burst.final_words(f)
    if v.get("final_reason") == "max_updates":
        from . import deep_step
        if said := deep_step.fit_held_words(f, upd):
            return said
    if v.get("final_reason") == "max_updates":
        return fit_burst.WORDS["max_updates"].format(n=upd)
    c = _curve(f)
    last = c[-1] if c else {}
    if isinstance(st, dict) and st.get("taken"):
        found = int(last.get("n_selected") or 0) - int(st.get("served") or 0)
        tail = (" · P34 calculates on (experiment)" if f.get("observing") else
                f" · {found} more trade{'s' if found != 1 else ''} came after it (experiment)" if found > 0 else
                " · nothing more came after it (experiment)")
        return f"taken at update {st.get('update')} ({BY.get(st.get('by'), st.get('by'))}){tail}"
    if isinstance(st, dict) and st.get("by"):
        return f"stopped at update {st.get('update') or 0} — {BY.get(st.get('by'), st.get('by'))}"
    if v.get("final_reason") == "complete":
        return f"P34 had nothing more to add · {upd} update{'s' if upd != 1 else ''}"
    if v.get("final_reason"):
        return f"final ({v['final_reason'].replace('_', ' ')}) · {upd} update{'s' if upd != 1 else ''}"
    return None


BY = {"budget": "its calculation budget", "time": "its time budget", "use_by": "the menu's use-by",
      "keep": "kept until its first portfolio", "expiry": "the menu's expiry", "member": "by you",
      "review": "the state review", "warmup": "the warm-up's end (P34 completes the cache)"}


def screen(b: dict) -> dict:
    bud = get(b)
    f = db.q1("SELECT * FROM fits WHERE business_id=? AND api IN ('v2','v3') ORDER BY submitted_at DESC LIMIT 1",
              (b["id"],))
    return {"budget": short(bud), "set_by": source_words(bud), "experiment": experiment_state(b),
            "fit": fit_words(f) if f else None, "observing": bool(f and f.get("observing"))}


def review(b: dict, now: float, apply: bool) -> list[dict]:
    from . import menus, orchestrator
    out = []
    for f in db.q("SELECT * FROM fits WHERE business_id=? AND status IN ('grounding','queued','processing') AND "
                  "engine!='local'", (b["id"],)):
        m = menus.get(f["menu_id"]) if f.get("menu_id") else None
        act = due(b, f, m, now)
        if not act or now - float(act.get("since") or now) < REVIEW_GRACE_S:
            continue
        nf = orchestrator.end_calculation(b, f, m, act) if apply else None
        out.append({"check": "calc_budget_overrun", "problem": "A P34 fit calculated past its calculation budget",
                    "evidence": f"fit {f['id']}: {act['why']} {_span(now - float(act['since']))} ago, and it is still "
                                f"{f['status']} at P34",
                    "fix": ("ended its calculation now" if nf else "end its calculation (stop it at P34)"),
                    "applied": bool(nf)})
    for f in db.q("SELECT * FROM fits WHERE business_id=? AND observing=1 AND observe_until IS NOT NULL AND "
                  "observe_until<?", (b["id"], now - REVIEW_GRACE_S)):
        done = False
        if apply:
            p34.observe(f["id"], now)
            done = not (db.q1("SELECT observing FROM fits WHERE id=?", (f["id"],)) or {}).get("observing")
            if done:
                on_observed(b, db.q1("SELECT * FROM fits WHERE id=?", (f["id"],)) or f)
        out.append({"check": "calc_budget_observing", "problem": "An experiment fit was still observed past its cap",
                    "evidence": f"fit {f['id']} has been observed since its portfolio was taken, past "
                                f"{_span(p34.OBSERVE_MAX_S)} after it",
                    "fix": "stopped its calculation and ended the observation" if done else "end the observation",
                    "applied": done})
    exp = _experiment(b)
    fids = list(exp.get("fits") or [])
    if exp.get("state") in ("planned", "running") and len(fids) >= EXPERIMENT_TRIES_MAX \
            and not _open_experiments(fids):
        last = db.q1("SELECT * FROM fits WHERE id=?", (fids[-1],))
        if apply and last:
            on_observed(b, last)
        out.append({"check": "calc_budget_experiment", "problem": "The budget experiment never ended",
                    "evidence": f"{len(fids)} experiment fits ended, {len(exp.get('complete') or [])} complete — "
                                "no fit is left to measure",
                    "fix": "ended it with what it measured" if apply and last else "end it with what it measured",
                    "applied": bool(apply and last)})
    return out


REVIEW_GRACE_S = 300



def _biz(bid: str) -> dict:
    b = db.business(bid)
    if not b:
        raise HTTPException(404, "unknown business")
    return b


@router.get("/api/businesses/{bid}/calc-budget")
def get_budget(bid: str):
    return view(_biz(bid))


@router.put("/api/businesses/{bid}/calc-budget")
def put_budget(bid: str, request: Request, body: Any = Body(default={})):
    """Set the budget: {mode: progress, updates: 3-5 | max} or {mode: time, minutes: N}, optional `why`."""
    b = _biz(bid)
    bud, errs = norm(body)
    why = body.get("why") if isinstance(body, dict) else None
    if why is not None and not isinstance(why, str):
        errs.append("why: text")
    if errs:
        raise HTTPException(422, {"errors": errs})
    who = caller.label(request)
    cur = get(b)
    if all(cur.get(k) == bud.get(k) for k in ("mode", "updates", "seconds")) and cur.get("source") != "default":
        return {"ok": True, "stored": "unchanged", "said": "Unchanged", **view(b)}
    doc = store(b, bud, source="member" if caller.is_member(who) else "agent", who=who, why=why or "")
    return {"ok": True, "stored": "applied", "said": f"Calculation budget: {short(doc)} — the next P34 fits are taken "
                                                     "at it (a fit running now keeps the budget it was sent with; "
                                                     "“Use the portfolio so far” takes it sooner)",
            **view(db.business(bid) or b)}


@router.post("/api/businesses/{bid}/calc-budget/experiment")
def post_experiment(bid: str, request: Request, body: Any = Body(default={})):
    """{action: start | skip}."""
    b = _biz(bid)
    action = body.get("action") if isinstance(body, dict) else None
    if action not in ("start", "skip"):
        raise HTTPException(422, {"errors": ["action: start (measure the next fits' whole calculation) or skip"]})
    who = caller.label(request)
    if action == "start":
        exp = start_experiment(b, who)
        tail = " that reuse its cache" if measured_role(b) == "reuse" else ""
        said = (f"The next {EXPERIMENT_FITS} P34 fits{tail} measure their whole calculation (P34 calculates on after "
                "the portfolio is taken — charged for that compute)") if exp.get("state") != "skipped" else \
            exp.get("why") or "The calculation budget experiment is skipped"
    else:
        skip_experiment(b, who)
        said = "The calculation budget experiment is skipped"
    return {"ok": True, "said": said, **view(db.business(bid) or b)}
