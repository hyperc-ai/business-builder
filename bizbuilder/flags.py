"""The member's two switches on a business — DATA and RUN — at the top left of its page and on its badge in the sidebar."""
from __future__ import annotations

import threading
import time
import traceback
from typing import Any

from fastapi import APIRouter, Body, HTTPException, Request

from . import caller, db, events, prompts
from . import workflow_schema

router = APIRouter()

RUN_STAGES = ("assemble", "fit", "execute")

DATA_TIP = ("DATA — data collection. On: the robot sets this market's data up and keeps it coming — the collectors "
            "and monitors run on their schedule, the data's health is checked, and the orders and positions you "
            "placed are watched. Off: nothing runs for this business — the market is off — but the exit service, "
            "which goes on selling the positions it holds (the Execute tab's Stop stops it). Switching DATA off also "
            "switches RUN off.")
RUN_TIP = ("RUN — menus and P34 fits. On: the robot assembles the opportunity menu, P34 fits it and the robot "
           "prepares the portfolio for you to place — the first menu once the data is collected, then one at each "
           "time on the schedule. Off: no menus and no fits; data collection goes on while DATA is on. Switching "
           "RUN on also switches DATA on.")
LINES = {"run": "DATA and RUN on — data is collected and menus run on the schedule",
         "data": "DATA on, RUN off — data is collected; no menus and no P34 fits",
         "off": "DATA and RUN are switched off — nothing runs for this business",
         "new": "Not started — switch RUN on to start everything, or DATA for data collection only",
         "archived": "Archived — nothing runs for this business"}
BADGE_TIPS = {"run": "", "data": "RUN is off — data is collected; no menus and no P34 fits",
              "off": "The market is off — DATA and RUN are switched off"}
COLLECTING_LEAD = "Collecting data"
RUN_OFF_TIP = "RUN is off: no menus and no P34 fits until you switch RUN on"
LEAD_FOR_STATUS = ("running", "waiting_data")
ROBOT_AT_WORK = "A robot is working now"
FIT_AT_WORK = "P34 still runs fit {fit} — its result waits until you switch RUN on"
SETUP_STAGES = ("define", "discover", "collect")
RUN_OFF = "RUN is off — switch RUN on (top left of the business page) to run menus and P34 fits"
NOTHING_SCHEDULED = "Nothing scheduled"
UNSCHEDULED_WORDS = "no menu runs until a schedule is set"
UNSCHEDULED_ASKED = "the robot asked you when the next menu should be (Tasks tab), or set one on the Schedule tab"
UNSCHEDULED_SET = "set one on the Schedule tab"
UNSCHEDULED_ASKED_HERE = "the robot asked you when the next menu should be (Tasks tab), or add a menu run below"
UNSCHEDULED_SET_HERE = "add a menu run below"
RUN_STAYS_ON = "RUN stays on: only you switch it off"
MARKET_OFF = "the market is off — switch RUN on (top left of the business page) to run menus and P34 fits"
ARCHIVED = "an archived business cannot be switched on — unarchive it first (its page, or the list)"
NOT_STARTED = ("The member has not started this business — its first robot step is their decision (it costs robot "
               "tokens and P34 fits): tell them. When they ask you to start it, POST businesses/<id>/start does; a "
               "note waits for its first step meanwhile.")


def data_on(b: dict) -> bool:
    """DATA: the business was started and is not paused (nor archived)."""
    return bool(b.get("started")) and b.get("status") not in ("paused", "archived")


def run_on(b: dict) -> bool:
    """RUN: switched on (businesses.run_on) — and DATA is on, which it needs."""
    return data_on(b) and bool(b.get("run_on", 1))


def run_refusal(b: dict) -> str | None:
    if run_on(b):
        return None
    return RUN_OFF if data_on(b) else MARKET_OFF


def holding(b: dict) -> str | None:
    """What waits for RUN on this business, in a line for the page (None: nothing — RUN is on, the market is off, or the robot works on its data and nothing of the menu cycle is due yet)."""
    if not data_on(b) or run_on(b):
        return None
    hold = (b.get("meta") or {}).get("run_hold") or {}
    if hold.get("next") in RUN_STAGES and hold.get("stage") == b.get("stage"):
        return ("Data collection is set up — switch RUN on to assemble the first menu and fit it with P34"
                if hold["next"] == "assemble" else
                f"RUN is off — “{prompts.STAGE_TITLES.get(hold['next'], hold['next'])}” waits until you switch RUN on")
    if b.get("stage") in RUN_STAGES:
        return f"RUN is off — “{prompts.STAGE_TITLES.get(b['stage'], b['stage'])}” waits until you switch RUN on"
    if b.get("stage") == "monitor":
        return "RUN is off — no new menus until you switch RUN on"
    return None


