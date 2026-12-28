from __future__ import annotations

import hashlib
import json
import os
import threading
import time
import traceback
from typing import Any

from fastapi import APIRouter

from . import accuracy, db, events, marketmap, money, projections

router = APIRouter()

TICK_S = 60
BUCKET_S = 600
RETRY_S = 60
EPS = 0.01

WORDS = {
    "title": "Dashboard",
    "aria": "Dashboard — money at work, the market map and prediction accuracy",
    "notes_label": "How these figures are counted",
    "map_error": "The market map could not be drawn just now ({why}) — the other panels are unaffected.",
    "part_failed": "Home's dashboard shows “{title}” as unreadable",
    "capital": "Home's dashboard and the Portfolios tab disagree on the capital at work",
    "earned": "Home's dashboard and the Portfolios tab disagree on what was earned",
    "shown": "Home's dashboard shows other money totals than its own figures give",
    "options": "A market map tile's options differ from its menu's",
    "left_out": "The market map's 7-day rule is not applied to a book",
    "fix_rebuilt": "rebuilt Home's dashboard (its cached view was out of date)",
    "fix_none": "none — reported (the figures come from the rows named; the dashboard is rebuilt when they move)",
}


def enabled() -> bool:
    return os.environ.get("HCB_DASHBOARD", "on") != "off"


_errors: dict[str, float] = {}


def _log(name: str, e: BaseException) -> None:
    if time.time() - _errors.get(name, 0) > 600:
        _errors[name] = time.time()
        try:
            events.emit("error", f"dashboard {name} failed ({type(e).__name__}): "
                        + "".join(traceback.format_exception(e))[-1500:])
        except Exception:
            pass


def _map_error(e: BaseException) -> dict:
    """The market map's error state: its keys, empty, and the sentence."""
    text = WORDS["map_error"].format(why=type(e).__name__)
    return {"title": marketmap.WORDS["title"], "label": text, "state": "error", "text": text, "value": 0.0,
            "value_label": "—", "groups": [], "left_out": [], "left_line": "", "legend": dict(marketmap.WORDS["legend"]),
            "empty": "", "notes": [], "small_label": marketmap.WORDS["small_label"],
            "more_label": marketmap.WORDS["more"]}


def _parts() -> list[tuple[str, Any, Any]]:
    """(payload key, view, error state) of each panel — read at call time (a test replaces one)."""
    return [("money", money.view, money.error), ("map", marketmap.view, _map_error),
            ("accuracy", accuracy.view, accuracy.failed)]


WJ = "⁠"


def joined(v: Any) -> Any:
    if isinstance(v, str):
        return v.replace("−$", f"−{WJ}$").replace("+$", f"+{WJ}$") if "$" in v else v
    if isinstance(v, dict):
        return {k: joined(x) for k, x in v.items()}
    if isinstance(v, list):
        return [joined(x) for x in v]
    return v


def _facts() -> str:
    bs = db.businesses()
    parts: list[Any] = [money.signature(), marketmap.signature(bs)]
    parts.append(db.q("SELECT business_id, COUNT(*) n, MAX(changed_at) c, MAX(CASE WHEN json_valid(detail) THEN "
                      "json_extract(detail, '$.shown_at') END) s FROM shadow_tracks GROUP BY 1 ORDER BY 1"))
    parts.append(db.q("SELECT business_id, status, COUNT(*) n, MAX(id) m FROM trades GROUP BY 1, 2 ORDER BY 1, 2"))
    parts.append([[b["id"], b["status"], b["market_id"], b.get("family_id"), b["name"], b.get("created_at"),
                   b.get("params"), bool((b.get("meta") or {}).get("demo"))] for b in bs])
    parts.append(db.q("SELECT id, name FROM byom_markets ORDER BY id"))
    parts.append(projections.SPONSORED_FITS_BILLED)
    return hashlib.sha1(json.dumps(parts, default=str, sort_keys=True).encode()).hexdigest()[:16]


def signature(now: float | None = None) -> str:
    now = now or time.time()
    try:
        f = _facts()
    except Exception as e:
        _log("signature", e)
        f = f"t{int(now // 60)}"
    return hashlib.sha1(f"{f}:{int(now // BUCKET_S)}".encode()).hexdigest()[:16]


_VIEW: dict[str, Any] = {}
_build_lock = threading.Lock()


def build(now: float | None = None) -> tuple[dict, bool]:
    """The payload now, each panel in its own try/except: (payload, every panel computed); every money sign joined to its amount (joined)."""
    now = now or time.time()
    bs = db.businesses()
    out: dict[str, Any] = {"computed_at": now, "title": WORDS["title"], "aria": WORDS["aria"],
                           "notes_label": WORDS["notes_label"]}
    ok = True
    for name, view, err in _parts():
        try:
            out[name] = joined(view(bs, now))
        except Exception as e:
            ok = False
            _log(name, e)
            out[name] = err(e)
    return out, ok


