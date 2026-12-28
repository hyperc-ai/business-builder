from __future__ import annotations

import threading
import time
from typing import Any

from fastapi import APIRouter, HTTPException

from . import db, events

STEP_OF = {"confidence": 1, "match.min": 3, "refs": 4}
REF, REF_FIRST, REF_UNDO = "ladder:", "ladder-first:", "undo:"
BY = "the app"
CONSENT_VERSION = 1
NEEDS = ("confidence", "match_min", "refs", "size_rule")
ROW_STALE_S = 14 * 86400
REFIT_S = 120
LOW_DIRECTIONS = ("wait", "backfill", "features", "acquire", "pause", "regroup")
RISK_DIRECTIONS = {"match": "match.min", "reference": "refs"}

WORDS = {
    "q_title": "P34 selected nothing. Try one careful step for “{name}”?",
    "q_body": ("Why now: {why}.\n\nThe step: {what}. {evidence}\n\nWhat it costs: {cost}\n\n{said}\n\n"
               "“{keep}” changes nothing, and this step is not offered again. “{investigate}” starts your robot's "
               "search for the reason instead."),
    "q_first": "The first menu waits for your answer.",
    "q_notice": "“{name}”: P34 selected nothing. One careful step is ready for your answer (question #{tid}).",
    "opt_keep": "Keep as it is",
    "opt_investigate": "Let the robot investigate",
    "label.confidence": "Lower model confidence to {to}",
    "label.match.min": "Accept looser item matches: least match {to}",
    "label.refs": "Use the reference history {set}",
    "what.confidence": "model confidence goes from {frm} to {to}",
    "what.match.min": "the least item match goes from {frm} to {to}",
    "what.refs": "the reference history {set} is added to what P34 learns from",
    "ev.sweep": "P34's own sweep: {words}.",
    "ev.rows": "P34 would be sent {rows} outcomes instead of {now}.",
    "ev.floor": "P34 would be sent {rows} outcomes instead of {now}: enough for it to learn from.",
    "ev.ref": "The set fits this business: {verdict}.",
    "cost.reselect": "Nothing more: the next fit selects with it.",
    "cost.full_fit": "The next fit is a full one: P34 learns again from the larger history.",
    "cost.rebuild": "The tables are rebuilt and fitted again — about one Assemble run.",
    "no.sweep": "P34's sweep shows no pick at a lower model confidence that no fit has tried",
    "no.lower": "it is not lower than the value in force",
    "no.thin": "P34 did not say the history is too small",
    "no.zero": "the minimum is already none",
    "no.failed": "this step failed before, or the member declined it",
    "no.limit": "it is below what the member allows the app",
    "no.count": "what P34 would be sent could not be counted",
    "no.floor": "P34 would be sent too little",
    "no.gain": "it adds too little to what P34 is sent",
    "no.refs": "no reference set this business holds is unused and fits",
    "stepped": "P34 selected nothing ({why}) — the app took one careful step: {what}",
    "stepped_first": "The risk strategy was loosened one step ({what}). The first menu is assembled and fitted again.",
    "asked": "P34 selected nothing ({why}) — the member is asked about one careful step (question #{tid}): {what}",
    "trial": "P34 selected nothing ({why}) — an earlier careful step is still on trial: {trial}",
    "trial.question": "its question waits for the member",
    "trial.row": "it was tried on {n} of {of} menus",
    "trial.recent": "it was taken {n} menu{s} ago",
    "low": "P34 selected nothing ({why}) — the member chose low risk: nothing is loosened",
    "unjudged": ("P34 selected nothing ({why}) — the last careful step was never judged (the menus since closed "
                 "without a complete answer): no further step is taken"),
    "page_thread": ("P34 selected nothing ({why}) — a careful step is ready, and it is never taken inside a page's "
                    "request: not this time"),
    "refit_retry": "the risk strategy was loosened one step",
    "released": "The question about one careful step is decided. The first menu goes on.",
    "kept_first": "Kept as it is. The first menu goes on.",
    "moot_selected": "P34 selected again: this careful step is no longer needed",
    "moot_moved": "the business went back to {stage}: this careful step was for the menu it left",
    "moot_event": "the question about one careful step (#{tids}) is withdrawn — {why}",
    "undo_title": "A careful step did not help “{name}”. Undo it?",
    "undo_body": ("{what}. P34 answered {n} menus since and selected nothing.\n\n“{undo}” puts the setting back. "
                  "“{keep}” leaves it."),
    "undo_opt": "Undo",
    "undo_keep": "Keep",
    "undone": "a careful step did not help ({what}): the app put it back",
    "undo_failed": "the app could not undo a careful step that did not help ({why}): the member is asked",
    "hold_robot": ("the first portfolio after the app loosened the risk strategy by itself: the member pays it or "
                   "closes it — never pay, never commit"),
    "hold_note": ("The app loosened the risk strategy by itself before this menu, so portfolio #{tid} is the "
                  "member's to pay or to close: never pay it, never commit it."),
    "hold_notice": ("“{name}”: portfolio #{tid} is the first since the app loosened the risk strategy by itself "
                    "({what}). No robot pays it: pay it or close it yourself."),
    "hold_notice.grouping": ("“{name}”: portfolio #{tid} is the first since the items were grouped differently "
                             "({what}). No robot pays it: pay it or close it yourself."),
    "consent_needed": "consent: 1 — the member agrees that the app changes the strategy alone inside these limits",
    "limits_needed": "limits: “the app decides” needs {keys}",
    "limits_times": "limits.size_n: a number above 1 when limits.size_rule is “times”",
    "budget_agent": ("The member allows the app and their agents a portfolio budget of at most {cap} for “{name}” "
                     "(Risk tab): {who} may not set {new}."),
    "review_stale": "a careful step has waited {days} days for a menu to be judged on",
}
WORDS_UI = {
    "title": "Let the app decide",
    "intro": ("The app will loosen and tighten the risk strategy by itself, never past these limits. You are told "
              "about every change and can undo it. The first portfolio after each loosening waits for you."),
    "ok": "Agree and switch on",
    "cancel": "Cancel",
    "agree": "I agree that the app changes the risk strategy alone inside these limits.",
    "item.confidence": "Lowest model confidence",
    "item.confidence.help": "The app never asks P34 to be less sure than this. Lower means more picks, less sure.",
    "item.match_min": "Lowest item match",
    "item.match_min.help": "The app never counts outcomes of items less alike than this.",
    "item.refs": "May add reference history",
    "item.refs.help": "The app may switch on reference history this business already holds.",
    "item.size_rule": "Largest order size",
    "item.size_rule.help": "The app never sizes orders by a looser rule than this.",
    "item.size_n": "Times the smallest lot, at most",
    "item.size_n.help": "Only with “a few lots”: the most lots of one item.",
    "item.budget": "Largest portfolio budget",
    "item.budget.help": "The app and your agents never set a portfolio budget above this. Empty means no cap.",
    "size.min_lot": "The smallest lot",
    "size.times": "A few lots",
    "size.p34": "P34's quantity",
    "limit.confidence": "model confidence not below {v}",
    "limit.match_min": "item match not below {v}",
    "limit.refs.yes": "may add reference history",
    "limit.refs.no": "may not add reference history",
    "limit.size": "order size at most {v}",
    "limit.budget": "portfolio budget at most {v}",
}


def _risk() -> Any:
    from . import risk
    return risk


def _cal(key: str) -> Any:
    return _risk().CALIBRATION[key]