FIT_LINES = {"data": "DATA on, RUN off — data is collected; no new menus and no new P34 fits, but P34 still runs fit "
                     "{fit} (its result waits until you switch RUN on)",
             "off": "DATA and RUN are switched off — no robot runs, but P34 still runs fit {fit} (its result waits "
                    "until you switch RUN on)"}
EXIT_LINE = "DATA and RUN are switched off — no robot runs and no data is collected, but {sells}"
EXIT_FIT_LINE = ("DATA and RUN are switched off — no robot runs, but P34 still runs fit {fit} (its result waits until "
                 "you switch RUN on), and {sells}")
FIT_SAID = {"run": "; P34 still runs fit {fit} — its result waits until you switch RUN on",
            "off": "DATA and RUN are off: no robot runs, but P34 still runs fit {fit} (its result waits until you "
                   "switch RUN on)"}


def unscheduled_words(asked: bool = False, here: bool = False) -> str:
    if here:
        return f"{UNSCHEDULED_WORDS} — {UNSCHEDULED_ASKED_HERE if asked else UNSCHEDULED_SET_HERE}"
    return f"{UNSCHEDULED_WORDS} — {UNSCHEDULED_ASKED if asked else UNSCHEDULED_SET}"


STOPPED_ARCHIVED = "archived: nothing runs"
STOPPED_NEW = "not started: nothing runs yet"
STOPPED_OFF = "DATA and RUN are switched off: nothing runs"
STOPPED_OFF_SELLS = ("DATA and RUN are switched off: no robot runs, but the exit service goes on selling the positions "
                     "held")
STOPPED_RUN_OFF = "RUN is off: no menus and no P34 fits until you switch RUN on"


def exit_sells(b: dict) -> str:
    if b.get("status") == "archived" or not b.get("started") or data_on(b):
        return ""
    from . import execution
    try:
        return execution.paused_said(b, tail=True)
    except Exception:
        traceback.print_exc()
        return ""


def stopped(b: dict, run: bool = True, selling: str = "") -> str | None:
    if b.get("status") == "archived":
        return STOPPED_ARCHIVED
    if not b.get("started"):
        return STOPPED_NEW
    if not data_on(b):
        return STOPPED_OFF_SELLS if selling else STOPPED_OFF
    if run and not run_on(b):
        return STOPPED_RUN_OFF
    if b.get("status") != "running":
        return _status_words(b)
    return None


def live_fit(bid: str) -> dict | None:
    from . import orchestrator, p34
    f = orchestrator.latest_fit(bid, with_result=False)
    return f if f and f["status"] in p34.LIVE else None


_ASK = object()


def _could_be_between(b: dict, fit: dict | None) -> bool:
    return run_on(b) and not fit and b.get("stage") == "monitor" and b.get("status") == "running"