def view_all(now: float | None = None) -> dict:
    """GET /api/dashboard's payload: the cached one while the signature holds (a payload with a broken panel at most RETRY_S), else rebuilt — one build at a time, the others wait for it."""
    now = now or time.time()
    sig = signature(now)

    def fresh() -> dict | None:
        hit = _VIEW.get("entry")
        if hit and hit[0] == sig and (hit[2] or time.time() - hit[3] < RETRY_S):
            return hit[1]
        return None

    got = fresh()
    if got is not None:
        return got
    with _build_lock:
        got = fresh()
        if got is not None:
            return got
        payload, ok = build(now)
        payload = {"sig": sig, **payload}
        _VIEW["entry"] = (sig, payload, ok, time.time())
        return payload


@router.get("/api/dashboard")
def get_dashboard() -> dict:
    """Home's dashboard: money at work, the market map, prediction accuracy (the member's screen and their agents; nothing to write)."""
    return view_all()


_bg = {"running": False, "last": 0.0}
_bg_lock = threading.Lock()
_LAST: dict[str, Any] = {"sig": None}


def tick(now: float | None = None) -> None:
    """From ops.tick: the pass in the background at most every TICK_S (HCB_DASHBOARD=off: never — the tests)."""
    if not enabled():
        return
    now = now or time.time()
    with _bg_lock:
        if _bg["running"] or now - _bg["last"] < TICK_S:
            return
        _bg.update(running=True, last=now)
    threading.Thread(target=_pass_guarded, daemon=True, name="dashboard-pass").start()


def _pass_guarded() -> None:
    try:
        run_pass()
    except Exception as e:
        _log("pass", e)
    finally:
        _bg["running"] = False


def run_pass(now: float | None = None) -> dict:
    from . import ops
    now = now or time.time()
    out: dict[str, Any] = {"measured": None, "moved": False}
    if ops.work_allowed():
        try:
            row = marketmap.measure_pass(now)
            out["measured"] = row["business_id"] if row else None
        except Exception as e:
            _log("measure", e)
    t = time.time()
    sig = signature(t)
    first = _LAST["sig"] is None
    if sig != _LAST["sig"]:
        _LAST["sig"] = sig
        view_all(t)
        if not first:
            events.state(None, "dashboard")
            out["moved"] = True
        return out
    hit = _VIEW.get("entry")
    if hit and hit[0] == sig and not hit[2] and time.time() - hit[3] >= RETRY_S:
        before = _panels(hit[1])
        view_all(t)
        again = _VIEW.get("entry")
        if again is not hit and again and _panels(again[1]) != before:
            events.state(None, "dashboard")
            out["moved"] = True
    return out


def _panels(p: dict) -> str:
    """The three panels of a payload, to tell whether a rebuild changed what Home shows."""
    return json.dumps([p.get(k) for k in ("money", "map", "accuracy")], sort_keys=True, default=str)


def _shown(b: dict) -> bool:
    return b.get("status") != "archived" and not (b.get("meta") or {}).get("demo")


def screen(b: dict, now: float | None = None) -> dict | None:
    if not enabled() or not _shown(b):
        return None
    p = view_all(now)
    m, mp, ac = p["money"], p["map"], p["accuracy"]
    row = next((r for r in m.get("markets") or [] if b["id"] in (r.get("business_ids") or [])), None)
    return {"money": m.get("text") if m.get("state") == "error" else (row or {}).get("line"),
            "map": mp.get("text") if mp.get("state") == "error" else marketmap.screen_line(b, mp),
            "accuracy": ac.get("text") if ac.get("state") == "error" else accuracy.screen_line(b, ac),
            "computed_at": p.get("computed_at")}


def _finding(check: str, problem: str, evidence: str, b: dict | None = None) -> dict:
    return {"check": check, "business_id": b["id"] if b else None, "business": b["name"] if b else None,
            "problem": problem, "evidence": evidence}


def _m(v: Any) -> str:
    from . import ledger
    return ledger.money(v)


def _off(a: float | None, b: float | None) -> bool:
    return abs(float(a or 0.0) - float(b or 0.0)) > EPS + 1e-6 * max(abs(float(a or 0.0)), abs(float(b or 0.0)))