def _num(v: Any) -> float | None:
    return float(v) if isinstance(v, (int, float)) and not isinstance(v, bool) and v == v else None


def _g(v: Any) -> str:
    try:
        return f"{float(v):g}".replace("-", "−")
    except (TypeError, ValueError):
        return str(v)


def _err(bid: Any, what: str, e: Exception) -> None:
    try:
        events.emit("error", f"{what}: {type(e).__name__}: {e}"[:400], business_id=bid)
    except Exception:
        pass



GROUPING = "grouping"


def _grouping() -> Any:
    """grouping_relax while the line items' feature is on — None with HCB_LINE_ITEMS=off or before that module exists: the ladder then runs exactly as it did before it."""
    try:
        from . import line_items
        if not line_items.enabled():
            return None
        from . import grouping_relax
        return grouping_relax
    except Exception:
        return None


def _ladder_rows(bid: str, n: int = 40) -> list[dict]:
    from . import risk_journal
    return [r for r in risk_journal.rows(bid, limit=max(n, 40))
            if str(r.get("cause") or "").startswith(REF) and r.get("version_id") and r.get("lever") != GROUPING][:n]


def _open_question(bid: str) -> dict | None:
    return db.q1("SELECT id, COALESCE(ref,'') ref FROM tasks WHERE business_id=? AND list='question' AND category=? "
                 "AND status='open' AND (COALESCE(ref,'') LIKE ? OR COALESCE(ref,'') LIKE ?) ORDER BY id DESC LIMIT 1",
                 (bid, _risk().CATEGORY, REF + "%", REF_FIRST + "%"))


def _buy_open(bid: str, buy: dict) -> bool:
    return bool(db.q1("SELECT 1 FROM tasks WHERE business_id=? AND list='question' AND category=? AND status='open' "
                      "AND COALESCE(ref,'')=? LIMIT 1",
                      (bid, _risk().CATEGORY, f"buy:{buy.get('set_id')}@v{buy.get('version')}")))


def _menus_since(bid: str, at: Any) -> int:
    r = db.q1("SELECT COUNT(*) n FROM menus WHERE business_id=? AND created_at>?", (bid, float(at or 0))) or {}
    return int(r.get("n") or 0)


def trial(b: dict) -> str:
    bid = b["id"]
    if _open_question(bid):
        return WORDS["trial.question"]
    g = _grouping()
    if g is not None:
        on = g.on_trial(b)
        if on:
            return on
    if not b.get("risk_brief"):
        return ""
    rows = _ladder_rows(bid)
    need = max(1, int(_cal("ladder_trial_menus")))
    for r in rows:
        if not r.get("verdict") and int((r.get("followed") or {}).get("menus") or 0) < need \
                and _menus_since(bid, r.get("at")) < need:
            return WORDS["trial.row"].format(n=int((r.get("followed") or {}).get("menus") or 0), of=need)
    between = int(_cal("ladder_menus_between"))
    if rows and between > 0:
        n = _menus_since(bid, rows[0].get("at"))
        if n < between:
            return WORDS["trial.recent"].format(n=n, s="" if n == 1 else "s")
    return ""


def _unjudged(bid: str) -> bool:
    return any(not r.get("verdict") for r in _ladder_rows(bid))


def _investigating(bid: str) -> bool:
    from . import investigation, orchestrator
    if investigation.open_one(bid):
        return True
    return any(r.get("role") == investigation.ROLE for r in orchestrator.active_runs(bid, ("subtask",)))


def _handed_over(bid: str) -> set:
    from . import investigation
    risk = _risk()
    out = set()
    for r in db.q("SELECT * FROM risk_proposals WHERE business_id=? AND kind='ladder' AND status IN "
                  "('applying','answered') AND answer=? AND COALESCE(decided_at,0)>? ORDER BY id DESC LIMIT 40",
                  (bid, WORDS["opt_investigate"], time.time() - float(investigation.EVERY_S))):
        doc = (risk._proposal(r) or {}).get("doc") or {}
        if doc.get("lever"):
            to = doc.get("to")
            out.add((str(doc["lever"]), round(float(to), 4) if _num(to) is not None else repr(to)))
    return out


def sweep_step_open(b: dict) -> bool:
    try:
        risk = _risk()
        if not risk.enabled() or not (b or {}).get("id"):
            return False
        b = db.business(b["id"]) or b
        lv = risk.levers(b)
        if lv["mode"] == "low":
            return False
        return bool(_confidence(b, lv, _failed(b["id"]) | _handed_over(b["id"]))["ok"])
    except Exception as e:
        _err((b or {}).get("id"), "the risk ladder's first step could not be read", e)
        return False


def _fit(b: dict, f: dict | None) -> dict | None:
    if f:
        return f
    try:
        return db.q1("SELECT * FROM fits WHERE business_id=? AND engine='p34' AND status='done' ORDER BY "
                     "submitted_at DESC LIMIT 1", (b["id"],))
    except Exception:
        return None


def _plenty(b: dict, thin: dict | None) -> bool:
    from . import fit_evidence
    if thin:
        return False
    sweep = fit_evidence.last_sweep(b)
    if not sweep or any(int(p.get("n") or 0) > 0 for p in sweep.get("points") or []):
        return False
    sent = (_risk().preview(b) or {}).get("sent") or {}
    return int(sent.get("best_qty_rows") or 0) >= int(_cal("plentiful_rows")) \
        and int(sent.get("menus_with_outcomes") or 0) >= int(_cal("plentiful_menus"))



def _wait_s() -> float:
    if threading.current_thread().name.startswith("AnyIO worker"):
        return 0.0
    return float(_cal("check_timeout_s")) + 60


def _failed(bid: str) -> set:
    from . import risk_journal
    out = set()
    for r in risk_journal.failed(bid):
        to = r.get("to")
        out.add((str(r.get("lever")), round(float(to), 4) if _num(to) is not None else repr(to)))
    return out


def _was_failed(failed: set, lever: str, to: Any) -> bool:
    return (lever, round(float(to), 4) if _num(to) is not None else repr(to)) in failed


def _limits(lv: dict) -> dict | None:
    return lv["limits"] if lv.get("mode") == "auto" and isinstance(lv.get("limits"), dict) else None


def _by_member(lv: dict, lever: str) -> bool:
    return ((lv.get("set") or {}).get(lever) or {}).get("by_kind") == "member"


def _cand(n: int, lever: str, frm: Any, to: Any, change: dict, *, cost: str, ok: bool = False, why_not: str = "",
          evidence: str = "", preview: dict | None = None, check: str | None = None, ask: bool = False,
          buy: dict | None = None) -> dict:
    return {"step": n, "lever": lever, "from": frm, "to": to, "change": change, "evidence": evidence, "cost": cost,
            "preview": preview, "ok": bool(ok), "why_not": why_not, "check": check, "ask": bool(ask), "buy": buy}


def _confidence(b: dict, lv: dict, failed: set) -> dict:
    from . import fit_evidence
    risk = _risk()
    now = lv.get("confidence") if lv.get("confidence") is not None else risk.cc_own()
    low = fit_evidence.standing_lower(b)
    if not low:
        return _cand(1, "confidence", lv.get("confidence"), None, {}, cost="reselect", why_not=WORDS["no.sweep"])
    to = risk.norm_levers({"confidence": float(low["correction"])}, base=lv)[0]["confidence"]
    c = _cand(1, "confidence", lv.get("confidence"), to, {"confidence": to}, cost="reselect",
              evidence=WORDS["ev.sweep"].format(words=fit_evidence.standing_words(low)), ask=_by_member(lv, "confidence"))
    lim = _limits(lv)
    if to is None or float(to) >= float(now) - 1e-9:
        c["why_not"] = WORDS["no.lower"]
    elif _was_failed(failed, "confidence", to):
        c["why_not"] = WORDS["no.failed"]
    elif lim is not None and (_num(lim.get("confidence")) is None or float(to) < float(lim["confidence"]) - 1e-9):
        c["why_not"] = WORDS["no.limit"]
    else:
        c["ok"] = True
    return c