def view(b: dict, fit: dict | None = None, collecting: Any = _ASK, robot: Any = _ASK,
         between: Any = _ASK, here: bool = False, selling: Any = _ASK) -> dict:
    """The switches as the business page's header and the sidebar badge show them: on/off, the tips (also the (i) popups on touch screens), the line under them, what waits for RUN, the badge's mode and tip."""
    d, r = data_on(b), run_on(b)
    state = "run" if r else "data" if d else "off"
    archived = b.get("status") == "archived"
    line = LINES["archived" if archived else "new" if not b.get("started") else state]
    badge_tip, phrase, lead = BADGE_TIPS[state], "data is collected", {}
    if between is _ASK:
        between = None
        if _could_be_between(b, fit):
            from . import datastream, menus
            try:
                if collecting is _ASK:
                    collecting = datastream.collecting(b)
                between = menus.between_now(b, fit=fit, collecting=collecting)
            except Exception:
                traceback.print_exc()
                between = None
    unscheduled = bool(r and isinstance(between, dict) and between.get("scheduled") is False)
    if state == "data":
        if collecting is _ASK:
            from . import datastream
            try:
                collecting = datastream.collecting(b)
            except Exception:
                traceback.print_exc()
                collecting = None
        phrase = collecting["phrase"] if collecting else phrase
        line = f"DATA on, RUN off — {phrase}; no menus and no P34 fits"
        badge_tip = f"RUN is off — {phrase}; no menus and no P34 fits"
        if collecting:
            if robot is _ASK:
                from . import orchestrator
                robot = bool(orchestrator.active_runs(b["id"]))
            badge_tip, lead = _run_off_badge(b, collecting, bool(robot), fit)
    if fit and b.get("started") and not archived and state == "data":
        line = (f"DATA on, RUN off — {phrase}; no new menus and no new P34 fits, but P34 still runs fit {fit['id']} "
                "(its result waits until you switch RUN on)")
    elif fit and b.get("started") and not archived and state in FIT_LINES:
        line = FIT_LINES[state].format(fit=fit["id"])
    if state == "off" and b.get("started") and not archived:
        if selling is _ASK:
            selling = exit_sells(b)
        if selling:
            line = EXIT_FIT_LINE.format(fit=fit["id"], sells=selling) if fit else EXIT_LINE.format(sells=selling)
    elif fit and archived and fit.get("engine") != "local":
        from . import archive
        line = archive.FIT_LINE.format(fit=fit["id"])
    if r and b.get("status") != "running":
        line = f"DATA and RUN on — {_status_words(b)}"
    hold, extra = holding(b), {}
    if unscheduled:
        if collecting is _ASK:
            from . import datastream
            try:
                collecting = datastream.collecting(b)
            except Exception:
                traceback.print_exc()
                collecting = None
        words = unscheduled_words(bool(between.get("asked")))
        line = (f"DATA and RUN on — {collecting['phrase'] if collecting else 'data is collected'}; "
                f"{NOTHING_SCHEDULED.lower()}: {words}")
        hold = f"{NOTHING_SCHEDULED}: {unscheduled_words(bool(between.get('asked')), here)}"
        badge_tip, lead = _unscheduled_badge(b, collecting, words)
    elif r and isinstance(between, dict) and between.get("scheduled"):
        extra = {"centre": "clock"}
    lock = ARCHIVED if archived else None
    return {"state": state, "line": line, "hold": hold, "unscheduled": unscheduled,
            "data": {"on": d, "label": "DATA", "tip": DATA_TIP, "locked": lock},
            "run": {"on": r, "label": "RUN", "tip": RUN_TIP, "locked": lock},
            "badge": {"mode": "paused" if unscheduled else "stage" if r else "paused" if d else "off",
                      "tip": badge_tip,
                      "short": NOTHING_SCHEDULED if unscheduled else "" if r else "RUN off" if d else "Off"
                      if b.get("started") else "Not started",
                      **lead, **extra}}


def _unscheduled_badge(b: dict, coll: dict | None, words: str) -> tuple[str, dict]:
    tail = f"{NOTHING_SCHEDULED.lower()}: {words}. {RUN_STAYS_ON}"
    if not coll:
        return f"{NOTHING_SCHEDULED}: {words}. {RUN_STAYS_ON}", {"calm": False}
    on = bool(coll.get("on"))
    full = COLLECTING_LEAD if on else coll["label"]
    return f"{full} — {tail}", {"lead": COLLECTING_LEAD if on else coll["short"], "lead_full": full,
                                "instead_of_status": (b.get("status") or "") in LEAD_FOR_STATUS, "calm": False,
                                "at_work": ""}


def _run_off_badge(b: dict, coll: dict, robot: bool = False, fit: dict | None = None) -> tuple[str, dict]:
    on = bool(coll.get("on"))
    lead = COLLECTING_LEAD if on else coll["short"]
    full = COLLECTING_LEAD if on else coll["label"]
    tip = f"{COLLECTING_LEAD} — {RUN_OFF_TIP}" if on else f"{coll['label']}. {RUN_OFF_TIP}"
    calm = on or bool(coll.get("waiting_turn")) or \
        (robot and bool(coll.get("unstarted")) and (b.get("stage") or "") in SETUP_STAGES)
    at_work = ROBOT_AT_WORK if robot else FIT_AT_WORK.format(fit=fit["id"]) if fit else ""
    return tip, {"lead": lead, "lead_full": full, "instead_of_status": (b.get("status") or "") in LEAD_FOR_STATUS,
                 "calm": calm, "at_work": at_work}



