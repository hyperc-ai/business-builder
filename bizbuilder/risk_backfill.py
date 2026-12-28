from __future__ import annotations

import time
from typing import Any

from fastapi import APIRouter, HTTPException, Request

from . import db, events

BY = "the app (back-fill)"
SWITCH = "risk_backfill"
SCOPE = "risk_backfill_scope"
PER_DAY = "risk_backfill_per_day"
STATE = "risk_backfill_state"
SETTINGS = (SWITCH, SCOPE, PER_DAY)
SWITCHES = ("on", "off")
SCOPES = ("outcomes", "all")
PER_DAY_MAX = 10
DAY_S = 86400
TICK_S = 60
LOST_S = 86400
MEMBER_CATEGORIES = ("subtask", "vault", "browser_session", "browser_handoff", "robot_stuck",
                     "robot_model", "registration", "execution", "write_off", "fit_submission")
WAIT_BLOCKERS = ("immature",)
_state: dict[str, Any] = {"tick": 0.0, "error": 0.0, "plan": None, "plan_at": 0.0}

WORDS = {
    "started": ("“{name}” has waited for outcomes {days}: the robot looks for other ways to know what its deals "
                "earned and proposes how much risk to take. The app started this by itself; the runs use your robot "
                "credits. You switch this off in Settings, under Robots and spending limits."),
    "started_t2": ("P34 selected nothing on the first menu of “{name}” {days}: the robot looks for other ways to "
                   "know what its deals earned and proposes how much risk to take. The app started this by itself; "
                   "the runs use your robot credits. You switch this off in Settings, under Robots and spending "
                   "limits."),
    "line_queue": "The app will assess this business by itself: place {n} in line.",
    "line_listed": "The app does not assess this business by itself. {reason}",
    "queue_t1": "It has waited for outcomes {days}.",
    "queue_t2": "P34 selected nothing on its first menu {days}.",
    "flight": "The robot is assessing it now.",
    "stalled": "Its assessment did not end. The app checks it within a day.",
    "paused": "It is paused or switched off. The app assesses nothing while it is.",
    "run_off": "RUN is off for this business. The app assesses nothing by itself while it is.",
    "question": "It waits for your answer to “{title}”. That question is yours.",
    "member_question": "Its open question “{title}” needs you. The app assesses nothing before it is answered.",
    "budget": "Robots wait for the budget.",
    "change": "Business change #{seq} is on its way.",
    "robot": "A robot is at work on it.",
    "not_waiting": "No robot works on it and it is not waiting. The app restarts it first.",
    "windows": "It waits for its outcome windows to pass.",
    "method": "Its labelling rule is being repaired first.",
    "tier2_off": ("P34 selected nothing on its first menu. The app assesses such businesses only when you allow it "
                  "in Settings."),
    "investigation": "The investigation of its first menu is still open.",
    "fit": "A fit of its menu is at P34 or about to be sent.",
    "menu": "Its menu is past its assembly.",
    "waits_off": "The app's own assessments are switched off.",
    "waits_quiet": "The app starts none in the first {min} minutes after it started.",
    "waits_flight": "One assessment is at work. The next starts when it ends.",
    "waits_cap": "{n} of {cap} were started in the last 24 hours. The next starts when one of them is a day old.",
    "waits_slot": "No robot slot is free.",
    "waits_paced": "Robots are paced or wait for the budget.",
    "waits_none": "No business is in line.",
    "done_rebuild": "The robot proposed a strategy and the outcomes are being built with it.",
    "done_applied": "The robot's proposal was applied. Nothing needs to be rebuilt.",
    "done_asked": "The robot asked you how much risk the business may take.",
    "done_answered": "You answered the robot's question.",
    "done_none": "No other way to know the outcomes was found.",
    "done_spent": "The robot's runs were used up with no proposal.",
    "done_failed": "The assessment failed. The business waits as before.",
    "done_stopped": "The assessment could not go on. The business stands as before.",
    "done_moved": "The business moved on before the assessment ended.",
    "days": "{n} day{s}",
    "days_0": "since today",
    "set_label": "Let the app assess the risk strategy of businesses that wait for outcomes",
    "set_tip": ("On: when a business has waited for outcomes, the robot looks for other ways to know what its deals "
                "earned and proposes how much risk to take. Off: only your own “Assess now” starts it."),
    "set_hint": ("The runs use your robot credits. One business at a time, {cap} a day at most; an assessment uses "
                 "{runs} runs at most."),
    "set_all_label": "Also first menus where P34 selected nothing",
    "set_all_tip": "On: the app also assesses a business that has outcomes when P34 selected nothing on its first menu.",
    "set_cap_label": "Assessments the app starts a day",
    "set_cap_hint": "0 to {max}; 0 starts none",
    "set_cap_tip": "How many businesses the app assesses by itself in 24 hours.",
    "off_feature": "Risk assessment is switched off on this install: this setting does nothing now.",
    "error": "The plan could not be made. Try again in a minute.",
    "agent_on": "Only the member switches the app's own risk assessments on (Settings): {who} may switch them off.",
    "review_off": ("The app asked for an assessment of the risk strategy and its own assessments are switched off "
                   "since"),
    "agent_scope": "Only the member widens which businesses the app assesses by itself: {who} may narrow it.",
    "agent_cap": "Only the member raises how many assessments the app starts a day: {who} may lower it.",
    "bad_switch": "risk_backfill must be \"on\" or \"off\"",
    "bad_scope": "risk_backfill_scope must be \"outcomes\" or \"all\"",
    "bad_cap": "risk_backfill_per_day must be a whole number from 0 to {max}",
    "review_lost": "The app asked for an assessment of the risk strategy over a day ago and nothing came of it",
}