def _minimum(b: dict, lv: dict, failed: set, lever: str, thin: dict | None) -> dict:
    risk = _risk()
    n = STEP_OF[lever]
    now = float(risk._lever_value(lv, lever) or 0.0)
    c = _cand(n, lever, now, None, {}, cost="full_fit", ask=_by_member(lv, lever))
    if not thin:
        c["why_not"] = WORDS["no.thin"]
        return c
    if now <= 1e-9:
        c["why_not"] = WORDS["no.zero"]
        return c
    notch = float(_cal("notch_match"))
    lim = _limits(lv)
    floor = _num(lim.get("match_min")) if lim is not None else None
    values: list[float] = []
    why = WORDS["no.zero"]
    for k in range(1, int(_cal("notch_max")) + 1):
        to = risk._lever_value(risk.norm_levers(risk._change_of(lever, max(0.0, now - k * notch)), base=lv)[0], lever)
        to = float(to or 0.0)
        if to >= now - 1e-9 or to in values:
            continue
        if _was_failed(failed, lever, to):
            why = WORDS["no.failed"]
        elif lim is not None and (floor is None or to < floor - 1e-9):
            why = WORDS["no.limit"]
        else:
            values.append(to)
        if to <= 1e-9:
            break
    if not values:
        c["why_not"] = why
        return c
    records = [risk.norm_levers(risk._change_of(lever, v), base=lv)[0] for v in values]
    st = risk.check_start(b, [{"levers": lv}, *({"levers": r} for r in records)], purpose="ladder")
    job = risk.check_wait(b["id"], st["id"], _wait_s())
    pv_now = risk.checked(b, lv, st["id"]) if job["status"] == "done" else None
    if pv_now is None:
        c["why_not"] = WORDS["no.count"]
        return c
    rows_now = int((pv_now.get("sent") or {}).get("rows") or 0)
    why = WORDS["no.gain"]
    for v, rec in zip(values, records):
        pv = risk.checked(b, rec, st["id"])
        if pv is None:
            why = WORDS["no.count"]
            continue
        if pv.get("ok") is not True:
            why = WORDS["no.floor"]
            continue
        rows = int((pv.get("sent") or {}).get("rows") or 0)
        crossed = pv_now.get("ok") is not True
        if crossed or rows >= (1.0 + float(_cal("ladder_gain"))) * rows_now:
            c.update(to=v, change=risk._change_of(lever, v), preview=pv, check=st["id"], ok=True, why_not="",
                     evidence=WORDS["ev.floor" if crossed else "ev.rows"].format(rows=f"{rows:,}",
                                                                                now=f"{rows_now:,}"))
            return c
    c["why_not"] = why
    return c


def _references(b: dict, lv: dict, failed: set) -> list[dict]:
    """Step 4: a reference set the business holds, does not use and that fits (risk_reference.check: likely | partial) — else one to buy."""
    risk = _risk()
    part = risk._part("risk_reference")
    none = [_cand(4, "refs", None, None, {}, cost="full_fit", why_not=WORDS["no.refs"])]
    if part is None:
        return none
    lim = _limits(lv)
    if lim is not None and lim.get("refs") is not True:
        none[0]["why_not"] = WORDS["no.limit"]
        return none
    out: list[dict] = []
    try:
        for r in (part.installed(b) if hasattr(part, "installed") else None) or []:
            sid = f"{r['set_id']}@v{r['version']}" if r.get("set_id") and r.get("version") is not None else r.get("id")
            if not sid or (lv.get("refs") or {}).get(sid) is True:
                continue
            lever = f"refs.{sid}"
            set_id, _, ver = str(sid).partition("@v")
            chk = part.check(b, set_id, int(ver) if ver.isdigit() else None) if hasattr(part, "check") else {}
            verdict = (chk or {}).get("verdict")
            c = _cand(4, lever, False, True, {"refs": {sid: True}}, cost="full_fit", ask=_by_member(lv, lever),
                      evidence=WORDS["ev.ref"].format(verdict=verdict or "not checked"))
            if verdict not in ("likely", "partial"):
                c["why_not"] = WORDS["no.refs"]
            elif _was_failed(failed, lever, True):
                c["why_not"] = WORDS["no.failed"]
            else:
                new = risk.norm_levers(c["change"], base=lv)[0]
                st = risk.check_start(b, [{"levers": new}], purpose="ladder")
                job = risk.check_wait(b["id"], st["id"], _wait_s())
                pv = risk.checked(b, new, st["id"]) if job["status"] == "done" else None
                if pv is None or pv.get("ok") is not True:
                    c["why_not"] = WORDS["no.count" if pv is None else "no.floor"]
                else:
                    c.update(ok=True, preview=pv, check=st["id"])
            out.append(c)
        if not any(c["ok"] for c in out) and hasattr(part, "candidates") and hasattr(part, "ask_buy"):
            for r in part.candidates(b) or []:
                chk = r.get("check") if isinstance(r.get("check"), dict) else {}
                verdict = r.get("verdict") or chk.get("verdict")
                if verdict in ("likely", "partial") and r.get("set_id") and r.get("version") is not None \
                        and not _was_failed(failed, f"refs.{r['set_id']}@v{r['version']}", True):
                    out.append(_cand(4, f"refs.{r['set_id']}@v{r['version']}", None, True, {}, cost="full_fit",
                                     ok=True, buy={"set_id": r["set_id"], "version": r["version"]},
                                     evidence=WORDS["ev.ref"].format(verdict=verdict)))
                    break
    except Exception as e:
        _err(b.get("id"), "the ladder could not read the reference sets", e)
    return out or none


def candidates(b: dict, *, f: dict | None = None, thin: dict | None = None) -> list[dict]:
    from . import fit_evidence
    risk = _risk()
    b = db.business(b["id"]) or b
    lv = risk.levers(b)
    failed = _failed(b["id"]) | _handed_over(b["id"])
    f = _fit(b, f)
    thin = thin if thin is not None else (fit_evidence.thin(f) if f else None)
    out = [_confidence(b, lv, failed)]
    for lever in ("match.min",):
        if any(c["ok"] for c in out):
            out.append(_cand(STEP_OF[lever], lever, risk._lever_value(lv, lever), None, {}, cost="full_fit",
                             why_not="an earlier step is taken first"))
            continue
        out.append(_minimum(b, lv, failed, lever, thin))
    if any(c["ok"] for c in out):
        out.append(_cand(4, "refs", None, None, {}, cost="full_fit", why_not="an earlier step is taken first"))
    else:
        out += _references(b, lv, failed)
    return out



def _what(c: dict) -> str:
    key = "refs" if c["lever"].startswith("refs.") else c["lever"]
    risk = _risk()
    return WORDS[f"what.{key}"].format(frm=risk.value_words(c["lever"], c.get("from")),
                                       to=risk.value_words(c["lever"], c.get("to")),
                                       set=c["lever"][len("refs."):])