def hold(b: dict, what: str, *, next_stage: str | None = None, summary: str = "", run: dict | None = None) -> None:
    bid = b["id"]
    with db._write_lock:
        cur = db.business(bid)
        if not cur:
            return
        old = cur["meta"].get("run_hold") or {}
        same = old.get("stage") == cur["stage"]
        if same and (old.get("next") or (old.get("run") and not run)) and not next_stage:
            return
        if same and old.get("next") == next_stage and (old.get("run") or None) == (run or None):
            return
        db.merge_meta(bid, run_hold={"at": time.time(), "stage": cur["stage"], "next": next_stage,
                                     "what": what[:200], "summary": summary[:600],
                                     "run": {k: (run or {}).get(k) for k in ("prompt", "title", "resume", "member")}
                                     if run else None})
    events.emit("supervisor", f"RUN is off — {what} waits until the member switches RUN on", business_id=bid)
    events.state(bid, "business")


def _status_words(b: dict) -> str:
    from . import orchestrator
    return orchestrator.status_refusal(b)


def release(bid: str, who: str = "RUN was switched on") -> str:
    """RUN is on: whatever waited for it goes on — setup moves on to its first menu, a menu stage continues where its robot stopped (or starts), a finished fit is handed on (orchestrator.continue_business)."""
    from . import orchestrator
    b = db.business(bid)
    if not b or not run_on(b):
        return "RUN is off"
    if b["status"] != "running":
        return f"{_status_words(b)} — it goes on from there"
    hold_ = b["meta"].get("run_hold") or {}
    if orchestrator.main_active(bid) or orchestrator.deciding(bid):
        if hold_:
            db.merge_meta(bid, run_hold=None)
        return "the robot is working — it goes on from its run"
    if hold_:
        db.merge_meta(bid, run_hold=None)
    if hold_.get("stage") == b["stage"]:
        if hold_.get("next") in RUN_STAGES:
            from . import business_change
            if business_change.release_refusal(db.business(bid) or b):
                return "the stage runs again for the business change"
            orchestrator.advance(b, hold_.get("summary") or "")
            return f"went on to “{prompts.STAGE_TITLES.get(hold_['next'], hold_['next'])}”"
        run = hold_.get("run") or {}
        if run.get("prompt"):
            from . import risk_step
            orchestrator.queue_main(b, prompts.without_notes_block(run["prompt"]), title=run.get("title") or "Continue",
                                    resume=bool(run.get("resume")), member=bool(run.get("member")),
                                    **risk_step.retry_kw({"kind": "main", "title": run.get("title")}))
            return f"continued “{run.get('title') or 'the robot'}”"
    if b["stage"] not in RUN_STAGES:
        return "nothing waited for RUN"
    if b["stage"] == "fit" and orchestrator.diagnosis_wait(b):
        return orchestrator.continue_business(bid, who=who)
    if b["stage"] == "fit":
        from . import portfolio_review
        if portfolio_review.hand_on(b):
            return portfolio_review.WORDS["handing_on"]
        if portfolio_review.holds(b):
            return orchestrator.continue_business(bid, who=who)
    if b["stage"] == "fit" and not orchestrator.unhandled_fit(b) and not orchestrator.diagnosis_due(b) \
            and not orchestrator.holds_business(orchestrator.latest_fit(bid, with_result=False)):
        threading.Thread(target=orchestrator.continue_business, args=(bid,), kwargs={"who": who}, daemon=True,
                         name=f"run-on-{bid}").start()
        return "the P34 fit is being submitted"
    return orchestrator.continue_business(bid, who=who)



def _store_run(bid: str, on: bool) -> None:
    db.update_business(bid, run_on=1 if on else 0, auto_cadence=1 if on else 0)


def _run_off(b: dict, who: str, tell_fit: bool = True) -> str:
    """RUN off: no new menu, no fit; the robot working on the menu cycle stops (its run is held, never decided on — a stopped run is not) and so does a fit's diagnosis."""
    from . import codex_runner, orchestrator
    bid = b["id"]
    _store_run(bid, False)
    stopped = []
    for r in orchestrator.active_runs(bid):
        if (r["kind"] == "main" and b["stage"] in RUN_STAGES) or r.get("role") == "diagnosis":
            codex_runner.stop(r["id"], f"RUN switched off by {who}")
            stopped.append(r)
    b = db.business(bid) or b
    if b["stage"] in RUN_STAGES and b["status"] == "running":
        hold(b, f"“{prompts.STAGE_TITLES.get(b['stage'], b['stage'])}”")
    live = live_fit(bid)
    events.emit("supervisor", f"RUN switched off by {who} — no new menus and no P34 fits; data collection goes on"
                + (f"; stopped: {', '.join(r['title'] for r in stopped)}" if stopped else "")
                + (f"; P34 fit {live['id']} still runs at P34 — its result waits until RUN is on" if live else ""),
                business_id=bid)
    return ("RUN is off: no new menus or P34 fits" + (" — the robot's menu work stopped" if stopped else "")
            + (FIT_SAID["run"].format(fit=live["id"]) if live and tell_fit else ""))