def _risk():
    from . import risk
    return risk


def _step():
    from . import risk_step
    return risk_step



def switch() -> str:
    v = db.get_setting(SWITCH, "on")
    return v if v in SWITCHES else "on"


def switched_on() -> bool:
    """The feature on (HCB_RISK) and the back-fill's own switch on."""
    try:
        return bool(_risk().enabled()) and switch() == "on"
    except Exception:
        return False


def scope() -> str:
    v = db.get_setting(SCOPE, "outcomes")
    return v if v in SCOPES else "outcomes"


def per_day() -> int:
    try:
        default = int(_risk().CALIBRATION["backfill_per_day"])
    except Exception:
        default = 0
    v = db.get_setting(PER_DAY, None)
    if isinstance(v, bool) or not isinstance(v, (int, float)):
        return default
    return max(0, min(PER_DAY_MAX, int(v)))


def settings_view() -> dict:
    """GET /api/settings: the three settings as they apply — {} with the feature off (HCB_RISK=off: the settings surface stays as it was)."""
    try:
        if not _risk().enabled():
            return {}
    except Exception:
        return {}
    return {SWITCH: switch(), SCOPE: scope(), PER_DAY: per_day()}


def settings_words() -> dict | None:
    """Settings → Robots and spending limits: the words of the back-fill's controls (None with the feature off: no control is drawn)."""
    try:
        if not _risk().enabled():
            return None
        return {"label": WORDS["set_label"], "tip": WORDS["set_tip"],
                "hint": WORDS["set_hint"].format(cap=per_day(), runs=int(_risk().CALIBRATION["backfill_runs_max"])),
                "all_label": WORDS["set_all_label"], "all_tip": WORDS["set_all_tip"],
                "cap_label": WORDS["set_cap_label"], "cap_hint": WORDS["set_cap_hint"].format(max=PER_DAY_MAX),
                "cap_tip": WORDS["set_cap_tip"]}
    except Exception:
        return None