def _label(c: dict) -> str:
    key = "refs" if c["lever"].startswith("refs.") else c["lever"]
    return WORDS[f"label.{key}"].format(to=_risk().value_words(c["lever"], c.get("to")),
                                        set=c["lever"][len("refs."):])[:110]


def at_first(b: dict) -> bool:
    from . import menus
    return (b or {}).get("stage") in ("assemble", "fit") and not menus.operating(b)


def refit_ok(b: dict) -> bool:
    try:
        from . import business_change, orchestrator, risk_step
        bid = b["id"]
        return bool(at_first(b) and not business_change.active(bid) and not risk_step.fit_hold(b)
                    and not orchestrator.main_active(bid) and not orchestrator.deciding(bid))
    except Exception:
        return False


def _refit_first(b: dict, what: str) -> None:
    """A first menu after a step: assembled and fitted again shortly (the investigation's `selectivity` pattern) — never over a robot at work or the rebuild's own change (`refit_ok`)."""
    from . import orchestrator
    cur = db.business(b["id"]) or b
    released = False
    if cur.get("status") == "needs_user" and not orchestrator.open_main_question(cur["id"]):
        orchestrator.set_status(cur["id"], "running")
        cur = db.business(cur["id"]) or cur
        released = True
    if cur.get("status") != "running":
        return
    if not refit_ok(cur):
        if released and not at_first(cur) and not orchestrator.main_active(cur["id"]) \
                and not orchestrator.deciding(cur["id"]):
            orchestrator.start_stage(cur)
        return
    orchestrator.enter_waiting_data(cur, WORDS["stepped_first"].format(what=what), reason="waiting_data",
                                    retry=(time.time() + REFIT_S, WORDS["refit_retry"]))


def put_away(b: dict, why: str, *, first_only: bool = False) -> list[int]:
    try:
        risk = _risk()
        bid = b["id"]
        rows = [r for r in db.q(
            "SELECT id, COALESCE(ref,'') ref FROM tasks WHERE business_id=? AND list='question' AND category=? AND "
            "status='open' AND (COALESCE(ref,'') LIKE ? OR COALESCE(ref,'') LIKE ?) ORDER BY id",
            (bid, risk.CATEGORY, REF + "%", REF_FIRST + "%")) if not first_only or r["ref"].startswith(REF_FIRST)]
        if not rows:
            return []
        now = time.time()
        for r in rows:
            db.x("UPDATE tasks SET status='dismissed', updated_at=? WHERE id=? AND status='open'", (db.now(), r["id"]))
            db.x("UPDATE risk_proposals SET status='superseded', answer=?, decided_at=? WHERE task_id=? AND "
                 "status='asked'", (str(why)[:400], now, r["id"]))
        risk._q_sync(bid)
        events.emit("supervisor", WORDS["moot_event"].format(tids=", #".join(str(r["id"]) for r in rows), why=why),
                    business_id=bid)
        if any(r["ref"].startswith(REF_FIRST) for r in rows):
            from . import orchestrator
            cur = db.business(bid) or b
            if cur.get("status") == "needs_user" and not orchestrator.open_main_question(bid):
                orchestrator.set_status(bid, "running")
        events.state(bid, "tasks")
        events.state(bid, risk.SIGNAL)
        return [int(r["id"]) for r in rows]
    except Exception as e:
        _err((b or {}).get("id"), "a careful step's question could not be withdrawn", e)
        return []


def _low(b: dict, why: str) -> None:
    """Mode low: nothing is loosened; ONE test-trade question when one is due (test_trades.offer_for_risk)."""
    try:
        from . import test_trades
        events.emit("supervisor", WORDS["low"].format(why=why), business_id=b["id"])
        if hasattr(test_trades, "offer_for_risk"):
            test_trades.offer_for_risk(b)
    except Exception as e:
        _err(b.get("id"), "the test trade could not be offered", e)


def _ask(b: dict, c: dict, why: str, kind: str, f: dict | None, thin: dict | None, first: bool) -> int:
    risk = _risk()
    name = b.get("name") or b["id"]
    lever = "refs" if c["lever"].startswith("refs.") else c["lever"]
    what = _what(c)
    pv = c.get("preview") or {}
    body = WORDS["q_body"].format(why=why, what=what[:1].upper() + what[1:], evidence=c.get("evidence") or "",
                                  cost=WORDS[f"cost.{c['cost']}"], said=(pv.get("said") or "").strip(),
                                  keep=WORDS["opt_keep"], investigate=WORDS["opt_investigate"])
    body = "\n\n".join(p for p in body.split("\n\n") if p.strip()) + ("\n\n" + WORDS["q_first"] if first else "")
    title = WORDS["q_title"].format(name=name)
    options = [{"label": _label(c) + risk.RECOMMENDED, "action": "apply", "levers": c["change"],
                "cause": f"ladder:{c['step']}", "preview": c.get("preview")},
               {"label": WORDS["opt_keep"], "action": "keep"},
               {"label": WORDS["opt_investigate"], "action": "investigate"}]
    tid = risk.offer(b, kind="ladder", ref=(REF_FIRST if first else REF) + lever, title=title, body=body,
                     options=options, doc={"why": c.get("evidence") or what, "what": what, "first": bool(first),
                                           "lever": c["lever"], "to": c.get("to"),
                                           "inv": {"why": why, "kind": kind, "fit_id": (f or {}).get("id"),
                                                   "thin": thin if isinstance(thin, dict) else None}})
    events.emit("supervisor", WORDS["asked"].format(why=why, tid=tid, what=what), business_id=b["id"])
    try:
        db.notify(b["id"], "warn" if first else "info", WORDS["q_notice"].format(name=name, tid=tid), task_id=tid)
    except Exception:
        pass
    if first:
        from . import orchestrator
        cur = db.business(b["id"]) or b
        if cur.get("status") == "running":
            orchestrator.set_status(b["id"], "needs_user", f"waiting for your answer: {title}")
    return tid


def step(b: dict, why: str, *, kind: str = "", f: dict | None = None, thin: dict | None = None,
         first: bool = False) -> str:
    try:
        return _step(b, why, kind=kind, f=f, thin=thin, first=first)
    except Exception as e:
        _err((b or {}).get("id"), "the risk ladder could not take its step", e)
        return "none"


def _step(b: dict, why: str, *, kind: str, f: dict | None, thin: dict | None, first: bool) -> str:
    from . import fit_evidence
    risk = _risk()
    if not risk.enabled() or not (b or {}).get("id"):
        return "none"
    b = db.business(b["id"]) or b
    bid = b["id"]
    if b.get("status") == "archived":
        return "none"
    lv = risk.levers(b)
    g = _grouping()
    if lv["mode"] == "low":
        if g is not None:
            g.step(b, why, kind=kind, f=f, first=first, mode="low")
        _low(b, why)
        return "none"
    on = trial(b)
    if on:
        events.emit("supervisor", WORDS["trial"].format(why=why, trial=on), business_id=bid)
        return "trial"
    if g is not None:
        took = g.step(b, why, kind=kind, f=f, first=first, mode=lv["mode"])
        if took != "none":
            return took
    if _investigating(bid):
        return "none"
    if b.get("risk_brief") and _unjudged(bid):
        events.emit("supervisor", WORDS["unjudged"].format(why=why), business_id=bid)
        return "none"
    f = _fit(b, f)
    thin = thin if thin is not None else (fit_evidence.thin(f) if f else None)
    if _plenty(b, thin):
        return "none"
    for c in candidates(b, f=f, thin=thin):
        if not c["ok"]:
            continue
        if c.get("buy"):
            if _buy_open(bid, c["buy"]):
                continue
            part = risk._part("risk_reference")
            tid = part.ask_buy(b, c["buy"]["set_id"], c["buy"]["version"], by="ladder") if part is not None else None
            if tid:
                return "trial" if first else "asked"
            continue
        if lv["mode"] == "auto" and not c["ask"]:
            if _wait_s() <= 0:
                events.emit("supervisor", WORDS["page_thread"].format(why=why), business_id=bid)
                return "none"
            out = risk.store(db.business(bid) or b, c["change"], source="app", by=BY, cause=f"ladder:{c['step']}",
                             hold_first=True, evidence=c.get("evidence") or "", check=c.get("check"),
                             why=(why or "")[:900])
            if out.get("status") == "ok":
                what = _what(c)
                events.emit("supervisor", WORDS["stepped"].format(why=why, what=what), business_id=bid)
                if first:
                    _refit_first(b, what)
                return "stepped"
            if out.get("status") == "refused" and not out.get("journal") and not out.get("floor") \
                    and not out.get("retry"):
                pass
            else:
                continue
        _ask(db.business(bid) or b, c, why, kind, f, thin, first)
        return "asked"
    return "none"