def mismatches(p: dict, now: float | None = None) -> list[dict]:
    from . import portfolio, shadow
    now = now or time.time()
    out: list[dict] = []
    for name in ("money", "map", "accuracy"):
        part = p.get(name) or {}
        if part.get("state") == "error":
            out.append(_finding("dashboard_part_failed", WORDS["part_failed"].format(title=part.get("title") or name),
                                part.get("text") or ""))
    bs = [b for b in db.businesses() if _shown(b)]
    byid = {b["id"]: b for b in bs}
    if (p.get("money") or {}).get("state") not in (None, "error"):
        tc = money.totals_check(bs, now)
        ids = list(byid)
        with_placed = {r["business_id"] for r in db.q(
            f"SELECT DISTINCT business_id FROM trades t WHERE business_id IN ({','.join('?' * len(ids))}) AND "
            f"{shadow.PLACED_TRADE_SQL}", ids)} if ids else set()
        for bid in sorted(with_placed):
            v = tc["by_business"].get(bid)
            if not v or not v["usd"]:
                continue
            s = portfolio.listing(byid[bid], limit=1)["summary"]
            tab_cap = float(s["capital_at_work"]) - v["closed_cost"]
            if _off(v["capital_at_work"], tab_cap):
                out.append(_finding("dashboard_capital_mismatch", WORDS["capital"],
                                    f"the dashboard counts {_m(v['capital_at_work'])} at work "
                                    f"(the placed lines' cost not closed yet); the Portfolios tab says "
                                    f"{_m(s['capital_at_work'])} at work − "
                                    f"{_m(v['closed_cost'])} of closed lines = "
                                    f"{_m(tab_cap)} — a live portfolio's capital is not the cost "
                                    "of its placed lines", byid[bid]))
            tab_earned = float(s["realized"]) + v["earned_cancelled"]
            if _off(v["earned"], tab_earned):
                out.append(_finding("dashboard_earned_mismatch", WORDS["earned"],
                                    f"the dashboard counts {_m(v['earned'])} earned; the "
                                    f"Portfolios tab's realized {_m(s['realized'])} + "
                                    f"{_m(v['earned_cancelled'])} of portfolios cancelled after "
                                    f"placing = {_m(tab_earned)}", byid[bid]))
        tot = (p["money"].get("totals") or {})
        if _off(tot.get("capital"), tc["capital_at_work"]) or _off(tot.get("earned"), tc["earned"]):
            out.append(_finding("dashboard_totals_stale", WORDS["shown"],
                                f"shown: {_m(tot.get('capital'))} at work, earned "
                                f"{_m(tot.get('earned'))}; the rows give "
                                f"{_m(tc['capital_at_work'])} and "
                                f"{_m(tc['earned'])}"))
    mp = p.get("map") or {}
    if mp.get("state") not in (None, "error"):
        at = float(p.get("computed_at") or now)
        drawn: set[str] = set()
        for g in mp.get("groups") or []:
            for t in g.get("tiles") or []:
                drawn |= set(t.get("business_ids") or [])
                m = db.q1("SELECT seq, ready_at, counts FROM menus WHERE id=?", (t.get("menu_id"),))
                keys = (db.jload(m["counts"], {}) or {}).get("keys") if m else None
                if not m or keys != t.get("options"):
                    out.append(_finding("dashboard_map_options", WORDS["options"],
                                        f"{g.get('label')} · {t.get('label')}: the tile shows {t.get('options')} "
                                        f"options from menu {t.get('menu_id')}, whose counts say {keys}",
                                        byid.get(t.get("business_id"))))
                if m and m["ready_at"] is not None and float(m["ready_at"]) < at - marketmap.WINDOW_S:
                    out.append(_finding("dashboard_map_window", WORDS["left_out"],
                                        f"{g.get('label')} · {t.get('label')} is drawn from Menu #{m['seq']}, built "
                                        f"{projections._ago_words(m['ready_at'], at)} (over 7 days)",
                                        byid.get(t.get("business_id"))))
        for x in mp.get("left_out") or []:
            ids = [i for i in x.get("business_ids") or [] if i in byid]
            news = [marketmap._newest_built(i) for i in ids]
            ready = max((float(m["ready_at"]) for m in news if m), default=None)
            old = ready is not None and ready < at - marketmap.WINDOW_S
            if (x.get("reason") == "old") != old:
                out.append(_finding("dashboard_map_window", WORDS["left_out"],
                                    f"{x.get('label')}: left out “{x.get('why')}” (reason {x.get('reason')}); its newest "
                                    f"built menu is from {projections._ago_words(ready, at) if ready else 'never'}",
                                    byid.get(ids[0]) if ids else None))
            drawn |= set(ids)
        for b in bs:
            if b["id"] not in drawn:
                out.append(_finding("dashboard_map_window", WORDS["left_out"],
                                    f"{b['name']} is neither drawn nor listed as left out", b))
    return out


def review(now: float | None = None, apply: bool = True) -> list[dict]:
    if not enabled():
        return []
    now = now or time.time()
    found = mismatches(view_all(now), now)
    if not found or not apply:
        return [{**f, "fix": WORDS["fix_none"], "applied": False} for f in found]
    _VIEW.clear()
    again = mismatches(view_all(now), now)
    still = {(f["check"], f["business_id"]) for f in again}
    return [{**f, "fix": WORDS["fix_none"], "applied": False} for f in again] + \
        [{**f, "fix": WORDS["fix_rebuilt"], "applied": True} for f in found if (f["check"], f["business_id"]) not in still]