def check_setting(key: str, value: Any, who: dict) -> Any:
    """POST /api/settings: the value to store, or an HTTPException with the words."""
    agent, label = bool(who.get("agent")), who.get("label") or "an agent"
    if not _risk().enabled():
        raise HTTPException(422, WORDS["off_feature"])
    forget()
    if key == SWITCH:
        if value not in SWITCHES:
            raise HTTPException(422, WORDS["bad_switch"])
        if agent and value == "on" and switch() != "on":
            raise HTTPException(403, WORDS["agent_on"].format(who=label))
        return value
    if key == SCOPE:
        if value not in SCOPES:
            raise HTTPException(422, WORDS["bad_scope"])
        if agent and value == "all" and scope() != "all":
            raise HTTPException(403, WORDS["agent_scope"].format(who=label))
        return value
    if key == PER_DAY:
        bad = WORDS["bad_cap"].format(max=PER_DAY_MAX)
        if isinstance(value, bool) or not isinstance(value, (int, float)) or value != int(value) \
                or not 0 <= value <= PER_DAY_MAX:
            raise HTTPException(422, bad)
        if agent and int(value) > per_day():
            raise HTTPException(403, WORDS["agent_cap"].format(who=label))
        return int(value)
    return value



def _ledger() -> dict:
    v = db.get_setting(STATE, None)
    v = v if isinstance(v, dict) else {}
    starts = [float(x) for x in v.get("starts") or [] if isinstance(x, (int, float)) and not isinstance(x, bool)]
    return {"starts": starts, "retried": [str(x) for x in v.get("retried") or []][-200:]}


def _ledger_add(now: float) -> None:
    led = _ledger()
    led["starts"] = sorted([t for t in led["starts"] if now - t < DAY_S] + [float(now)])[-50:]
    db.set_setting(STATE, led)


def _started_24h(rows: list[dict], now: float) -> int:
    seen = {round(t, 1) for t in _ledger()["starts"] if now - t < DAY_S}
    for b in rows:
        a = (b.get("meta") or {}).get("risk_assess")
        if not isinstance(a, dict) or a.get("by") != BY:
            continue
        at = float((a.get("backfill") or {}).get("started_at") or a.get("at") or 0)
        if at and now - at < DAY_S:
            seen.add(round(at, 1))
    return len(seen)



def _days(n: Any, t2: bool = False) -> str:
    n = max(0, int(n or 0))
    if not n:
        return WORDS["days_0"]
    return ("for " if t2 else "") + WORDS["days"].format(n=n, s="" if n == 1 else "s")


def waited_since(b: dict) -> float:
    from . import prompts
    meta = b.get("meta") or {}
    stage = b.get("stage")
    order = {s: i for i, s in enumerate(prompts.STAGES)}
    hist = [s for s in meta.get("stage_history") or [] if isinstance(s, dict)]
    here = order.get(stage, 0)
    earlier = max([float(s.get("at") or 0) for s in hist if order.get(s.get("to"), here) < here] or [0.0])
    cands = [float(s.get("at") or 0) for s in hist if s.get("to") == stage and float(s.get("at") or 0) >= earlier]
    return min(cands) if cands else float(b.get("created_at") or 0)


def _member_question(bid: str) -> dict | None:
    marks = ",".join("?" for _ in MEMBER_CATEGORIES)
    return db.q1(f"SELECT id, title, category FROM tasks WHERE business_id=? AND list='question' AND status='open' "
                 f"AND COALESCE(category,'') IN ({marks}) ORDER BY id DESC LIMIT 1", (bid, *MEMBER_CATEGORIES))


def _out(state: str, key: str = "", reason: str = "", **kw: Any) -> dict:
    return {"state": state, "key": key, "reason": reason, **kw}