def on_menu(b: dict, *, selected: bool, menu_id: Any = None, f: dict | None = None) -> None:
    try:
        risk = _risk()
        g = _grouping()
        if g is not None:
            g.on_menu(b, selected=selected)
        if selected:
            if (b or {}).get("risk_brief") and risk.brief(b).get("q"):
                put_away(db.business(b["id"]) or b, WORDS["moot_selected"])
            return
        if not risk.enabled() or not (b or {}).get("risk_brief"):
            return
        bid = b["id"]
        lv = risk.levers(db.business(bid) or b)
        due = [r for r in _ladder_rows(bid) if r.get("verdict") == "did_not_help" and r.get("direction") == "looser"
               and _holds(lv, r) and not _undo_handled(bid, r["id"])]
        if not due:
            return
        t = _workers.get(bid)
        if t is not None and t.is_alive():
            return
        t = threading.Thread(target=_undo_all, args=(bid, [r["id"] for r in due]), daemon=True,
                             name=f"risk-ladder-{bid}")
        _workers[bid] = t
        t.start()
    except Exception as e:
        _err((b or {}).get("id"), "the risk ladder could not judge its step", e)


_workers: dict[str, threading.Thread] = {}


def _holds(lv: dict, r: dict) -> bool:
    """The lever still holds the value this step set — else nothing of the step is left to undo (the member, a robot or a later step moved it): no undo is due, now or later."""
    return _risk()._lever_value(lv, r["lever"]) == r.get("to")


def _undo_handled(bid: str, jid: int) -> bool:
    """The undo of this row was made or offered already."""
    if db.q1("SELECT 1 FROM risk_journal WHERE business_id=? AND undo_of=? LIMIT 1", (bid, int(jid))):
        return True
    return bool(db.q1("SELECT 1 FROM risk_proposals WHERE business_id=? AND kind='undo' AND ref=? LIMIT 1",
                      (bid, f"{REF_UNDO}{int(jid)}")))


def _undo_all(bid: str, ids: list[int]) -> None:
    for jid in ids:
        try:
            _undo_one(bid, jid)
        except Exception as e:
            _err(bid, f"the undo of ladder step #{jid} failed", e)


def _undo_one(bid: str, jid: int) -> None:
    from . import risk_journal
    risk = _risk()
    b = db.business(bid)
    r = risk_journal.get(jid)
    if not b or not r or r.get("verdict") != "did_not_help" or _undo_handled(bid, jid):
        return
    lv = risk.levers(b)
    if not _holds(lv, r):
        return
    what = risk.change_words_of(r["lever"], r.get("frm"), r.get("to"))
    if lv["mode"] == "auto" and r.get("who_kind") == "app":
        why = ""
        try:
            new, errs = risk.norm_levers(risk._change_of(r["lever"], r.get("frm")), base=lv)
            chk = None
            if not errs and risk._is_evidence(r["lever"]):
                st = risk.check_start(b, [{"levers": new}], purpose="ladder")
                risk.check_wait(bid, st["id"], float(_cal("check_timeout_s")) + 60)
                chk = st["id"]
            out = risk.undo(db.business(bid) or b, jid, by=BY, source="app", check=chk)
            if out.get("status") in ("ok", "unchanged"):
                events.emit("supervisor", WORDS["undone"].format(what=what), business_id=bid)
                return
            why = out.get("why") or out.get("said") or ""
        except Exception as e:
            why = getattr(e, "words", "") or "; ".join(getattr(e, "errors", []) or []) or str(e) or type(e).__name__
        events.emit("supervisor", WORDS["undo_failed"].format(why=" ".join(str(why).split())[:200]), business_id=bid)
    n = int((r.get("followed") or {}).get("empty") or 0)
    risk.offer(db.business(bid) or b, kind="undo", ref=f"{REF_UNDO}{jid}",
               title=WORDS["undo_title"].format(name=b.get("name") or bid),
               body=WORDS["undo_body"].format(what=what[:1].upper() + what[1:], n=n, undo=WORDS["undo_opt"],
                                              keep=WORDS["undo_keep"]),
               options=[{"label": WORDS["undo_opt"] + risk.RECOMMENDED, "action": "undo", "journal_id": int(jid)},
                        {"label": WORDS["undo_keep"], "action": "keep"}],
               doc={"why": what, "journal_id": int(jid)})



def _first_goes_on(b: dict, proposal: dict) -> None:
    from . import investigation, menus, orchestrator
    bid = b["id"]
    cur = db.business(bid) or b
    if cur.get("status") == "needs_user" and not orchestrator.open_main_question(bid):
        orchestrator.set_status(bid, "running")
        cur = db.business(bid) or cur
        if cur.get("status") == "running" and not at_first(cur) and not orchestrator.main_active(bid) \
                and not orchestrator.deciding(bid):
            events.emit("supervisor", WORDS["released"], business_id=bid)
            orchestrator.start_stage(cur)
            return
    if cur.get("status") != "running" or not at_first(cur) or orchestrator.main_active(bid):
        return
    inv = (proposal.get("doc") or {}).get("inv") if isinstance((proposal.get("doc") or {}).get("inv"), dict) else {}
    events.emit("supervisor", WORDS["released"], business_id=bid)
    if investigation.start(cur, str(inv.get("why") or "P34 selected nothing"), kind=str(inv.get("kind") or "")):
        return
    f = db.q1("SELECT * FROM fits WHERE id=?", (inv.get("fit_id"),)) if inv.get("fit_id") else None
    f = f or _fit(cur, None) or {}
    orchestrator.first_menu_waits(db.business(bid) or cur, f, n=int((cur.get("meta") or {}).get("first_menu_empty")
                                                                   or 0), verdict=True)