def _run_on(b: dict, who: str, steer: str | None = None) -> str:
    from . import orchestrator
    bid = b["id"]
    _store_run(bid, True)
    if not b.get("started"):
        orchestrator.start_robot(bid, steer, who=who)
        said = "DATA and RUN are on: the robot started"
    elif b["status"] == "paused":
        orchestrator.resume(bid, steer, who=who)
        events.emit("supervisor", f"DATA and RUN switched on by {who} — the robot goes on where it stopped",
                    business_id=bid)
        said = "DATA and RUN are on: the robot goes on where it stopped"
    else:
        events.emit("supervisor", f"RUN switched on by {who} — menus and P34 fits run on the schedule",
                    business_id=bid)
        said = "RUN is on: " + release(bid)
    return said


def _data_off(b: dict, who: str) -> str:
    from . import execution, orchestrator
    orchestrator.pause(b["id"], who=who)
    live = live_fit(b["id"])
    bb = db.business(b["id"]) or b
    if live:
        tail = execution.paused_said(bb, tail=True)
        return FIT_SAID["off"].format(fit=live["id"]) + (f"; {tail}" if tail else "")
    return execution.paused_said(bb) or "DATA and RUN are off: nothing runs for this business"


def _data_on(b: dict, who: str) -> str:
    """DATA on from off: data collection only — RUN stays off (switching RUN on is its own, explicit step)."""
    from . import orchestrator
    bid = b["id"]
    _store_run(bid, False)
    if not b.get("started"):
        orchestrator.start_robot(bid, who=who)
    else:
        orchestrator.resume(bid, who=who)
    events.emit("supervisor", f"DATA switched on by {who} — data collection runs; RUN stays off", business_id=bid)
    return "DATA is on: data is collected; RUN is off — no menus or P34 fits"


def switch(bid: str, *, data: bool | None = None, run: bool | None = None, who: str = caller.MEMBER,
           steer: str | None = None, agent_may_start: bool = False) -> dict:
    """The member flips a switch (POST …/flags; Start, Pause, Resume and the command bar the same way) — or their agent (`who`: caller.label; the status reason, the console and the digest name it)."""
    b = db.business(bid)
    if not b:
        raise KeyError(bid)
    if b["status"] == "archived" and (data or run):
        raise ValueError(ARCHIVED)
    if (data or run) and not b.get("started") and not caller.is_member(who) and not agent_may_start:
        raise ValueError(NOT_STARTED)
    if data is False and run is True:
        raise ValueError("RUN needs DATA: RUN cannot be on while DATA is off")
    said = []
    if run is False and run_on(b):
        said.append(_run_off(b, who, tell_fit=not (data is False and data_on(b))))
    if data is False and data_on(b):
        said.append(_data_off(db.business(bid) or b, who))
    if data is True and not data_on(b) and run is not True:
        said.append(_data_on(b, who))
    if run is True and not run_on(b):
        said.append(_run_on(db.business(bid) or b, who, steer))
    if run is False and not data_on(db.business(bid) or b):
        _store_run(bid, False)
    events.state(bid, "business")
    events.state(None, "businesses")
    b = db.business(bid) or b
    return {"said": "; ".join(said) or "nothing changed", "flags": view(b, fit=live_fit(bid))}


@router.post("/api/businesses/{bid}/flags")
def post_flags(bid: str, request: Request, body: dict = Body(...)):
    """{data?: bool, run?: bool} — the member's switches (their agent's too: caller.label names it; it never starts a business the member has not started)."""
    body = body if isinstance(body, dict) else {}
    vals = {k: body[k] for k in ("data", "run") if k in body}
    if not vals or any(not isinstance(v, bool) for v in vals.values()):
        raise HTTPException(422, "send {\"data\": true|false} and/or {\"run\": true|false}")
    try:
        return switch(bid, **vals, who=caller.label(request))
    except KeyError:
        raise HTTPException(404, "unknown business")
    except ValueError as e:
        raise HTTPException(409, str(e))