def classify(b: dict, now: float | None = None) -> dict:
    """Where one business stands for the back-fill: {state: skip | done | flight | listed | queue, key, reason (member words), waited_days, tier}."""
    now = now or time.time()
    if not switched_on():
        return _out("skip", "off")
    from . import business_change, flags, menus, orchestrator, prompts
    rs = _step()
    bid = b["id"]
    meta = b.get("meta") or {}
    st = b.get("status")
    if not b.get("started") or st == "archived":
        return _out("skip", "not_started")
    a = meta.get("risk_assess") if isinstance(meta.get("risk_assess"), dict) else {}
    mark = a.get("backfill") if isinstance(a.get("backfill"), dict) else None
    if a.get("by") == BY:
        if a.get("done"):
            return _out("done", str((a.get("done") or {}).get("outcome") or "none"))
        if not mark:
            return _out("skip", "asked")
        age = now - float(mark.get("started_at") or 0)
        if st == "paused" or not flags.data_on(b):
            return _out("listed", "paused", WORDS["paused"])
        if st in ("needs_user", "escalated"):
            q = orchestrator.waited_question(bid) or {}
            return _out("listed", "question", WORDS["question"].format(
                title=rs._clip(q.get("title") or b.get("status_reason") or "its question", 120)))
        if age < float(_risk().CALIBRATION["backfill_flight_max_s"]):
            return _out("flight", "flight", WORDS["flight"])
        return _out("listed", "stalled", WORDS["stalled"])
    o = rs.outcomes_state(b) if rs.unjudged(b) else None
    owed = bool(o) and (o["below"] or o["labelled"] is None)
    if (b.get("risk_brief") or "") and not owed or a:
        return _out("skip", "assessed")
    if menus.operating(b) or b.get("stage") not in ("collect", rs.FIRST):
        return _out("skip", "stage")
    if not owed and db.q1("SELECT 1 FROM risk_proposals WHERE business_id=? AND kind='setup' LIMIT 1", (bid,)):
        return _out("skip", "proposed")
    o = o or rs.outcomes_state(b)
    refused = owed or bool(meta.get(rs.ADMIT_KEY)) and bool(rs.refusal(b))
    if not o["report"] and not refused:
        return _out("skip", "no_report")
    wr = meta.get("waiting_reason")
    source = o["blocker"] == "source" or refused
    low = o["below"] and o["blocker"] is None
    empty = b.get("stage") == rs.FIRST and wr == prompts.FIRST_MENU_WAIT and int(meta.get("first_menu_empty") or 0) >= 1
    low = low or o["blocker"] == "coverage"
    if (o["blocker"] in WAIT_BLOCKERS or o["blocker"] == "method") and not refused:
        if st != "waiting_data":
            return _out("skip", "outcomes")
        return _out("listed", "windows" if o["blocker"] in WAIT_BLOCKERS else "method",
                    WORDS["windows" if o["blocker"] in WAIT_BLOCKERS else "method"])
    if not (source or low or empty):
        return _out("skip", "outcomes")
    days = int(max(0.0, now - waited_since(b)) // DAY_S)
    if st == "paused" or not flags.data_on(b):
        return _out("listed", "paused", WORDS["paused"])
    if not flags.run_on(b):
        return _out("listed", "run_off", WORDS["run_off"])
    if st in ("needs_user", "escalated"):
        q = orchestrator.waited_question(bid) or {}
        return _out("listed", "question", WORDS["question"].format(
            title=rs._clip(q.get("title") or b.get("status_reason") or "its question", 120)))
    q = _member_question(bid)
    if q:
        return _out("listed", "member_question", WORDS["member_question"].format(title=rs._clip(q.get("title"), 120)))
    if st in ("limited", "budget", "resources"):
        return _out("listed", "budget", WORDS["budget"])
    c = business_change.active(bid)
    if c:
        return _out("listed", "change", WORDS["change"].format(seq=c.get("seq")))
    if orchestrator.deciding(bid) or any((r.get("role") or "") not in rs.SIDE_OK_ROLES or r.get("kind") == "main"
                                         for r in orchestrator.active_runs(bid)):
        return _out("listed", "robot", WORDS["robot"])
    if st != "waiting_data":
        return _out("listed", "not_waiting", WORDS["not_waiting"])
    tier = 0
    if (source or low) and wr in (None, *rs.WAIT_REASONS, prompts.FIRST_MENU_WAIT):
        tier = 1
    elif empty and not (source or low):
        from . import investigation
        if investigation.open_one(bid):
            return _out("listed", "investigation", WORDS["investigation"])
        if scope() != "all":
            return _out("listed", "tier2_off", WORDS["tier2_off"])
        tier = 2
    if not tier:
        return _out("skip", "outcomes")
    key, fields = rs._place_reason(b)
    if key:
        words = WORDS[key] if key in ("fit", "menu", "robot", "run_off") else rs.reason_words(key, fields)
        return _out("listed", key, words)
    return _out("queue", f"t{tier}", WORDS[f"queue_t{tier}"].format(days=_days(days, tier == 2)), waited_days=days, tier=tier)



def _runs_of(bid: str, since: float) -> tuple[int, float]:
    r = db.q1("SELECT COUNT(*) n, COALESCE(SUM(cost_usd), 0) c FROM runs WHERE business_id=? AND kind='main' AND "
              "created_at>=? AND meta LIKE '%\"risk_step\"%'", (bid, float(since) - 1)) or {}
    return int(r.get("n") or 0), round(float(r.get("c") or 0), 4)


def _why_not_now(rows: list[dict], now: float, flight: dict | None, started: int, cap: int) -> tuple[str, float | None]:
    from . import codex_runner, ops, orchestrator, pacing, ram, safety, schedule
    quiet = float(_risk().CALIBRATION["backfill_quiet_s"])
    since = now - float(schedule.STARTED_AT)
    if since < quiet:
        return WORDS["waits_quiet"].format(min=int(round(quiet / 60))), float(schedule.STARTED_AT) + quiet
    if flight:
        return WORDS["waits_flight"], None
    if started >= cap:
        return WORDS["waits_cap"].format(n=started, cap=cap), None
    if not safety.setting("robots_enabled") or (db.get_setting("budget_state", {}) or {}).get("paused") \
            or pacing.paced_now(now):
        return WORDS["waits_paced"], None
    if not ops.work_allowed() or ram.robot_start_hold()[0] \
            or orchestrator.SlotUse(codex_runner.running()).regular_free() <= 0 \
            or db.q1("SELECT 1 FROM runs WHERE status='queued' LIMIT 1"):
        return WORDS["waits_slot"], None
    return "", None


def plan(now: float | None = None, *, why: bool = True) -> dict:
    now = now or time.time()
    cap = per_day()
    out: dict[str, Any] = {"on": switched_on(), "switch": switch(), "scope": scope(), "per_day": cap,
                           "started_24h": 0, "quiet_until": None, "waits": "", "flight": None, "queue": [],
                           "listed": [], "done": []}
    if not out["on"]:
        out["waits"] = WORDS["waits_off"]
        return out
    rows = db.businesses()
    out["started_24h"] = _started_24h(rows, now)
    queue: list[tuple] = []
    for b in rows:
        try:
            c = classify(b, now)
        except Exception as e:
            _say_error(f"the back-fill could not read a business: {type(e).__name__}: {e}", b.get("id"))
            continue
        base = {"id": b["id"], "name": b.get("name") or b["id"], "stage": b.get("stage")}
        a = (b.get("meta") or {}).get("risk_assess") or {}
        if c["state"] == "queue":
            queue.append((-int(c["waited_days"]), float(b.get("created_at") or 0), base, c))
        elif c["state"] == "listed":
            out["listed"].append({**base, "status": b.get("status"), "reason": c["reason"]})
        elif c["state"] == "flight" and out["flight"] is None:
            out["flight"] = {**base, "phase": a.get("phase") or "strategy", "run_id": a.get("run_id"),
                             "since": (a.get("backfill") or {}).get("started_at")}
        elif c["state"] == "flight":
            out["listed"].append({**base, "status": b.get("status"), "reason": WORDS["flight"]})
        elif c["state"] == "done":
            done = a.get("done") or {}
            n, cost = _runs_of(b["id"], float(a.get("at") or 0))
            out["done"].append({**base, "at": done.get("at"), "outcome": c["key"],
                                "said": str(done.get("said") or WORDS.get(f"done_{c['key']}") or WORDS["done_none"]),
                                "runs": n, "credits": cost})
    queue.sort(key=lambda x: (x[0], x[1]))
    out["queue"] = [{"place": i + 1, **base, "waited_days": c["waited_days"], "tier": c["tier"], "reason": c["reason"]}
                    for i, (_d, _c, base, c) in enumerate(queue)]
    out["done"].sort(key=lambda d: -(float(d.get("at") or 0)))
    if not why:
        return out
    out["waits"], out["quiet_until"] = _why_not_now(rows, now, out["flight"], out["started_24h"], cap)
    if not out["waits"] and not out["queue"]:
        out["waits"] = WORDS["waits_none"]
    return out


def _cached_plan(now: float | None = None) -> dict:
    """The queue and the listed for `line` (a page's request thread): the tick's own plan while it is fresh, else the classification alone — never the reading of why nothing starts now."""
    now = now or time.time()
    if _state["plan"] is None or now - float(_state["plan_at"]) >= TICK_S:
        _state["plan"], _state["plan_at"] = plan(now, why=False), now
    return _state["plan"]


def forget() -> None:
    """The cached plan and the tick's clock are dropped (a start, a setting changed, a test)."""
    _state.update(plan=None, plan_at=0.0, tick=0.0)


def line(b: dict) -> str:
    try:
        if not switched_on():
            return ""
        p = _cached_plan()
        bid = b.get("id")
        for q in p["queue"]:
            if q["id"] == bid:
                return WORDS["line_queue"].format(n=q["place"])
        for x in p["listed"]:
            if x["id"] == bid:
                return WORDS["line_listed"].format(reason=x["reason"])
    except Exception:
        pass
    return ""



def _say_error(text: str, bid: str | None = None) -> None:
    """One `error` line an hour at most."""
    try:
        now = time.time()
        if now - float(_state["error"]) < 3600:
            return
        _state["error"] = now
        events.emit("error", text[:300], business_id=bid)
    except Exception:
        pass


def tick(now: float | None = None, *, force: bool = False) -> str | None:
    """ops._risk_tick, at most once a minute: start ONE assessment when the pace allows — the head of the queue; a business whose start is refused after all leaves the turn to the next in line."""
    try:
        now = now or time.time()
        if not force and now - float(_state["tick"]) < TICK_S:
            return None
        _state["tick"] = now
        if not switched_on():
            return None
        p = plan(now)
        _state["plan"], _state["plan_at"] = p, now
        if p["waits"]:
            return None
        from . import safety
        rs = _step()
        for item in p["queue"]:
            b = db.business(item["id"])
            if not b or classify(b, now)["state"] != "queue" or not safety.allow("run", b)[0]:
                continue
            mark = {"started_at": now, "waited_days": item["waited_days"], "tier": item["tier"]}
            got = rs.assess(b, BY, app=True, backfill=mark)
            if not got.get("run_id"):
                continue
            try:
                _ledger_add(now)
            except Exception:
                pass
            said = WORDS["started_t2" if item["tier"] == 2 else "started"].format(
                name=b.get("name") or b["id"], days=_days(item["waited_days"], item["tier"] == 2))
            try:
                events.emit("supervisor", said, business_id=b["id"], run_id=got["run_id"])
            except Exception:
                pass
            try:
                db.notify(b["id"], "info", said)
            except Exception:
                pass
            forget()
            _state["tick"] = now
            return b["id"]
        return None
    except Exception as e:
        _say_error(f"the risk back-fill's tick failed: {type(e).__name__}: {e}")
        return None



def review(b: dict, now: float, apply: bool) -> list[dict]:
    meta = b.get("meta") or {}
    a = meta.get("risk_assess") if isinstance(meta.get("risk_assess"), dict) else {}
    mark = a.get("backfill") if isinstance(a.get("backfill"), dict) else None
    if a.get("by") != BY or not mark or a.get("done"):
        return []
    if now - float(mark.get("started_at") or now) < LOST_S:
        return []
    from . import business_change, orchestrator
    rs = _step()
    bid = b["id"]
    if b.get("status") in ("paused", "archived", "limited", "budget", "resources", "needs_user", "escalated"):
        return []
    if rs._side_active(bid) or orchestrator.main_active(bid) or orchestrator.deciding(bid) or rs.counting(b) \
            or meta.get("risk_step_waits") or business_change.active(bid):
        return []
    if rs._proposals(bid, float(a.get("at") or 0)):
        return []
    if not switched_on():
        at_first = rs.assessing(b)
        if apply:
            try:
                if at_first:
                    rs._settle(b, "stopped", err=rs.OFF_WORDS)
                else:
                    rs._end_app_collect(b, rs._assess(b), "stopped", rs.OFF_WORDS)
                forget()
            except Exception as e:
                return [{"check": "risk_backfill_lost", "problem": WORDS["review_lost"],
                         "evidence": f"the repair failed: {type(e).__name__}", "fix": "report only", "applied": False}]
        return [{"check": "risk_backfill_lost", "problem": WORDS["review_lost"],
                 "evidence": f"asked {_risk().day_words(mark.get('started_at'))}; no run of it is active and the "
                             "app's own assessments are switched off",
                 "fix": "the request is closed and the business stands as before (nothing is asked again while "
                        "the app's own assessments are off)", "applied": bool(apply)}]
    led = _ledger()
    again = bid not in led["retried"]
    if apply:
        try:
            if rs.assessing(b):
                rs._settle(b, "stopped", err="its runs were lost")
            elif not rs._assess(b).get("done"):
                rs._end_app_collect(b, rs._assess(b), "stopped", "its runs were lost")
            cur = db.business(bid) or b
            if again:
                db.merge_meta(bid, risk_assess=None, risk_step_blocked=None, risk_step=None)
                led["retried"].append(bid)
                db.set_setting(STATE, led)
            elif not rs._assess(cur).get("done"):
                rs._mark_done(cur, rs._assess(cur), "failed")
            forget()
        except Exception as e:
            return [{"check": "risk_backfill_lost", "problem": WORDS["review_lost"],
                     "evidence": f"the repair failed: {type(e).__name__}", "fix": "report only", "applied": False}]
    return [{"check": "risk_backfill_lost", "problem": WORDS["review_lost"],
             "evidence": f"asked {_risk().day_words(mark.get('started_at'))}; no run of it is active, no proposal "
                         "was filed and nothing holds the business",
             "fix": ("the request is cleared: the app asks once more" if again
                     else "the request is closed as failed (it was asked twice)"),
             "applied": bool(apply)}]



router = APIRouter()


@router.get("/api/risk/backfill")
def get_backfill(request: Request = None):
    """The back-fill for the member and their agents: a read."""
    _risk().refuse_guest(request)
    try:
        if not _risk().enabled():
            return {"on": False, "switch": switch(), "waits": WORDS["waits_off"], "queue": [], "listed": [],
                    "done": [], "flight": None}
        return plan()
    except Exception as e:
        _say_error(f"the risk back-fill's plan failed: {type(e).__name__}: {e}")
        return {"on": False, "error": WORDS["error"]}