def on_answer(b: dict, proposal: dict, option: dict, task: dict) -> bool:
    if (proposal or {}).get("kind") != "ladder":
        return True
    from . import investigation
    doc = proposal.get("doc") or {}
    first = str((task or {}).get("ref") or proposal.get("ref") or "").startswith(REF_FIRST)
    action = (option or {}).get("action")
    cur = db.business(b["id"]) or b
    if doc.get("lever") == GROUPING:
        if action in ("regroup", "regroup_undo"):
            from . import orchestrator
            if first and cur.get("status") == "needs_user" and not orchestrator.open_main_question(cur["id"]):
                _first_goes_on(cur, proposal)
            return True
        if action == "keep":
            g = _grouping()
            if g is not None:
                g.declined(cur, proposal, (task or {}).get("answered_by") or "")
    if first and not at_first(cur):
        _first_goes_on(cur, proposal)
        cur = db.business(b["id"]) or cur
        if action == "investigate" and cur.get("stage") == "monitor":
            inv = doc.get("inv") if isinstance(doc.get("inv"), dict) else {}
            investigation.start(cur, str(inv.get("why") or "P34 selected nothing"), kind=str(inv.get("kind") or ""))
        return True
    if action == "apply":
        if first:
            lever = str(doc.get("lever") or "")
            _refit_first(cur, str(doc.get("what") or "") or (_risk().lever_label(lever) if lever else ""))
        return True
    if first:
        _first_goes_on(cur, proposal)
        return True
    if action == "investigate":
        inv = doc.get("inv") if isinstance(doc.get("inv"), dict) else {}
        investigation.start(cur, str(inv.get("why") or "P34 selected nothing"), kind=str(inv.get("kind") or ""))
    return True


def on_answer_failed(b: dict, proposal: dict, option: dict, task: dict) -> None:
    if (proposal or {}).get("kind") == "ladder" \
            and str((task or {}).get("ref") or proposal.get("ref") or "").startswith(REF_FIRST):
        _first_goes_on(db.business(b["id"]) or b, proposal)


def task_closed(b: dict, proposal: dict, op: str, task: dict) -> None:
    if (proposal or {}).get("kind") != "ladder" or op not in ("done", "dismiss") \
            or (proposal or {}).get("status") != "asked":
        return
    if (proposal.get("doc") or {}).get("lever") == GROUPING:
        g = _grouping()
        if g is not None:
            g.declined(db.business(b["id"]) or b, proposal, "")
    if str((task or {}).get("ref") or proposal.get("ref") or "").startswith(REF_FIRST):
        _first_goes_on(db.business(b["id"]) or b, proposal)



def hold_first(b: dict) -> dict | None:
    """The newest applied loosening that still asks for the first portfolio after it to wait for the member (risk_journal.hold_first) — None without one."""
    try:
        from . import risk_journal
        if not (b or {}).get("risk_brief"):
            if not (b or {}).get("id") or _grouping() is None:
                return None
            r = db.q1("SELECT id FROM risk_journal WHERE business_id=? AND hold_first=1 AND lever=? ORDER BY id DESC "
                      "LIMIT 1", (b["id"], GROUPING))
            return risk_journal.get(r["id"]) if r else None
        r = db.q1("SELECT id FROM risk_journal WHERE business_id=? AND hold_first=1 AND (version_id IS NOT NULL OR "
                  "lever=?) ORDER BY id DESC LIMIT 1", (b["id"], GROUPING))
        return risk_journal.get(r["id"]) if r else None
    except Exception:
        return None


HOLD_LOOK = 40


def _member_decided(t: dict, meta: dict) -> bool:
    """The MEMBER paid or placed this portfolio, or closed it themselves — the only ways a hold ends."""
    from . import caller
    if t.get("status") in ("proposed", "cart_ready", "expired"):
        return False
    if t.get("committed_at") or meta.get("committed_by"):
        return meta.get("committed_by") != "robot"
    if meta.get("discarded_at") is not None or meta.get("discarded_by") is not None:
        return str(meta.get("discarded_by") or "") in ("member", caller.MEMBER)
    return False


def _held_undecided(bid: str, trade_id: int) -> dict | None:
    """The business's newest OTHER portfolio that carries a hold (`meta.risk_hold`) — when the member has neither paid nor closed it: {id, journal_id}."""
    for t in db.q("SELECT id, status, committed_at, meta FROM trades WHERE business_id=? AND id<>? AND meta LIKE "
                  "'%risk_hold%' ORDER BY id DESC LIMIT ?", (bid, int(trade_id), HOLD_LOOK)):
        meta = db.jload(t.get("meta"), {}) or {}
        h = meta.get("risk_hold") if isinstance(meta, dict) else None
        if not isinstance(h, dict) or not h:
            continue
        return None if _member_decided(t, meta) else {"id": int(t["id"]), "journal_id": h.get("journal_id")}
    return None


def stamp_hold(b: dict, trade_id: Any) -> bool:
    try:
        from . import risk_journal
        r = hold_first(b)
        if not (b or {}).get("risk_brief") and not r:
            g = _grouping()
            if g is None or not g.has_rows(b["id"]):
                return False
        t = db.q1("SELECT id, meta FROM trades WHERE id=? AND business_id=?", (int(trade_id), b["id"]))
        if not t:
            return False
        meta = db.jload(t.get("meta"), {}) or {}
        if meta.get("test"):
            return False
        prev = None
        if not r:
            prev = _held_undecided(b["id"], int(trade_id))
            r = risk_journal.get(int(prev["journal_id"])) if prev and prev.get("journal_id") else None
            if not r or r.get("business_id") != b["id"]:
                return False
        else:
            db.x("UPDATE risk_journal SET hold_first=0 WHERE business_id=? AND hold_first=1", (b["id"],))
        if not b.get("autopilot") or r.get("verdict") in ("undone", "superseded", "declined", "refused"):
            return False
        if isinstance(meta.get("risk_hold"), dict):
            return True
        mark = {"journal_id": int(r["id"]), "at": time.time(), **({"after": prev["id"]} if prev else {})}
        db.x("UPDATE trades SET meta=json_set(CASE WHEN json_valid(meta) THEN meta ELSE '{}' END, '$.risk_hold', "
             "json(?)) WHERE id=?", (db.jdump(mark), int(trade_id)))
        risk = _risk()
        what = risk.change_words_of(r["lever"], r.get("frm"), r.get("to"))
        grouped = r.get("lever") == GROUPING
        if grouped:
            what = str((r.get("preview") or {}).get("_what") or r.get("evidence") or what)
        events.emit("supervisor", f"portfolio #{int(trade_id)} waits for the member: the first since "
                                  + ("the items were grouped differently" if grouped else
                                     "the app loosened the risk strategy by itself") + f" ({what})"
                                  + (f" — portfolio #{prev['id']}, held before it, was neither paid nor closed by "
                                     "the member" if prev else ""), business_id=b["id"])
        try:
            db.notify(b["id"], "warn", WORDS["hold_notice.grouping" if grouped else "hold_notice"].format(
                name=b.get("name") or b["id"], tid=int(trade_id), what=what))
        except Exception:
            pass
        return True
    except Exception as e:
        _err((b or {}).get("id"), "the first portfolio after a risk step could not be held", e)
        return False


def held(t: dict | None) -> dict | None:
    """`trades.meta.risk_hold` of a portfolio (meta parsed or not) — None when it is not held."""
    meta = (t or {}).get("meta")
    if not isinstance(meta, dict):
        meta = db.jload(meta, {}) or {}
    h = meta.get("risk_hold")
    return h if isinstance(h, dict) and h else None


def payer_refusal(b: dict, t: dict | None) -> str:
    try:
        return WORDS["hold_robot"] if held(t) else ""
    except Exception:
        return ""



def limits_lines(lim: dict | None) -> list[str]:
    if not isinstance(lim, dict) or not lim:
        return []
    out = []
    for k in ("confidence", "match_min"):
        if _num(lim.get(k)) is not None:
            out.append(WORDS_UI[f"limit.{k}"].format(v=_g(lim[k])))
    if isinstance(lim.get("refs"), bool):
        out.append(WORDS_UI["limit.refs.yes" if lim["refs"] else "limit.refs.no"])
    if lim.get("size_rule"):
        v = _risk().WORDS_UI.get(f"value.size.{lim['size_rule']}") or WORDS_UI[f"size.{lim['size_rule']}"]
        if lim["size_rule"] == "times":
            v = _risk().WORDS_UI["value.size.times"].format(n=_g(lim["size_n"])) \
                if _num(lim.get("size_n")) is not None else WORDS_UI["size.times"].lower()
        out.append(WORDS_UI["limit.size"].format(v=v))
    if _num(lim.get("budget")) is not None:
        out.append(WORDS_UI["limit.budget"].format(v=f"{float(lim['budget']):,.2f}"))
    return out


def consent_view(b: dict) -> dict:
    risk = _risk()
    cur = risk.current(b["id"])
    lv = risk._levers(b, cur)
    lim = lv.get("limits") if isinstance(lv.get("limits"), dict) else {}
    m_step = risk._match_step()
    cc = lv.get("confidence") if lv.get("confidence") is not None else risk.cc_own()
    budget = None
    try:
        from . import sizing
        budget = sizing.budget_of(b)
    except Exception:
        budget = None
    size = lv.get("size") or {}

    def item(iid: str, kind: str, value: Any, **kw: Any) -> dict:
        return {"id": iid, "label": WORDS_UI[f"item.{iid}"], "help": WORDS_UI[f"item.{iid}.help"], "kind": kind,
                "value": value, "min": kw.get("min"), "max": kw.get("max"), "step": kw.get("step"),
                "options": kw.get("options")}
    items = [
        item("confidence", "number", lim.get("confidence", cc), min=-1, max=1, step=_cal("confidence_step")),
        item("match_min", "number", lim.get("match_min", lv["match"]["min"]), min=0, max=1, step=m_step),
        item("refs", "bool", bool(lim.get("refs", False))),
        item("size_rule", "choice", lim.get("size_rule", size.get("rule") or "p34"),
             options=[{"id": r, "label": WORDS_UI[f"size.{r}"]} for r in risk.SIZE_RULES]),
        item("size_n", "number", lim.get("size_n", size.get("n")), min=1, max=None, step=1),
        item("budget", "number", lim.get("budget", budget), min=0, max=None, step=1),
    ]
    return {"version": CONSENT_VERSION, "mode": lv["mode"], "items": items, "needs": list(NEEDS),
            "words": {k: WORDS_UI[k] for k in ("title", "intro", "ok", "cancel", "agree")},
            "put": {"path": f"businesses/{b['id']}/risk",
                    "body": {"levers": {"mode": "auto", "limits": {}}, "consent": 1, "base": int(cur["seq"])}}}


def limit_errors(limits: Any) -> list[str]:
    """What the limits of mode auto lack (every problem at once; the shape itself is risk.norm_levers')."""
    if not isinstance(limits, dict):
        return [WORDS["limits_needed"].format(keys=", ".join(NEEDS))]
    errs = []
    missing = [k for k in NEEDS if limits.get(k) is None]
    if missing:
        errs.append(WORDS["limits_needed"].format(keys=", ".join(missing)))
    if limits.get("size_rule") == "times" and not (_num(limits.get("size_n")) is not None and limits["size_n"] > 1):
        errs.append(WORDS["limits_times"])
    return errs


def check_consent(b: dict, body: Any, who: str) -> None:
    risk = _risk()
    levers = body.get("levers") if isinstance(body, dict) and isinstance(body.get("levers"), dict) else {}
    if levers.get("mode") != "auto" and "limits" not in levers:
        return
    if risk._kind_of(who) != "member":
        raise HTTPException(403, risk.WORDS["agent_mode"])
    lv = risk.levers(b)
    to_auto = levers.get("mode") == "auto" or (lv["mode"] == "auto" and levers.get("mode") is None)
    if not to_auto:
        return
    limits = levers["limits"] if "limits" in levers else lv.get("limits")
    errs: list[str] = []
    if isinstance(limits, dict):
        risk._limits_of(limits, errs)
    errs += limit_errors(limits)
    if body.get("consent") not in (1, True):
        errs.append(WORDS["consent_needed"])
    if errs:
        said, fields = risk.member_errors(errs)
        raise HTTPException(422, {"errors": said, "fields": fields})


def inside_limits(old: dict, new: dict, looser: list[str]) -> str:
    risk = _risk()
    lim = old.get("limits") if old.get("mode") == "auto" and isinstance(old.get("limits"), dict) else None
    if lim is None:
        return risk.WORDS["ask_first"]
    for lever in looser:
        if _by_member(old, lever):
            return risk.WORDS["member_lever"].format(lever=risk.lever_label(lever))
        v = risk._lever_value(new, lever)
        ok = False
        if lever == "confidence":
            floor = _num(lim.get("confidence"))
            ok = floor is not None and float(v if v is not None else risk.cc_own()) >= floor - 1e-9
        elif lever == "match.min":
            floor = _num(lim.get("match_min"))
            ok = floor is not None and float(v or 0.0) >= floor - 1e-9
        elif lever.startswith("refs."):
            ok = lim.get("refs") is True
        elif lever == "size.rule":
            cap = {"rule": lim.get("size_rule"), "n": lim.get("size_n")}
            ok = bool(lim.get("size_rule")) and not (v or {}).get("one_lot") \
                and risk._size_rank(v) <= risk._size_rank(cap)
        if not ok:
            return risk.WORDS["outside_limits"].format(lever=risk.lever_label(lever))
    return ""


def budget_cap(b: dict, who: str) -> float | None:
    """The largest portfolio budget `who` may set (the member's `limits.budget`) — None for the member, or with no risk record or no cap set."""
    try:
        risk = _risk()
        if risk._kind_of(who) == "member" or not (b or {}).get("risk_brief"):
            return None
        lim = risk.levers(b).get("limits")
        return _num(lim.get("budget")) if isinstance(lim, dict) else None
    except Exception:
        return None


def budget_refusal(b: dict, value: Any, who: str) -> str | None:
    try:
        cap = budget_cap(b, who)
        if cap is None:
            return None
        v = _num(value)
        if v is not None and v <= cap + 0.005:
            return None
        return WORDS["budget_agent"].format(cap=f"{cap:,.2f}", name=b.get("name") or b.get("id"), who=who,
                                            new="no budget" if v is None else f"{v:,.2f}")
    except Exception:
        return None



def facts(b: dict) -> dict:
    try:
        risk = _risk()
        from . import risk_journal
        lv = risk.levers(b)
        held_sets = sorted(risk._installed_refs(b))
        return {"enabled": bool(risk.enabled()), "mode": lv["mode"], "limits": _limits(lv),
                "confidence": lv.get("confidence"), "cc_own": risk.cc_own(),
                "match_min": float(lv["match"]["min"] or 0.0),
                "refs_off": [s for s in held_sets if (lv.get("refs") or {}).get(s) is not True],
                "failed": [[r["lever"], r.get("to")] for r in risk_journal.failed(b["id"])][:50],
                "member": sorted(k for k, e in (lv.get("set") or {}).items()
                                 if isinstance(e, dict) and e.get("by_kind") == "member")}
    except Exception:
        return {}


def direction_change(d: dict) -> tuple[str, Any, dict] | None:
    """(lever, value, the partial record) a report's risk direction stands for — None for any other direction."""
    kind = (d or {}).get("direction")
    risk = _risk()
    if kind == "match" and _num(d.get("match_min")) is not None:
        return "match.min", float(d["match_min"]), risk._change_of("match.min", float(d["match_min"]))
    if kind == "reference" and isinstance(d.get("reference_set"), str) and d["reference_set"]:
        return f"refs.{d['reference_set']}", True, {"refs": {d["reference_set"]: True}}
    return None


def check_directions(b: dict, doc: Any) -> dict:
    out: dict[str, dict] = {}
    try:
        risk = _risk()
        b = db.business(b["id"]) or b
        lv = risk.levers(b)
        specs = [doc] + [a for a in (doc.get("alternatives") or []) if isinstance(a, dict)] \
            if isinstance(doc, dict) else []
        wanted = []
        for d in specs:
            ch = direction_change(d)
            if ch is None:
                continue
            new, errs = risk.norm_levers(ch[2], base=lv)
            if errs:
                out[d["direction"]] = {"ok": False, "why": "; ".join(errs)[:200], "to": ch[1]}
                continue
            wanted.append((d["direction"], ch[1], new))
        if not wanted:
            return out
        st = risk.check_start(b, [{"levers": new} for _k, _v, new in wanted], purpose="investigation")
        job = risk.check_wait(b["id"], st["id"], float(_cal("propose_wait_s")))
        for kind, to, new in wanted:
            pv = risk.checked(b, new, st["id"]) if job["status"] == "done" else None
            if pv is None:
                out[kind] = {"ok": False, "why": risk.WORDS["not_counted"], "to": to}
            elif pv.get("ok") is not True:
                out[kind] = {"ok": False, "why": pv.get("warning") or pv.get("said") or WORDS["no.floor"], "to": to}
            else:
                out[kind] = {"ok": True, "why": pv.get("said") or "", "to": to, "check": st["id"]}
    except Exception as e:
        _err((b or {}).get("id"), "an investigation's risk direction could not be counted", e)
        for d in ([doc] + list(doc.get("alternatives") or [])) if isinstance(doc, dict) else []:
            if isinstance(d, dict) and d.get("direction") in RISK_DIRECTIONS and d["direction"] not in out:
                out[d["direction"]] = {"ok": False, "why": _risk().WORDS["not_counted"], "to": None}
    return out


def guard_errors(doc: Any, fx: dict | None, checks: dict | None = None) -> list[str]:
    errs: list[str] = []
    if not isinstance(doc, dict) or not isinstance(fx, dict) or not fx:
        return errs
    from . import investigation
    G = investigation.GUARDS
    specs = [("", doc)] + [(f"alternatives[{i}].", a) for i, a in enumerate(doc.get("alternatives") or [])
                           if isinstance(a, dict)]
    failed = {(str(lever), round(float(to), 4) if _num(to) is not None else repr(to))
              for lever, to in fx.get("failed") or []}
    lim = fx.get("limits") if isinstance(fx.get("limits"), dict) else None
    for where, d in specs:
        kind = d.get("direction")
        if fx.get("enabled") and fx.get("mode") == "low" and isinstance(kind, str) and kind not in LOW_DIRECTIONS:
            errs.append(G["risk_low"].format(where=where, kind=kind))
            continue
        if kind == "selectivity" and lim is not None and _num(d.get("selectivity")) is not None:
            floor = _num(lim.get("confidence"))
            if floor is None or float(d["selectivity"]) < floor - 1e-9:
                errs.append(G["risk_limit"].format(where=where, kind=kind, to=_g(d["selectivity"]),
                                                        limit=_g(floor) if floor is not None else "no value"))
            continue
        ch = direction_change(d)
        if ch is None:
            continue
        lever, to, _change = ch
        if kind == "reference":
            if d["reference_set"] not in (fx.get("refs_off") or []):
                errs.append(G["risk_ref"].format(where=where, set=d["reference_set"][:90]))
                continue
            if lim is not None and lim.get("refs") is not True:
                errs.append(G["risk_limit_refs"].format(where=where))
                continue
        else:
            now = float(fx.get("match_min") or 0.0)
            if float(to) >= now - 1e-9:
                errs.append(G["risk_same"].format(where=where, kind=kind, to=_g(to), now=_g(now)))
                continue
            floor = _num(lim.get("match_min")) if lim is not None else None
            if lim is not None and (floor is None or float(to) < floor - 1e-9):
                errs.append(G["risk_limit"].format(where=where, kind=kind, to=_g(to),
                                                        limit=_g(floor) if floor is not None else "no value"))
                continue
        if (lever, round(float(to), 4) if _num(to) is not None else repr(to)) in failed:
            errs.append(G["risk_failed"].format(where=where, kind=kind, to=_g(to) if _num(to) is not None
                                                     else d.get("reference_set")))
            continue
        chk = (checks or {}).get(kind) if checks is not None else None
        if checks is not None and not (chk or {}).get("ok"):
            errs.append(G["risk_infeasible"].format(
                where=where, kind=kind, to=_g(to) if _num(to) is not None else d.get("reference_set"),
                why=" ".join(str((chk or {}).get("why") or _risk().WORDS["not_counted"]).split())[:240]))
    return errs


def option_help(task: dict) -> list | None:
    try:
        from . import investigation
        risk = _risk()
        inv = investigation._row(db.q1("SELECT * FROM investigations WHERE task_id=?", ((task or {}).get("id"),)))
        if not inv:
            return None
        by = {" ".join(str(o.get("label") or "").split()): o for o in inv.get("options") or []}
        opts = task.get("options") if isinstance(task.get("options"), list) else db.jload(task.get("options"), [])
        out = [risk.HELP.get(f"direction.{(by.get(' '.join(str(o).split())) or {}).get('direction')}")
               for o in opts or []]
        return [dict(h) if h else None for h in out] if any(out) else None
    except Exception:
        return None



def review(b: dict, now: float, apply: bool) -> list[dict]:
    out: list[dict] = []
    if not (b or {}).get("risk_brief"):
        return out
    bid = b["id"]
    lv = None
    for r in _ladder_rows(bid):
        f = r.get("followed") or {}
        if not r.get("verdict") and not int(f.get("menus") or 0) and now - float(r.get("at") or now) > ROW_STALE_S:
            out.append({"check": "risk_ladder_stale", "problem": WORDS["review_stale"].format(
                days=int((now - float(r["at"])) // 86400)), "evidence": f"journal row {r['id']}: "
                f"{_risk().change_words_of(r['lever'], r.get('frm'), r.get('to'))}",
                "fix": "report only: the step is judged on the next menus P34 answers", "applied": False})
        elif r.get("verdict") == "did_not_help" and r.get("direction") == "looser" and _risk().enabled() \
                and not _undo_handled(bid, r["id"]) and now - float(r.get("verdict_at") or now) > 600:
            lv = lv if lv is not None else _risk().levers(db.business(bid) or b)
            if not _holds(lv, r):
                continue
            if apply:
                on_menu(db.business(bid) or b, selected=False)
            out.append({"check": "risk_ladder_undo_lost", "problem": "a careful step did not help and its undo was "
                        "neither made nor offered", "evidence": f"journal row {r['id']}",
                        "fix": "the undo is made (mode auto) or offered now", "applied": bool(apply)})
    return out


router = APIRouter()


@router.get("/api/businesses/{bid}/risk/autopilot")
def get_autopilot(bid: str):
    b = db.business(bid)
    if not b:
        raise HTTPException(404, "unknown business")
    return consent_view(b)
