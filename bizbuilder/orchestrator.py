"""Supervisor robot: a fixed state machine over every business, with a flash-model judge for ambiguous run endings."""
from __future__ import annotations

import contextlib
import hashlib
import json
import math
import os
import pathlib
import re
import shutil
import threading
import time
import traceback
from typing import Any

import httpx

from . import (account, businesses, business_repair, caller, cleanup_clock, codex_runner, config, db, events, label_balance, llm,
               local_model, markets, member_tasks, p34, outbound, prompts, safety, scheduler_scripts, ui_slot)
from . import workflow_schema

HOUSEKEEPING_EVERY_S = 24 * 3600
EVENTS_KEEP_DAYS = 30
EVENTS_KEEP_KINDS = ("error", "escalation")
SCREENSHOTS_KEEP_DAYS = 30
ROLLOUTS_KEEP_DAYS = 30
USAGE_KEEP_DAYS = 400
RUNS_CLOSE_AFTER_HOURS = 24
LOGS_KEEP_DAYS = 30
NOTIFICATIONS_KEEP_DAYS = 90
NOTIFICATIONS_UNREAD_KEEP_DAYS = 180
BROWSER_ORPHAN_GRACE_S = 3600

ACTIVE_TELEMETRY_EVERY_S = 24 * 3600
STAGE_TELEMETRY = {"collect": "stage_collect", "execute": "stage_execute"}

UPSTREAM_BACKOFF_MINUTES = (2, 5, 10, 20, 30)
UPSTREAM_GIVE_UP_S = 4 * 3600
UPSTREAM_STREAK_GAP_S = UPSTREAM_BACKOFF_MINUTES[-1] * 60 + 45 * 60
UPSTREAM_SIDE = "upstream_side"
UPSTREAM_GAVE_UP = "The robot's model provider has been unavailable for hours. Retry, simplify, or pause?"
OUTAGE_RETRY_KEEPS = ("member", "menu_reassembled", "ram_repair", "backfill", "correction",
                      "costs_job", "who", "instruction",
                      "redo_id",
                      "job", "step",
                      "found")

FIT_RETRY_MINUTES = (2, 5, 15, 30, 60)
ESCALATION_SYNC_S = 600
KIT_REFRESH_S = 6 * 3600

HELD = ("paused", "archived", "budget", "resources")
PAUSES = ("paused", "budget", "resources")
LIMIT_WAIT_WORDS = (f"Robots wait until the rolling 24-hour spend is back {round(safety.RELEASE_HEADROOM * 100)}% "
                    "under the limit, or the limit is raised.")

NOT_RESUMABLE_ROLES = (*business_repair.ROLES, "maint_job", "cart_pay", "market_merge", "data_cleanup", "item_investigation")
NOT_RESUMED = "a maintenance job is never continued by itself — the member applies it again (Maintenance)"
NOT_RESUMED_WORDS = {
    **{role: "its round starts again by itself when the app is back" for role in business_repair.ROLES},
    "maint_job": NOT_RESUMED,
    "cart_pay": "a pay robot is never continued by itself — the app queues a new pay robot when it may",
    "register": "the registration decides what follows and starts its next robot itself",
    "market_merge": "a market merge is never continued by itself — an update merge is asked about again (the market "
                    "update's question), the app's own data-pack merge is started again by the app (at most 3 times)",
    "data_cleanup": "a clean-up robot is never continued by itself — the next data pass starts a new one when it is "
                    "still needed",
    "item_investigation": "an item investigation keeps its findings and ends here — the member may investigate again",
}


def resumable(run: dict) -> bool:
    """False for a run of NOT_RESUMABLE_ROLES (its role's base): no supervisor path queues its continuation."""
    return (run.get("role") or "").partition(":")[0] not in NOT_RESUMABLE_ROLES


def ends_here(run: dict) -> bool:
    return not resumable(run) or (run.get("role") or "").partition(":")[0] == "register"


def not_resumed(run: dict) -> str:
    """Why a run that `ends_here` is not continued — the words the events and the restart tail use."""
    return NOT_RESUMED_WORDS.get((run.get("role") or "").partition(":")[0], NOT_RESUMED)

db.ensure_column("fits", "handled_at", "REAL")

CYCLE_JUST_ENDED_S = 30
CYCLE_DECIDING_RETRY_S = 5
CYCLE_THREAD_HOURS = 48
CYCLE_THREAD_CONTEXT_SHARE = 0.5
CYCLE_THREAD_TOKEN_SHARE = 0.25
RETRY_LABEL = "Retry with the data collected meanwhile"
RETRY_EVERY_S = 6 * 3600
NO_SELECTION_STREAK = 3
FIRST_MENU_EMPTY_INVESTIGATE = 2
THIN_STREAK = 3
FIT_SELECTIVITY_S = 14 * 86400
FIRST_MENU_WAIT = prompts.FIRST_MENU_WAIT
FIRST_MENU_WAIT_MAX_S = 7 * 86400
FIRST_MENU_UNMEASURED_S = 86400
FIRST_MENU_GROWTH_CHECK_S = 600
FIRST_MENU_REVIEW_RETRY_S = 3600
FIRST_MENU_REVIEW_MAX_S = 24 * 3600
FIRST_MENU_REVIEW_HOW = "after the senior review of the outcomes"
REFUSED_REVIEW_STREAK = 2
FIRST_MENU_REFUSED_REVIEW = 1
RESEARCH_EXECUTION_EVERY_S = 7 * 86400
FIT_SHORT_TELL_S = 86400
EXCLUSIONS_EVERY_S = 300

_tick_lock = threading.Lock()
_last: dict[str, float] = {}
_fit_locks: dict[str, threading.Lock] = {}
_fit_locks_guard = threading.Lock()
_deciding: set[str] = set()
_deciding_lock = threading.Lock()


def _every(key: str, seconds: float) -> bool:
    now = time.time()
    if now - _last.get(key, 0) >= seconds:
        _last[key] = now
        return True
    return False



def active_runs(bid: str, kinds: tuple = ("main", "subtask", "publish")) -> list[dict]:
    marks = ",".join("?" for _ in kinds)
    return db.q(f"SELECT * FROM runs WHERE business_id=? AND kind IN ({marks}) AND status IN ('queued','running')",
                (bid, *kinds))


def main_active(bid: str) -> dict | None:
    rows = active_runs(bid, ("main",))
    return rows[0] if rows else None


def last_main(bid: str) -> dict | None:
    return db.q1("SELECT * FROM runs WHERE business_id=? AND kind='main' ORDER BY created_at DESC LIMIT 1", (bid,))


def last_activity(b: dict) -> float:
    r = db.q1("SELECT MAX(MAX(created_at, COALESCE(started_at, 0), COALESCE(ended_at, 0))) t FROM runs "
              "WHERE business_id=? AND kind!='scheduler'", (b["id"],)) or {}
    f = db.q1("SELECT MAX(MAX(submitted_at, updated_at, COALESCE(handled_at, 0))) t FROM fits WHERE business_id=?",
              (b["id"],)) or {}
    return max(float(r.get("t") or 0), float(f.get("t") or 0), float(b["meta"].get("status_at") or 0),
               float(b.get("created_at") or 0))


def _live(f: dict | None) -> bool:
    return bool(f and f.get("status") in p34.LIVE)


def holds_business(f: dict | None) -> bool:
    return _live(f) and not (f or {}).get("released_at")


FIT_TEXTS = ("result", "request", "feedback", "diagnosis", "updates")
_fit_cols: dict[tuple, str] = {}


def fit_columns(drop: tuple = FIT_TEXTS) -> str:
    """The fits columns but `drop`, by name in the table's order — read from PRAGMA table_info once (again only once a module registered another column: db.ensure_column)."""
    key = (drop, len(db._extra_columns))
    cols = _fit_cols.get(key)
    if cols is None:
        names = [r["name"] for r in db.q("PRAGMA table_info(fits)") if r["name"] not in drop]
        cols = ", ".join(names)
        if names and db._inited:
            _fit_cols[key] = cols
    return cols


def fit_select(with_result: bool = True) -> str:
    return "*" if with_result else fit_columns() + ", typeof(result)!='null' AS p34_reported"


def latest_fit(bid: str, status: str | None = None, with_result: bool = True) -> dict | None:
    """The business's newest fit (of `status`)."""
    cols = fit_select(with_result)
    if status:
        return db.q1(f"SELECT {cols} FROM fits WHERE business_id=? AND status=? ORDER BY submitted_at DESC LIMIT 1",
                     (bid, status))
    return db.q1(f"SELECT {cols} FROM fits WHERE business_id=? ORDER BY submitted_at DESC LIMIT 1", (bid,))


STATUS_REASON_MAX = 300
STATUS_REASON_FULL_MAX = 2000
_LAST_SPACE = re.compile(r"\s\S*$")


def reason_words(text: str, n: int = STATUS_REASON_MAX) -> str:
    s = str(text or "").strip()
    if len(s) <= n:
        return s
    cut = s[:n - 1]
    word = _LAST_SPACE.search(cut)
    if word and word.start() > n // 2:
        cut = cut[:word.start()]
    return cut.rstrip(" ,;:—–-") + "…"


def _reason_safe(text: Any) -> str:
    s = str(text or "").strip()
    if not s:
        return s
    from . import vault
    try:
        return vault.scrub(s)
    except Exception:
        return s


def set_status(bid: str, status: str, reason: str = "") -> None:
    whole = reason_words(_reason_safe(reason), STATUS_REASON_FULL_MAX)
    reason = reason_words(whole)
    full = whole if whole != reason else None
    with db._write_lock:
        b = db.business(bid)
        if not b or (b["status"] == status and b["status_reason"] == reason
                     and b["meta"].get("status_reason_full") == full):
            return
        kept = b["status"] == "archived" and status != "archived"
        if not kept:
            meta: dict[str, Any] = {}
            if b["status"] != status:
                meta["status_at"] = time.time()
            if b["meta"].get("status_reason_full") != full:
                meta["status_reason_full"] = full
            if meta:
                db.merge_meta(bid, **meta)
            with db.journal_note("status", since=b["meta"].get("status_at")):
                db.update_business(bid, status=status, status_reason=reason)
    if "escalated" in (b["status"], status):
        from . import member_asks
        member_asks._guard("a case with the HyperC team", member_asks.escalation, bid, bell=False, bid=bid)
    if kept:
        events.emit("supervisor", f"status → {status} not applied: the business is archived"
                    + (f" ({reason[:200]})" if reason else ""), business_id=bid)
        return
    events.emit("supervisor", f"status → {status}" + (f": {reason}" if reason else ""), business_id=bid)
    events.state(bid, "business")


def say_status(bid: str, status: str, why: str = "") -> None:
    try:
        events.emit("supervisor", f"status → {status}" + (f": {why}" if why else ""), business_id=bid)
    except Exception:
        pass


def status_reason_full(b: dict) -> str | None:
    whole = (b.get("meta") or {}).get("status_reason_full")
    short = b.get("status_reason") or ""
    if not isinstance(whole, str) or not short or whole == short or reason_words(whole) != short:
        return None
    return whole


STAGE_HISTORY_KEEP = 200


def set_stage(bid: str, stage: str, why: str = "", *, fit_id: str | None = None) -> None:
    """Move the business to `stage`."""
    with db._write_lock:
        b = db.business(bid)
        if not b or b["stage"] == stage:
            return
        meta = b["meta"]
        now = time.time()
        step = {"from": b["stage"], "to": stage, "at": now, "why": why[:200]}
        if fit_id:
            step["fit_id"] = fit_id
        meta["stage_history"] = (meta.get("stage_history") or [])[-(STAGE_HISTORY_KEEP - 1):] + [step]
        meta["stage_attempts"] = {}
        meta["stage_steps"] = {}
        if stage == "monitor" and not meta.get("operating_since"):
            meta["operating_since"] = now
        if b["stage"] == "monitor" and meta.get("idle_since"):
            meta["idle_since"] = None
        meta["run_hold"] = None
        meta["progress"] = None
        with db.journal_note("stage", why=why, fit_id=fit_id):
            db.update_business(bid, stage=stage, meta=meta)
    events.emit("supervisor", f"stage {prompts.STAGE_TITLES.get(b['stage'])} → {prompts.STAGE_TITLES.get(stage)}"
                + (f" ({why})" if why else ""), business_id=bid)
    events.state(bid, "business")
    if stage in STAGE_TELEMETRY:
        markets.telemetry(b["market_id"], STAGE_TELEMETRY[stage], bid, background=True)
    try:
        from . import menus
        menus.on_stage(db.business(bid) or b, stage, why)
    except Exception as e:
        events.emit("error", f"the menu did not follow the stage change: {e}", business_id=bid)
    from . import business_change
    business_change.on_stage(bid, stage, b["stage"])


def telemetry_active(b: dict) -> None:
    db.merge_meta(b["id"], telemetry_active_at=time.time())
    markets.telemetry(b["market_id"], "active", b["id"], background=True)


def ask(bid: str, title: str, body: str = "", options: list | None = None, links: list | None = None, *,
        category: str = "", ref: str = "", run_id: str | None = None) -> int:
    """A supervisor question."""
    tid = db.insert("tasks", {"business_id": bid, "list": "question", "title": title, "body": body,
                              "options": db.jdump(options or []), "links": db.jdump(links or []), "owner": "user",
                              "status": "open", "created_by": "supervisor", "category": category, "ref": ref,
                              "run_id": run_id, "created_at": db.now(), "updated_at": db.now()})
    events.state(bid, "tasks")
    return tid


SUBTASK_CATEGORY = "subtask"
LOCAL_QUESTION_CATEGORIES = ("monitoring", "schedule", SUBTASK_CATEGORY)
LOCAL_QUESTION_CATEGORIES = (*LOCAL_QUESTION_CATEGORIES, "outcomes")
LOCAL_QUESTION_CATEGORIES = (*LOCAL_QUESTION_CATEGORIES, "autopilot_consent")
LOCAL_QUESTION_CATEGORIES = (*LOCAL_QUESTION_CATEGORIES, "market_update")
LOCAL_QUESTION_CATEGORIES = (*LOCAL_QUESTION_CATEGORIES, "p34_context_mode")
LOCAL_QUESTION_CATEGORIES = (*LOCAL_QUESTION_CATEGORIES, "outcome_choice")
LOCAL_QUESTION_CATEGORIES = (*LOCAL_QUESTION_CATEGORIES, "test_trade")
LOCAL_QUESTION_CATEGORIES = (*LOCAL_QUESTION_CATEGORIES, "instrument")
LOCAL_QUESTION_CATEGORIES = (*LOCAL_QUESTION_CATEGORIES, "exit")
LOCAL_QUESTION_CATEGORIES = (*LOCAL_QUESTION_CATEGORIES, "prediction_recalculation")
LOCAL_QUESTION_CATEGORIES = (*LOCAL_QUESTION_CATEGORIES, "competition")
LOCAL_QUESTION_CATEGORIES = (*LOCAL_QUESTION_CATEGORIES, "cost_structure")
LOCAL_QUESTION_CATEGORIES = (*LOCAL_QUESTION_CATEGORIES, "process")
LOCAL_QUESTION_CATEGORIES = (*LOCAL_QUESTION_CATEGORIES, *member_tasks.CATEGORIES)
STOPPING_QUESTIONS = (("instrument", "instrument:%"), ("instrument", "regroup-accept:%"))
STOPPING_QUESTIONS = (*STOPPING_QUESTIONS, ("risk", "ladder-first:%"))


SIDE_BROWSER_CATEGORIES = ("browser_session", "browser_handoff")
SIDE_BROWSER_SQL = ("(COALESCE(category,'') IN ('browser_session', 'browser_handoff') AND EXISTS (SELECT 1 FROM runs r "
                    "WHERE r.id=tasks.run_id AND r.kind IN ('subtask', 'publish')))")


def own_question_sql() -> tuple[str, tuple]:
    marks = ",".join("?" for _ in LOCAL_QUESTION_CATEGORIES)
    stop = " OR ".join("(COALESCE(category,'')=? AND COALESCE(ref,'') LIKE ?)" for _ in STOPPING_QUESTIONS)
    return (f"((COALESCE(ref,'')='' AND COALESCE(category,'') NOT IN ({marks}) AND NOT {SIDE_BROWSER_SQL})"
            f"{' OR ' + stop if stop else ''})",
            (*LOCAL_QUESTION_CATEGORIES, *(x for pair in STOPPING_QUESTIONS for x in pair)))


SETTING_QUESTION_CATEGORIES = ("p34_context_mode",)
SETTING_QUESTION_CATEGORIES = (*SETTING_QUESTION_CATEGORIES, "outcome_choice")
SETTING_QUESTION_CATEGORIES = (*SETTING_QUESTION_CATEGORIES, *member_tasks.CATEGORIES)


def open_main_question(bid: str) -> dict | None:
    own, args = own_question_sql()
    return db.q1(f"SELECT * FROM tasks WHERE business_id=? AND list='question' AND status='open' AND {own} "
                 "ORDER BY id DESC LIMIT 1", (bid, *args)) or side_browser_question(bid)


BROWSER_WAIT = "waiting for the member in the browser"
BROWSER_FREE = ("The browser you waited for is free again: the member finished the page another robot of this business "
                "had handed to them (“{title}”). That robot goes on with it; continue your own task where you left off.")


BROWSER_DONE = ("The browser you waited for is free again: what another robot of this business had asked of the member there "
                "(“{title}”) is done. Continue your own task where you left off.")
SIDE_GOES_ON = ("The question this business waited for (“{title}”) is answered: the robot that asked it goes on with it. Continue "
                "your own task where you left off.")


def waits_for_browser(run: dict | None) -> bool:
    return bool(run) and run.get("signal") == "blocked" and \
        str(run.get("signal_reason") or "").split(":", 1)[0].strip() == "need_user" and \
        BROWSER_WAIT in f"{run.get('signal_reason')} {run.get('summary') or ''}".lower()


def parked_on(b: dict | None, title: str) -> bool:
    return bool(b) and b["status"] == "needs_user" and bool(title) and b.get("status_reason") == reason_words(
        reason_words(_reason_safe(f"waiting for your answer: {title}"), STATUS_REASON_FULL_MAX))


def side_browser_question(bid: str) -> dict | None:
    rows = db.q("SELECT * FROM tasks WHERE business_id=? AND list='question' AND status='open' AND "
                f"{SIDE_BROWSER_SQL} ORDER BY id DESC", (bid,))
    if not rows:
        return None
    b = db.business(bid)
    dw = diagnosis_wait(b) or {}
    return next((t for t in rows if t["id"] == dw.get("question")), None) or \
        next((t for t in rows if parked_on(b, t["title"])), None) or \
        (next((t for t in rows if t["category"] == "browser_handoff"), None)
         if waits_for_browser(last_main(bid)) else None)


def browser_free_again(bid: str, since: float) -> dict | None:
    from . import signin_runner
    rows = db.q("SELECT * FROM tasks WHERE business_id=? AND list='question' AND category='browser_handoff' AND "
                f"(status='open' OR (status='answered' OR status='dismissed' AND answer=?) AND updated_at>=?) AND {SIDE_BROWSER_SQL} "
                "ORDER BY status='open' DESC, updated_at DESC, id DESC LIMIT 1", (bid, signin_runner.WORDS["settled"], since))
    return rows[0] if rows and rows[0]["status"] != "open" else None


def side_page_done(bid: str, task: dict) -> None:
    b = db.business(bid) or {}
    run = db.q1("SELECT kind FROM runs WHERE id=?", (task.get("run_id"),)) or {}
    if b.get("status") != "needs_user" or run.get("kind") not in ("subtask", "publish") or waited_question(bid):
        return
    if parked_on(b, task["title"]) or task.get("category") == "browser_handoff" and waits_for_browser(last_main(bid)):
        main = last_main(bid)
        said = BROWSER_DONE.format(title=task["title"])
        if main:
            _answered_goes_on(b, main, said)
        else:
            resume(bid, said, who="the app")


def run_question(bid: str, run_id: str | None) -> dict | None:
    if not run_id:
        return None
    return db.q1("SELECT * FROM tasks WHERE business_id=? AND run_id=? AND list='question' AND status='open' "
                 "ORDER BY id DESC LIMIT 1", (bid, run_id))


def waited_question(bid: str) -> dict | None:
    dw = diagnosis_wait(db.business(bid))
    if dw:
        t = db.q1("SELECT * FROM tasks WHERE id=? AND business_id=? AND list='question' AND status='open'",
                  (dw["question"], bid))
        if t:
            return t
    last = last_main(bid)
    blocked = bool(last and last.get("signal") == "blocked")
    own = run_question(bid, last["id"]) if blocked else None
    if own:
        return own
    if blocked:
        from . import browser_link
        front = browser_link.front_question(bid)
        if front:
            return front
    own_sql, args = own_question_sql()
    q = db.q1(f"SELECT * FROM tasks WHERE business_id=? AND list='question' AND status='open' AND {own_sql} "
              "AND (COALESCE(created_by,'')!='agent' OR ?) ORDER BY id DESC LIMIT 1", (bid, *args, int(blocked)))
    return q or open_main_question(bid)


WAY_ON_CATEGORIES = ("", "robot_stuck")
WAY_ON_ACTIONS = {"rework": "Rework", "simplify": "Simplify"}
WAY_ON_WORDS = {
    "answer": "{action} — the robot started again at “{stage}”",
    "put_away": "(put away by the app: the {action} of {at} started the robot again at “{stage}” — this question no "
                "longer applies)",
    "event": "question #{id} “{title}” is answered by the {action}: the robot started again at “{stage}”",
}


def way_on_questions(bid: str, before: float | None = None) -> list[dict]:
    rows = db.q("SELECT id, title, created_at FROM tasks WHERE business_id=? AND list='question' AND status='open' "
                "AND COALESCE(created_by,'')='supervisor' AND COALESCE(ref,'')='' AND COALESCE(category,'') IN "
                f"({','.join('?' * len(WAY_ON_CATEGORIES))}) ORDER BY id", (bid, *WAY_ON_CATEGORIES))
    return [r for r in rows if before is None or float(r["created_at"] or 0) <= before]


def way_on_words(key: str, action: str, stage: str, **kw: Any) -> str:
    return WAY_ON_WORDS[key].format(action=WAY_ON_ACTIONS.get(action, action.capitalize()),
                                    stage=prompts.STAGE_TITLES.get(stage, stage), **kw)


def answer_way_on(bid: str, action: str, stage: str, who: str, before: float) -> list[int]:
    words = way_on_words("answer", action, stage)
    done = []
    for q in way_on_questions(bid, before):
        if codex_runner.claim("UPDATE tasks SET status='answered', answer=?, answered_by=?, answer_seen=1, "
                              "updated_at=? WHERE id=? AND status='open'", (words, who, time.time(), q["id"])):
            done.append(q["id"])
            events.emit("supervisor", way_on_words("event", action, stage, id=q["id"], title=q["title"][:160]),
                        business_id=bid)
    if done:
        events.state(bid, "tasks")
    return done



WAIT_WORDS = {
    "handoff": "The robot handed you the browser — it waits until you give it back",
    "session": "The robot waits for you in its browser — start the session when you have a few minutes",
    "stopped": "The robot is stopped until you answer",
    "no_next_menu": "Nothing runs until you answer: no next menu is scheduled",
    "monitoring": "The robot cannot watch {what} until you answer",
    "resources": "Every robot is stopped until machine resources are freed — your answer picks how",
    "portfolio": "{what} cannot be placed until you answer",
    "menu": "{what} cannot reach a trade until you answer",
    "checklist": "Needed now — the business waits on you",
    "agent": "The agent is opening this account. The card says when it needs you",
    "account": "The agent that opens the account waits for your answer. Everything else goes on",
    "agent_access": "The agent is getting this access. The card says when it needs you",
    "agent_access_steps": "Your steps for this access serve this task too",
    "account_access": "The access waits for your step on this card. Everything else goes on",
    "code": "The agent waits for the code the website sent you. Type it on this card: it is good for a few minutes only",
    "exit_price": "Set this price on the venue — the exit system computed it (Execute tab)",
    "earlier_menu": "From an earlier menu — may no longer apply",
    "before_menus": "From before the first menu — may no longer apply",
    "side": "Only a side robot waits for this answer",
    "elsewhere": "The robot waits on something else — this question can wait",
    "goes_on": "The robot goes on meanwhile — answer when you can",
    "later": "Nothing waits for this answer — answer when you can",
    "archived": "The business is archived — nothing waits for this; an answer is kept until you unarchive it",
}
WAIT_BLOCKING = ("handoff", "session", "stopped", "no_next_menu", "monitoring", "resources", "portfolio", "menu",
                 "checklist", "exit_price", "code")
CHECKLIST_NOW = ("registration", "register_need", "execution")
STALE_ITEM = ("earlier_menu", "before_menus")
PLACING_STAGES = ("execute", "monitor")
VAULT_CATEGORY = "vault"
_OPTIONAL = re.compile(r"\s*[(\[]?optional\b", re.I)


def optional_item(title: str | None) -> bool:
    return bool(_OPTIONAL.match(title or ""))


_DEADLINE = re.compile(r"\bbefore\s+(?:(\d{4}-\d{2}-\d{2})[ T])?(\d{1,2}):(\d{2})(?::(\d{2}))?\s*(?:UTC|Z)\b", re.I)
_DAY_AFTER = re.compile(r"\s*,?\s*(?:on\s+)?(?:\d{4}-\d{2}-\d{2}|\d{1,2}\s+[a-z]{3}|tomorrow|today|tonight|"
                        r"next\b|(?:mon|tue|wed|thu|fri|sat|sun)[a-z]*\b|(?:jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|"
                        r"dec)[a-z]*\s+\d)", re.I)


def item_deadline(title: str | None, created_at: float | None) -> float | None:
    m = _DEADLINE.search(title or "")
    if not m:
        return None
    day, hh, mm, ss = m.group(1), int(m.group(2)), int(m.group(3)), int(m.group(4) or 0)
    if hh > 23 or mm > 59 or ss > 59 or (not day and _DAY_AFTER.match((title or "")[m.end():])):
        return None
    import calendar
    if day:
        try:
            y, mo, d = (int(x) for x in day.split("-"))
            return float(calendar.timegm((y, mo, d, hh, mm, ss, 0, 0, 0)))
        except (ValueError, OverflowError):
            return None
    if created_at is None:
        return None
    t = time.gmtime(float(created_at))
    at = float(calendar.timegm((t.tm_year, t.tm_mon, t.tm_mday, hh, mm, ss, 0, 0, 0)))
    return at if at >= float(created_at) else at + 86400.0



def ready_portfolios(bid: str) -> list[dict]:
    """The portfolios waiting to be placed (portfolio.READY), oldest first: [{id, created_at, menu_at}] — menu_at is when its menu opened (None without one)."""
    from . import portfolio
    marks = ",".join("?" for _ in portfolio.READY)
    return db.q(f"SELECT t.id, t.created_at, m.created_at menu_at FROM trades t LEFT JOIN menus m ON m.id=t.menu_id "
                f"WHERE t.business_id=? AND t.status IN ({marks}) ORDER BY t.id", (bid, *portfolio.READY))


ASKED_ENDED = {"expired": "which expired", "cancelled": "which was cancelled",
               "reverted": "which was not placed after all"}
ASKED_PLACED = "which was placed since"


def asked_about(bid: str, ids: list[int]) -> dict[int, dict]:
    if not ids:
        return {}
    marks = ",".join("?" for _ in ids)
    out: dict[int, dict] = {}
    for r in db.q("SELECT q.id qid, t.id, t.status FROM tasks q JOIN runs r ON r.id=q.run_id JOIN trades t ON "
                  "t.business_id=q.business_id AND t.created_at>=COALESCE(r.started_at, r.created_at) AND "
                  "t.created_at<=q.created_at AND (r.ended_at IS NULL OR t.created_at<=r.ended_at) "
                  f"WHERE q.business_id=? AND q.id IN ({marks}) AND COALESCE(q.ref,'')='' ORDER BY t.id", (bid, *ids)):
        out[r["qid"]] = {"id": r["id"], "status": r["status"]}
    return out


def asked_about_line(p: dict | None) -> str:
    from . import portfolio
    st = (p or {}).get("status") or ""
    if not p or st in portfolio.READY:
        return ""
    what = ASKED_ENDED.get(st) or (ASKED_PLACED if st in (*portfolio.LIVE, "settled", "closed") else
                                   f"which is {portfolio.SHORT.get(st, st or 'gone')} now")
    return f"asked about portfolio #{p['id']}, {what}"


def menu_times(bid: str) -> dict:
    from . import menus
    marks = ",".join("?" for _ in menus.CLOSED)
    r = db.q1(f"SELECT MIN(created_at) first, MAX(created_at) newest, MAX(CASE WHEN status IN ({marks}) THEN "
              "created_at END) finished FROM menus WHERE business_id=?", (*menus.CLOSED, bid)) or {}
    return {k: r.get(k) for k in ("first", "newest", "finished")}


def item_menu(created_at: float | None, ready: list[dict], times: dict) -> str:
    first = times.get("first")
    if created_at is None or first is None:
        return "current"
    since = min(float(r["menu_at"] or r["created_at"]) for r in ready) if ready else times.get("newest")
    if since is None or float(created_at) >= float(since):
        return "current"
    return "earlier_menu" if float(created_at) >= float(first) else "before_menus"


def menu_bound(t: dict) -> bool:
    return t.get("category") == "execution" and not t.get("ref") and not t.get("vault_name") \
        and not optional_item(t.get("title"))


def stale_item(bid: str, t: dict) -> str:
    if not menu_bound(t):
        return ""
    times = menu_times(bid)
    if times["first"] is None:
        return ""
    kind = item_menu(t.get("created_at"), ready_portfolios(bid), times)
    return kind if kind in STALE_ITEM else ""


def earlier_menu_items(b: dict) -> list[dict]:
    rows = [t for t in db.q("SELECT id, title, created_at, created_by FROM tasks WHERE business_id=? AND "
                            "list='checklist' AND status='open' AND category='execution' AND "
                            "COALESCE(vault_name,'')='' AND COALESCE(ref,'')='' ORDER BY id", (b["id"],))
            if not optional_item(t["title"])]
    if not rows:
        return []
    times = menu_times(b["id"])
    if times["first"] is None:
        return []
    ready = ready_portfolios(b["id"])
    fin = times["finished"]
    out = []
    for t in rows:
        kind = item_menu(t["created_at"], ready, times)
        if kind in STALE_ITEM:
            out.append({"id": t["id"], "title": t["title"], "created_at": t["created_at"], "wait": kind,
                        "wait_label": WAIT_WORDS[kind], "created_by": t["created_by"],
                        "before_last_finished": fin is not None and float(t["created_at"]) < float(fin)})
    return out


def question_waits(b: dict | None, rows: list[dict], facts: dict | None = None) -> dict[int, dict]:
    """{task id: {blocking, wait, wait_label}} for the OPEN questions and checklist items among `rows` (anything else is left out) — all of business `b`, or machine-wide ones when `b` is None."""
    from . import flags, menus, schedule, watch
    facts = dict(facts or {})
    bid = (b or {}).get("id")
    rows = [t for t in rows if t.get("status") == "open" and t.get("list") in ("question", "checklist")]
    lack = [t["id"] for t in rows if b and not ("vault_name" in t and "created_at" in t and "created_by" in t
                                                and "holds" in t and ("options" in t or not str(t.get("ref") or "")
                                                                      .startswith("menu:")))]
    more = {r["id"]: r for r in db.q(f"SELECT id, vault_name, created_at, created_by, title, options, holds FROM tasks "
                                     f"WHERE id IN ({','.join('?' for _ in lack)})", lack)} if lack else {}

    def col(t, key):
        return t[key] if key in t else (more.get(t["id"]) or {}).get(key)

    def fact(key, read):
        if key not in facts:
            facts[key] = read()
        return facts[key]

    def waited():
        q = waited_question(bid) if b["status"] == "needs_user" else None
        return q["id"] if q else None

    def ready():
        return ready_portfolios(bid)

    def ready_ids():
        return [r["id"] for r in fact("ready", ready)]

    def times():
        return menu_times(bid)

    def open_menu():
        marks = ",".join("?" for _ in menus.OPEN)
        return db.q1(f"SELECT id, seq FROM menus WHERE business_id=? AND status IN ({marks}) ORDER BY seq DESC "
                     "LIMIT 1", (bid, *menus.OPEN))

    def handoff():
        return bool(db.q1("SELECT id FROM tasks WHERE business_id=? AND list='question' AND status='open' AND "
                          "category='browser_handoff' LIMIT 1", (bid,)))

    def active():
        return bool(active_runs(bid))

    def next_menu():
        try:
            return schedule.next_label(b)
        except Exception:
            return None

    def rest() -> str:
        return "elsewhere" if b["status"] == "needs_user" else \
            "goes_on" if b["status"] in ("running", "waiting_data") else "later"

    def plain_about(tid: int) -> dict | None:
        return fact("asked_about", lambda: asked_about(bid, [
            r["id"] for r in rows if r.get("list") == "question" and not r.get("ref") and not r.get("category")
            and not col(r, "vault_name")])).get(tid)

    def by_agent():
        from . import registration
        return registration.card_waits(t["id"] for t in rows if t.get("id"))

    out: dict[int, dict] = {}
    for t in rows:
        lst, cat, ref = t.get("list"), t.get("category") or "", t.get("ref") or ""
        kind, what, held = "", "", []
        if b and b["status"] != "archived" and t["id"] in fact("by_agent", by_agent):
            kind = fact("by_agent", by_agent)[t["id"]]
        elif lst == "checklist":
            if b and b["status"] != "archived" and cat == "execution" and ref.startswith("exit:"):
                kind = "exit_price"
            elif cat == "execution" and ref.startswith("exit-content:"):
                pass
            elif b and b["status"] != "archived" and cat in CHECKLIST_NOW and not optional_item(t.get("title")) \
                    and not col(t, "vault_name"):
                old = item_menu(col(t, "created_at"), fact("ready", ready), fact("menu_times", times)) \
                    if cat == "execution" and not ref else ""
                if old in STALE_ITEM:
                    kind = old
                elif b["status"] == "needs_user" or fact("handoff", handoff) or fact("ready_ids", ready_ids):
                    kind = "checklist"
        elif cat == "browser_handoff" and not (b and b["status"] == "archived"):
            kind = "handoff"
        elif cat == "browser_session" and not (b and b["status"] == "archived"):
            kind = "session"
        elif b is None:
            kind = "resources" if cat == "resources" else MACHINE_WAIT_KINDS.get(cat, "later")
        elif b["status"] == "archived":
            kind = "archived"
        elif b["status"] == "needs_user" and t["id"] == fact("waited", waited):
            kind = "stopped"
        elif cat == "instrument":
            kind = rest()
        elif cat == "exit":
            kind = rest()
        elif cat == "process":
            kind = rest()
        elif cat == "agent_runtime":
            kind = "stopped" if b["status"] == "needs_user" else rest()
        elif cat == "register_ask":
            kind = "account"
        elif cat in member_tasks.CATEGORIES and not ref.startswith("portfolio:"):
            kind = "stopped" if b["status"] == member_tasks.STOPS.get(cat) else rest()
        elif cat == schedule.CATEGORY:
            kind = "no_next_menu" if (b["stage"] == "monitor" and b["status"] == "running" and flags.run_on(b)
                                      and fact("next_menu", next_menu) is None
                                      and not fact("active", active)) else rest()
        elif cat == "monitoring":
            kind, what = "monitoring", menus.ref_label(ref, lower=True) or "a portfolio"
        elif cat == SUBTASK_CATEGORY:
            kind = "side"
        elif cat == VAULT_CATEGORY or col(t, "vault_name"):
            kind = rest()
        else:
            if ref.startswith("portfolio:"):
                n = ref.split(":", 1)[1]
                if n.isdigit() and int(n) in fact("ready_ids", ready_ids):
                    kind, what, held = "portfolio", f"Portfolio #{n}", [int(n)]
            elif ref.startswith("menu:"):
                om = fact("open_menu", open_menu)
                if om and ref == f"menu:{om['id']}" and watch.menu_trade_trigger(
                        {"title": col(t, "title"), "options": col(t, "options"), "holds": col(t, "holds")}):
                    kind, what = "menu", f"Menu #{om['seq']}"
            elif b["stage"] in PLACING_STAGES and col(t, "holds") not in ("nothing", "robot"):
                asked, ids = col(t, "created_at"), fact("ready_ids", ready_ids)
                if ids and asked is not None and not (col(t, "created_by") == "agent" and plain_about(t["id"])):
                    ids = [r["id"] for r in fact("ready", ready) if float(asked) >= float(r["created_at"] or 0)]
                if ids:
                    kind, what, held = "portfolio", (f"Portfolio #{ids[0]}" if len(ids) == 1 else
                                                     "Portfolios " + ", ".join(f"#{i}" for i in ids[:4])
                                                     + (" …" if len(ids) > 4 else "")), list(ids)
            kind = kind or rest()
        label = WAIT_WORDS[kind].format(what=what) if kind else ""
        if label and b and b["status"] != "archived" and lst == "question" and not ref and not cat \
                and not col(t, "vault_name"):
            then = asked_about_line(plain_about(t["id"]))
            if then:
                label += f" ({then})"
        out[t["id"]] = {"blocking": kind in WAIT_BLOCKING, "wait": kind.partition("_access")[0], "wait_label": label, "portfolios": held,
                        "what": what}
    return out


def portfolio_holds(b: dict | None, facts: dict | None = None) -> dict[int, list[dict]]:
    if not b or b.get("status") in (None, "archived") or not b.get("stage"):
        return {}
    facts = dict(facts or {})
    try:
        if facts.get("ready") is None:
            facts["ready"] = ready_portfolios(b["id"])
        if not facts["ready"]:
            return {}
        rows = db.q("SELECT * FROM tasks WHERE business_id=? AND list='question' AND status='open' ORDER BY id",
                    (b["id"],))
        waits = question_waits(b, rows, facts) if rows else {}
    except Exception as e:
        events.emit("error", f"what holds the portfolios failed: {type(e).__name__}: {e}", business_id=b["id"])
        return {}
    out: dict[int, list[dict]] = {}
    for t in rows:
        for pid in (waits.get(t["id"]) or {}).get("portfolios") or []:
            out.setdefault(int(pid), []).append(t)
    return out


def requeue_waited_question(bid: str, ref: str, why: str) -> int | None:
    b = db.business(bid)
    if not b or b["status"] != "needs_user" or open_main_question(bid):
        return None
    last = last_main(bid)
    if not last or last.get("signal") != "blocked" or run_question(bid, last["id"]):
        return None
    q = db.q1("SELECT * FROM tasks WHERE business_id=? AND run_id=? AND list='question' AND ref=? AND "
              "status='dismissed' ORDER BY id DESC LIMIT 1", (bid, last["id"], ref))
    if not q:
        return None
    opts = [o for o in (db.jload(q.get("options"), []) or []) if isinstance(o, str)]
    body = re.sub(r"\s*\(menu #\d+ closed\)\s*$", "", q.get("body") or "").strip()
    tid = ask(bid, q["title"], body=f"{why} before you answered.\n\n{body}".strip(),
              options=[*opts, *[o for o in ("Continue", "Pause") if o not in opts]], run_id=last["id"])
    events.emit("supervisor", f"{why} while the business waited on your answer to “{q['title'][:160]}” — asked "
                              "again as the business's own question", business_id=bid, run_id=last["id"])
    return tid


def queue_main(b: dict, prompt: str, *, title: str, resume: bool = False, member: bool = False,
               initiated_by: str | None = None, meta: dict | None = None, runtime: str = "") -> str:
    """Queue the business's next main run — or return the main run already queued or running: one main run per business."""
    return _queue_main(b, prompt, title=title, resume=resume, member=member, initiated_by=initiated_by, meta=meta,
                       runtime=runtime)[0]


def _who_meta(member: bool, initiated_by: str | None = None) -> dict | None:
    m = {**({"member": True} if member else {}), **({"initiated_by": initiated_by} if initiated_by else {})}
    return m or None


def _queue_main(b: dict, prompt: str, *, title: str, resume: bool = False, member: bool = False,
                thread: str | None = None, initiated_by: str | None = None, meta: dict | None = None,
                runtime: str = "") -> tuple[str, bool]:
    """(run id, created)."""
    from . import flags, runtimes
    with db._write_lock:
        active = main_active(b["id"])
        if active:
            return active["id"], False
        cur = db.business(b["id"]) or b
        if cur["status"] == "archived":
            return "", False
        if cur["stage"] in flags.RUN_STAGES and not flags.run_on(cur):
            flags.hold(cur, f"“{title}”", run={"prompt": prompt, "title": title, "resume": resume, "member": member})
            return "", False
        if cur["meta"].get("run_hold"):
            db.merge_meta(cur["id"], run_hold=None)
        if thread:
            return codex_runner.new_run(b["id"], kind="main", title=title, prompt=prompt, stage=b["stage"],
                                        thread_id=thread, meta=_who_meta(member, initiated_by)), True
        prev = last_main(b["id"]) if resume else None
        owner = (runtimes.thread_owner(prev["thread_id"]) or prev.get("runtime") or "hyperc") if prev else ""
        same_stage = bool(prev and prev["thread_id"] and prev["stage"] == b["stage"])
        thread = prev["thread_id"] if same_stage and owner == runtimes.effective(b) else None
        if thread:
            from . import cost_structure
            if (cur.get("meta") or {}).get("costs_fresh_thread") == thread or (
                    cur["stage"] in ("collect", "assemble") and cost_structure.stale_thread(cur, thread)):
                thread = None
                db.merge_meta(cur["id"], costs_fresh_thread=None)
        if thread and (cur.get("risk_brief") or (cur.get("meta") or {}).get("risk_fresh_thread")):
            from . import risk_step
            if (cur.get("meta") or {}).get("risk_fresh_thread") == thread or (
                    cur["stage"] in ("collect", "assemble") and risk_step.stale_thread(cur, thread)):
                thread = None
                db.merge_meta(cur["id"], risk_fresh_thread=None)
        if thread and cur["stage"] == "assemble" and (db.jload(prev.get("meta"), {}) or {}).get("risk_step") \
                and not (meta or {}).get("risk_step"):
            thread = None
        if same_stage and thread is None and "memory/MEMORY.md" not in prompt:
            prompt = codex_runner.FRESH_PREFIX + prompt
        fix = (db.jload(prev.get("meta"), {}) or {}).get("portfolio_fix") if thread else None
        if fix and not member and title not in (STEER_TITLE, AGENT_STEER_TITLE):
            meta = {"portfolio_fix": fix, **(meta or {})}
        run_meta = {**(_who_meta(member, initiated_by) or {}), **(meta or {})} or None
        return codex_runner.new_run(b["id"], kind="main", title=title, prompt=prompt, stage=b["stage"],
                                    thread_id=thread, meta=run_meta, **({"runtime": runtime} if runtime else {})), True


def replace_main(bid: str, prompt: str, *, title: str, reason: str, resume: bool = True, member: bool = True,
                 initiated_by: str | None = None, meta: dict | None = None) -> str:
    """The member's own main run (an instruction, Simplify, Rework) replaces whatever main run is active: that one is stopped first."""
    rid = ""
    try:
        from . import risk_step
        risk_step.on_replaced(bid)
    except Exception:
        pass
    for _ in range(3):
        for r in active_runs(bid, ("main",)):
            codex_runner.stop(r["id"], reason)
        rid, created = _queue_main(db.business(bid), prompt, title=title, resume=resume, member=member,
                                   initiated_by=initiated_by, meta=meta)
        if created:
            break
    return rid


def queue_subtask(b: dict, role: str, title: str, prompt: str, *, kind: str = "subtask",
                  member: bool = False, meta: dict | None = None) -> str | None:
    """Queue a side run of `role` (None: one of that role is queued or works already)."""
    meta = {**({"member": True} if member else {}), **(meta or {})}
    if role == business_repair.IMPROVE:
        return business_repair.feature_job(b, prompt, meta)
    same = [r for r in active_runs(b["id"], ("subtask", "publish")) if r["role"] == role]
    if same:
        from . import offpeak
        if offpeak.background({"meta": meta}) or \
                not all(r["status"] == "queued" and offpeak.background(r) for r in same):
            return None
        for r in same:
            if codex_runner.stop_if_active(r["id"], f"replaced by “{title}”, which does its work now"):
                events.emit("supervisor", f"“{r['title']}” is not started: “{title}” does its work now",
                            business_id=b["id"], run_id=r["id"])
        if any(r["role"] == role for r in active_runs(b["id"], ("subtask", "publish"))):
            return None
    return codex_runner.new_run(b["id"], kind=kind, role=role, title=title, prompt=prompt, stage=b["stage"],
                                meta=meta or None)


def answers_since(bid: str, run_id: str | None = None) -> list[dict]:
    """The member's answers no robot has read yet, oldest first — each marked read: exactly the ones returned (an answer that arrives meanwhile waits for the next reader)."""
    from . import answer_router
    rows = db.q("SELECT id, title, answer, answered_by, routed, category FROM tasks WHERE business_id=? AND "
                "list='question' AND status='answered' AND answer_seen=0 ORDER BY updated_at, id", (bid,))
    rows = [r for r in rows if answer_router.handed(r, run_id)]
    if rows:
        db.x(f"UPDATE tasks SET answer_seen=1 WHERE id IN ({','.join('?' * len(rows))})", [r["id"] for r in rows])
    return [{k: r[k] for k in ("id", "title", "answer", "answered_by")} for r in rows]


HELD_ROWS_MAX = 200
EXCLUDED_SHOWN = 50


def stage_context(b: dict, steer: str | None = None, by: str | None = None) -> dict:
    from . import menus
    ctx: dict[str, Any] = {"answers": answers_since(b["id"]), "steer": steer,
                           "kit_changed": b["meta"].get("kit_changed") or []}
    if steer and by and not caller.is_member(by):
        ctx["steer_by"] = by
    try:
        menu = menus.stage_context(b)
    except Exception as e:
        events.emit("error", f"the current menu could not be added to the prompt: {e}", business_id=b["id"])
        menu = {}
    if menu:
        ctx["menu"] = menu
    if b["stage"] in ("discover", "collect") and b["meta"].get("variant_steer"):
        ctx["variant_steer"] = b["meta"]["variant_steer"]
    if b["stage"] in ("collect", "assemble"):
        from . import applicability
        try:
            ctx.update(applicability.stage_context(b))
        except Exception as e:
            events.emit("error", f"the applicability checks could not be added to the prompt: {e}", business_id=b["id"])
    if b["stage"] == "execute":
        _execute_context(b, ctx)
    _costs_context(b, ctx)
    _risk_context(b, ctx)
    if b["stage"] == "fit":
        caps = account.capabilities()
        if not caps["p34"]:
            ctx["fit_hint"] = "This install has no P34 access: `hcb p34 fit` scores with the local naive model."
        elif caps.get("free_key"):
            ctx["fit_hint"] = ("This install has a FREE P34 key: real fits only on the supported playground markets "
                               "(named in the business description); elsewhere use `hcb p34 fit --mock`. A "
                               "`free_key_limit` refusal is not a table defect — tell the member, do not rebuild.")
    return ctx


COST_CHECKS = {
    "collect": ("Collect data's labels: every label's realized profit and the Sales fees net exactly these costs, each "
                "carried once (unit_cost, Sales.unit_fee, the profit formula); where the data shows other costs, `hcb "
                "costs discrepancy --what \"…\"` — the member decides; never change the table here."),
    "execute": ("Execute's cart: price it with these costs; a fee, shipping or tax at checkout that differs → `hcb "
                "costs discrepancy --what \"…\"` (and the pick left out as `cost_unknown` or `unprofitable` when it "
                "no longer pays)."),
    "monitor": ("this Operate pass: compare the settled positions' real fees, shipping, returns and write-offs with "
                "the table — a difference → `hcb costs discrepancy --what \"…\"`; all in line → `hcb costs checked "
                "--note \"…\"` (at most once a week)."),
}


def _costs_context(b: dict, ctx: dict) -> None:
    try:
        from . import cost_structure
        st = b["stage"]
        if st == "discover":
            ctx["cost_step"] = cost_structure.step_pending(b)
        if st in COST_CHECKS:
            block = cost_structure.prompt_block(b, why=COST_CHECKS[st])
            if block:
                ctx["costs"] = block
        if st in ("collect", "monitor"):
            line = cost_structure.refresh_line(b)
            if line:
                ctx["costs_refresh"] = line
    except Exception as e:
        events.emit("error", f"the cost structure could not be added to the prompt: {e}", business_id=b["id"])


def _cycle_menu(b: dict) -> dict | None:
    """This cycle's menu: the open one, else the newest (at execute it may have closed: no trade, expired)."""
    from . import menus
    return menus.current(b["id"]) or menus.latest(b["id"])


def _execute_context(b: dict, ctx: dict) -> None:
    from . import attempts, label_issues, ledger
    bid = b["id"]
    m = _cycle_menu(b)
    if m:
        f = db.q1("SELECT * FROM fits WHERE business_id=? AND menu_id=? AND status='done' ORDER BY submitted_at DESC "
                  "LIMIT 1", (bid, m["id"]))
    else:
        f = latest_fit(bid, status="done")
    try:
        held = {str(k): h for k, h in (ledger.held(b) or {}).items()}
    except Exception as e:
        events.emit("error", f"the held items could not be read for the execute prompt: {e}", business_id=bid)
        held = {}
    if f:
        sel = p34.selection(f)
        ctx["fit_id"] = f["id"]
        rows: list[dict] = []
        marks: dict[str, dict] = {}
        picked = (attempts._selection(f["id"]) or {}).get("rows") or []
        try:
            from . import held_net
            for r in held_net.preview(b, [{"key": r.get("key"), "qty": r.get("qty"), "profit": r.get("profit")}
                                          for r in picked]):
                marks[str(r.get("key"))] = r
                if len(rows) < HELD_ROWS_MAX:
                    rows.append({**r, "held": True, "label": f"held: {r.get('by') or 'held'}"})
        except Exception as e:
            events.emit("error", f"the held units could not be counted for the execute prompt: {e}", business_id=bid)
            for r in picked if held else ():
                h = held.get(str(r.get("key")))
                if h and len(rows) < HELD_ROWS_MAX:
                    rows.append({"key": r.get("key"), "qty": r.get("qty"), "profit": r.get("profit"), "held": True,
                                 "why": h.get("why"), "label": h.get("label")})
            marks = {str(r["key"]): {} for r in rows}
        ctx["fit_summary"] = {**{k: v for k, v in sel.items() if k != "selected"},
                              "selected": [{**r, "held": True,
                                            **{k: marks[str(r.get("key"))][k] for k in ("held_units", "to_order")
                                               if k in marks[str(r.get("key"))]}}
                                           if str(r.get("key")) in marks else r for r in sel["selected"][:60]]}
        if rows:
            ctx["held_rows"] = rows
    if m and held:
        ex = [{"key": str(e.get("key")), "why": held[str(e.get("key"))].get("why"),
               "label": held[str(e.get("key"))].get("label")}
              for e in m.get("excluded") or [] if isinstance(e, dict) and str(e.get("key")) in held][:EXCLUDED_SHOWN]
        if ex:
            ctx["excluded"] = ex
    try:
        defects = label_issues.execute_context(b)
    except Exception as e:
        events.emit("error", f"the open data defects could not be added to the execute prompt: {e}", business_id=bid)
        defects = []
    if defects:
        ctx["defects_open"] = defects
    if f:
        from . import portfolio_review
        words = portfolio_review.execute_words(b, f)
        if words:
            ctx["portfolio_review"] = words


def _retry_budget(bid: str, key: str) -> bool:
    """Count one automatic retry; False once the bounded budget is spent."""
    b = db.business(bid)
    n = int(b["meta"].get(key, 0)) + 1
    db.merge_meta(bid, **{key: n})
    return n <= int(safety.setting("max_auto_retries"))



TABLES_CHANGED = "the tables changed after the last successful validate — validate again"


def tables_changed_after_validate(b: dict) -> dict | None:
    lv = b["meta"].get("last_validate") or {}
    if not lv.get("ok"):
        return None
    folder = pathlib.Path(b["folder"])
    files = [(p.stat().st_mtime, p.name) for n in ("menus", "current_menu", "sales") if (p := p34.table_path(folder, n))]
    if not files:
        return None
    at, name = max(files)
    if at <= float(lv.get("at") or 0) + 1:
        return None
    return {"file": f"data/{name}", "at": at, "validate_at": float(lv.get("at") or 0)}


def _risk_context(b: dict, ctx: dict) -> None:
    try:
        if not b.get("risk_brief") and b.get("stage") not in ("discover", "collect") \
                and not (b.get("meta") or {}).get("risk_admit_refused"):
            return
        from . import risk_step
        got = risk_step.context(b)
        if got:
            ctx["risk"] = got
    except Exception as e:
        events.emit("error", f"the risk strategy could not be added to the prompt: {e}", business_id=b["id"])


def exit_check(b: dict) -> tuple[bool, str]:
    folder = pathlib.Path(b["folder"])
    ds = db.q1("SELECT * FROM data_status WHERE business_id=?", (b["id"],)) or {}
    st = b["stage"]
    if st == "discover":
        disc = folder / "research" / "discovery.md"
        if not disc.exists() or disc.stat().st_size < 200:
            return False, "research/discovery.md is missing or nearly empty"
        if not ds.get("reported"):
            return False, "no data-collection status reported yet (`hcb status data --file research/status.json`: JSON with phase \"discovery\" and the sources)"
        from . import applicability
        ok, missing = applicability.gate(b, "discover")
        if not ok:
            return False, missing
        from . import scheme
        ok, missing = scheme.gate(b)
        if not ok:
            return False, missing
        from . import calc_budget
        ok, missing = calc_budget.gate(b)
        if not ok:
            return False, missing
        from . import instrument
        ok, missing = instrument.gate(b)
        if not ok:
            return False, missing
        from . import cost_structure
        ok, missing = cost_structure.gate(b)
        if not ok:
            return False, missing
        from . import risk_step
        ok, missing = risk_step.paths_gate(b)
        if not ok:
            return False, missing
    elif st == "collect":
        if not ds.get("reported"):
            return False, "no valid data-collection status reported (hcb status data)"
        n = db.q1("SELECT COUNT(*) n FROM collectors WHERE business_id=? AND status='active'", (b["id"],))["n"]
        if n == 0 and not b["meta"].get("no_collectors_reason"):
            return False, "no collector registered (hcb collector add) and no reason recorded why none can run"
        from . import labels
        rep = labels.latest(b["id"])
        if (not rep or labels.blocker(rep) == "method") and (b.get("meta") or {}).get("risk_admit_refused"):
            from . import risk_step
            if risk_step.admission_gate(b):
                return False, risk_step.GATE
        if not rep:
            return False, ("no labels report yet (step 2: `hcb labels report` — how the outcomes were obtained; zero "
                           "labels with a plan is a valid report)")
        if labels.blocker(rep) == "method":
            return False, labels.METHOD_EXIT
        from . import applicability
        ok, missing = applicability.gate(b, "collect")
        if not ok:
            return False, missing
        from . import risk_step
        ok, missing = risk_step.gate(b)
        if not ok:
            return False, missing
    elif st == "assemble":
        lv = b["meta"].get("last_validate") or {}
        if not lv.get("ok"):
            return False, "`hcb p34 validate` has not passed on the assembled tables"
        newest = max([p.stat().st_mtime for n in ("menus", "current_menu", "sales")
                      if (p := p34.table_path(folder, n))] or [0])
        if tables_changed_after_validate(b):
            return False, TABLES_CHANGED
        from . import menus
        m = menus.current(b["id"])
        if m and menus.operating(b):
            cm = p34.table_path(folder, "current_menu") or p34.table_path(folder, "menus")
            if not cm or cm.stat().st_mtime <= float(m["created_at"]):
                return False, f"the current menu was not rebuilt for menu #{m['seq']} (data/current_menu.*)"
        at = float((m or {}).get("meta", {}).get("reassembled_at") or 0)
        if at:
            if float(lv.get("at") or 0) <= at:
                return False, f"menu #{m['seq']} was stepped back — rebuild it and `hcb p34 validate` again"
            if newest <= at:
                return False, f"menu #{m['seq']} was stepped back — no table changed since (rebuild data/current_menu.*)"
        from . import applicability
        ok, missing = applicability.gate(b, "assemble")
        if not ok:
            return False, missing
        _kind, held = _fit_held(b)
        if held:
            return False, held
    elif st == "fit":
        f = stage_fit(b)
        if not f:
            return False, "no P34 fit was submitted at this stage"
        if f["status"] in p34.LIVE:
            return False, f"P34 fit {f['id']} is still running"
        if f["status"] != "done":
            return False, f"P34 fit {f['id']} failed ({f.get('error_code') or 'see its feedback'})"
        if not f.get("handled_at"):
            return False, f"the result of P34 fit {f['id']} was not handed to the supervisor yet"
    elif st == "execute":
        from . import test_trades
        since = stage_entered_at(b)
        m = _cycle_menu(b)
        n = db.q1("SELECT COUNT(*) n FROM trades WHERE business_id=? AND (created_at>=? OR (menu_id IS NOT NULL "
                  f"AND menu_id=?)) AND {test_trades.not_test_sql()}", (b["id"], since, (m or {}).get("id")))["n"]
        if not n:
            if m and m["status"] in ("no_trade", "expired") and float(m["closed_at"] or 0) >= since:
                return True, f"no trade this cycle: {(m.get('note') or m['status'])[:200]}"
            return False, "no trade proposed for this menu (hcb trade propose), nor `hcb menu no-trade`"
    if st in ("collect", "assemble"):
        from . import instrument
        ok, missing = instrument.gate(b, st)
        if not ok:
            return False, missing
    if st in ("discover", "collect", "assemble"):
        from . import business_change
        ok, missing = business_change.gate(b)
        if not ok:
            return False, missing
    return True, ""



JUDGE_TOOLS = [
    llm.tool("advance", "The stage goal is met; move to the next stage.",
             {"summary": {"type": "string", "description": "one sentence for the member"}}),
    llm.tool("continue_stage", "Not finished; give the robot its next concrete instruction.",
             {"instruction": {"type": "string", "description": "imperative and specific"}}),
    llm.tool("reread_docs", "The robot thinks it cannot proceed; have it re-read the market documentation first.",
             {"reason": {"type": "string"}}),
    llm.tool("ask_user", "Only the member can unblock this; ask in plain English.",
             {"question": {"type": "string"}, "explanation": {"type": "string"}}),
    llm.tool("wait_for_data", "Nothing usable can be traded yet; collection must continue first.",
             {"explanation": {"type": "string"}}),
]


SUPERVISOR_SAYS = "From the app's supervisor (not the member's words; what the member said before it counts first):\n"


def _member_said(b: dict) -> dict:
    try:
        from . import watch
        said = [(float(s["at"] or 0), {"instruction": s["text"][:600]}) for s in watch.steers(b["id"]) if s["by"] == "the member"]
        for t in db.q("SELECT title, answer, updated_at FROM tasks WHERE business_id=? AND list='question' AND status='answered' AND "
                      "category IN ('', 'applicability') AND answered_by='the member' ORDER BY updated_at DESC LIMIT 4", (b["id"],)):
            said.append((float(t["updated_at"] or 0), {"question": str(t["title"])[:200], "answer": watch._scrub_clip(t["answer"], 300)}))
    except Exception:
        return {}
    said.sort(key=lambda x: -x[0])
    return {"member_said_newest_first": [x for _, x in said[:6]],
            "member_said_note": "What the member decided (what they sell, at what price, what is online) stands: the robot works with "
                                "it; only the member changes it."} if said else {}


def judge(b: dict, run: dict, check_ok: bool, missing: str) -> tuple[str, dict]:
    msgs = db.q("SELECT text FROM events WHERE run_id=? AND kind IN ('message','error') ORDER BY id DESC LIMIT 6", (run["id"],))
    cmds = db.q("SELECT text FROM events WHERE run_id=? AND kind='command' ORDER BY id DESC LIMIT 12", (run["id"],))
    system = ("You supervise a coding robot that operates one business. You pick exactly one next action for it; you "
              "never do the work. Doctrine: the fastest path to a first real trade on a pipeline that passes the P34 "
              "applicability checks. Prefer continue_stage with a "
              "precise instruction; ask_user only for decisions or credentials only the member has. Never advance "
              "when the deterministic exit check failed. A run that stopped only because the market, a source "
              "or a step is regulated, gated or licensed gets continue_stage (AGENTS.md hard rule 12), not ask_user, "
              "whether member_attests_regulated_authorization is true or false.")
    facts: dict[str, Any] = {}
    if b["stage"] == "collect":
        try:
            from . import risk_step
            note = risk_step.judge_note(b)
            if note:
                facts["stage_context"] = [note]
        except Exception:
            pass
    user = json.dumps({
        "business": b["name"], "market": b["market_id"], "stage": b["stage"],
        "stage_goal": prompts.STAGE_GOALS.get(b["stage"]), "exit_check": {"passed": check_ok, "missing": missing},
        **facts, **_member_said(b),
        "member_attests_regulated_authorization": safety.regulated_authorized(),
        "run_signal": run.get("signal"), "run_signal_reason": run.get("signal_reason"), "run_summary": run.get("summary"),
        "run_status": run.get("status"), "run_error": (run.get("error") or "")[:1500],
        "last_messages_newest_first": [m["text"][:1500] for m in msgs],
        "last_commands_newest_first": [c["text"][:300] for c in cmds],
    }, default=str)
    try:
        name, args = llm.pick_action(system, user, JUDGE_TOOLS, source="supervisor", business_id=b["id"], run_id=run["id"])
    except (llm.BudgetExhausted, llm.Paced):
        raise
    except Exception as e:
        events.emit("error", f"supervisor judge unavailable ({e}); using the default rule", business_id=b["id"])
        name, args = ("advance", {"summary": run.get("summary") or ""}) if check_ok else \
            ("continue_stage", {"instruction": f"Finish the stage: {missing}"})
    if name == "advance" and not check_ok:
        name, args = "continue_stage", {"instruction": f"Not finished: {missing}. Do that, then `hcb done`."}
    llm.log_decision(b["id"], "supervisor", name, args, run["id"])
    return name, args



def deciding(bid: str) -> bool:
    """The supervisor is deciding on this business's finished main run right now."""
    with _deciding_lock:
        return bid in _deciding


def on_run_finished(run_id: str, *, replay: bool = False) -> None:
    """The supervisor's decision on a finished run."""
    run = db.q1("SELECT * FROM runs WHERE id=?", (run_id,))
    if not run or not run["business_id"]:
        return
    from . import item_investigations
    if item_investigations.is_run(run):
        events.state(run["business_id"], "runs")
        return
    try:
        from . import browser
        if not replay:
            browser.run_ended(run["business_id"], run_id)
    except Exception as e:
        print(f"[orchestrator] browser not told the run ended: {e}", flush=True)
    mine = False
    if run["kind"] == "main":
        with _deciding_lock:
            mine = run["business_id"] not in _deciding
            _deciding.add(run["business_id"])
    try:
        _on_run_finished(run, replay=replay)
    finally:
        if mine:
            with _deciding_lock:
                _deciding.discard(run["business_id"])
    if run["kind"] == "main" and mine:
        from . import answer_router
        answer_router.pickup(run["id"])
    elif run["kind"] in ("subtask", "publish"):
        replay_kept_answers(db.q1("SELECT * FROM runs WHERE id=?", (run_id,)) or run)


def _on_run_finished(run: dict, *, replay: bool) -> None:
    from . import item_investigations
    if item_investigations.is_run(run):
        events.state(run["business_id"], "runs")
        return
    b = db.business(run["business_id"])
    if not b:
        return
    businesses.reload_description_from_disk(b["id"], run=run)
    try:
        from . import descriptions
        cur = db.business(b["id"]) or b
        if cur.get("status") != "needs_user":
            descriptions.apply_waiting(cur)
    except Exception as e:
        events.emit("error", f"the robot's description proposal could not be applied at the run's end: {e}",
                    business_id=b["id"])
    rmeta = db.jload(run.get("meta"), {})
    if run["kind"] == "subtask" and (run.get("role") or "").startswith("cart_pay:"):
        from . import autopay
        autopay.after_run(b, run)
        if rmeta.get("budget_error") and not replay:
            enter_budget_pause(f"the LLM provider refused for budget: {(run.get('error') or '')[:200]}")
        elif rmeta.get("plan_error") and not replay:
            from . import robot_models
            robot_models.plan_hold(b["id"], run.get("model"))
        elif rmeta.get("paced_error") and not replay:
            from . import pacing
            pacing.hold(b["id"])
        elif run["status"] != "stopped" and (reason := safety.run_limit(run)):
            from . import robot_limits
            robot_limits.hold_business(b["id"], reason)
        return
    if run["kind"] == "subtask" and (run.get("role") or "").partition(":")[0] == "register":
        from . import registration
        registration.after_run(b, run)
        if rmeta.get("budget_error") and not replay:
            enter_budget_pause(f"the LLM provider refused for budget: {(run.get('error') or '')[:200]}")
        elif rmeta.get("plan_error") and not replay:
            from . import robot_models
            robot_models.plan_hold(b["id"], run.get("model"))
        elif rmeta.get("paced_error") and not replay:
            from . import pacing
            pacing.hold(b["id"])
        elif run["status"] != "stopped" and (reason := safety.run_limit(run)):
            from . import robot_limits
            robot_limits.hold_business(b["id"], reason)
        return
    if rmeta.get("budget_error") and not replay:
        _decide_later(b, run)
        enter_budget_pause(f"the LLM provider refused for budget: {(run.get('error') or '')[:200]}")
        return
    if rmeta.get("plan_error") and not replay:
        from . import robot_models, routine_model
        if not routine_model.refused(run["id"]):
            robot_models.plan_hold(b["id"], run.get("model"))
            nb = db.business(b["id"]) or b
            _decide_later(nb, run, held=robot_models.WORDS["held"] if nb["status"] == "needs_user" else None)
            return
        if not run.get("signal"):
            return
    if rmeta.get("paced_error") and not replay:
        from . import pacing
        pacing.hold(b["id"])
        return
    if run["status"] == "stopped":
        return
    if b["status"] == "archived":
        _decide_later(b, run)
        return
    if b["status"] in (*PAUSES, "limited"):
        _decide_later(b, run)
        return
    if reason := safety.run_limit(run):
        from . import robot_limits
        robot_limits.hold_business(b["id"], reason)
        _decide_later(b, run)
        return
    if run["kind"] == "main":
        if b["meta"].get("decision_pending"):
            db.merge_meta(b["id"], decision_pending=None)
        if replay and (rmeta.get("budget_error") or rmeta.get("plan_error")) and not run.get("signal"):
            from . import portfolio_review
            if portfolio_review.stale_fix(b, run):
                continue_business(b["id"], who="The token budget was replenished" if rmeta.get("budget_error") else
                                  "The robot model can run now")
                return
        if replay and rmeta.get("budget_error") and not run.get("signal"):
            from . import risk_step
            queue_main(b, "The token budget was replenished; continue where you left off.",
                       title=f"{prompts.STAGE_TITLES.get(b['stage'], b['stage'])} · resumed", resume=True,
                       **risk_step.retry_kw(run, b))
            return
        if replay and rmeta.get("plan_error") and not run.get("signal"):
            from . import risk_step
            queue_main(b, PLAN_RESUMED, title=f"{prompts.STAGE_TITLES.get(b['stage'], b['stage'])} · resumed",
                       resume=True, **risk_step.retry_kw(run, b))
            return
        if rmeta.get("upstream_error") and run["status"] == "failed" and not run.get("signal"):
            upstream_backoff(b, run)
            return
        if b["meta"].get("upstream_failures"):
            db.merge_meta(b["id"], **OUTAGE_OVER)
    elif run["kind"] in ("subtask", "publish"):
        if rmeta.get("upstream_error") and run["status"] == "failed" and not run.get("signal") \
                and side_outage_backoff(b, run):
            return
        _side_outage_over(b["id"], run)
    try:
        if run["kind"] == "subtask":
            _after_subtask(b, run)
        elif run["kind"] == "main":
            db.merge_meta(b["id"], main_runs=int(b["meta"].get("main_runs", 0)) + 1)
            decide_after_main(db.business(b["id"]), run)
    except llm.BudgetExhausted as e:
        enter_budget_pause(str(e))
    except llm.Paced:
        from . import pacing
        pacing.hold(b["id"])
        _decide_later(db.business(b["id"]) or b, run)
    except Exception:
        events.emit("error", "supervisor error:\n" + traceback.format_exc()[-2000:], business_id=b["id"])


PLAN_RESUMED = ("The robot model this business uses now can run (the member chose another one, or their plan covers "
                "it); continue where you left off.")


def _decide_later(b: dict, run: dict, *, held: str | None = None) -> None:
    if run["kind"] == "main":
        db.merge_meta(b["id"], decision_pending=run["id"])
        if not held and b["status"] == "limited" and (b.get("meta") or {}).get("paced"):
            from . import pacing
            held = pacing.WORDS["decide_later"]
        fit_held = safety.fit_cap_held(b.get("status_reason")) if b["status"] == "limited" else ""
        held = held or {"limited": f"waiting for {fit_held}" if fit_held else "at its daily limit", "paused": "paused",
                        "archived": "archived"}.get(b["status"], "paused for the whole install")
        events.emit("supervisor", f"the robot's run ended while the business is {held} — the supervisor decides on "
                                  "it when the business continues", business_id=b["id"], run_id=run["id"])


def run_pending_decision(bid: str) -> bool:
    """Make the decision a pause held back, once: only while no main run is active and that run is still the business's latest main run — otherwise it is out of date and dropped."""
    with db._write_lock:
        b = db.business(bid)
        rid = ((b or {}).get("meta") or {}).get("decision_pending")
        if not rid:
            return False
        db.merge_meta(bid, decision_pending=None)
    last = last_main(bid)
    if main_active(bid) or not last or last["id"] != rid:
        return False
    events.emit("supervisor", "deciding now on the robot run that ended during the pause", business_id=bid, run_id=rid)
    on_run_finished(rid, replay=True)
    return True


def outage_words(rid: str | None) -> dict:
    from . import runtimes
    rt = runtimes.get(rid or "hyperc")
    own = bool(rt and rt.own_account and not rt.usage)
    provider = f"the model provider of your own {rt.name} account" if own else "HyperC's model provider"
    return {"provider": provider, "Provider": provider[:1].upper() + provider[1:],
            "costs": "this uses no retry allowance" if own else "this uses neither your balance nor its retry allowance"}


def _outage_hours(since: float) -> str:
    h = max(0.0, time.time() - float(since)) / 3600
    return f"{h:.1f} hours" if h < 10 else f"{h:.0f} hours"


OUTAGE_OVER = {"upstream_failures": 0, "upstream_retry_at": None, "upstream_since": None, "upstream_last_at": None}


def _outage_streak(n: int, since: Any, last: Any, now: float) -> tuple[int, float]:
    since, last = float(since or 0), float(last or since or 0)
    if n > 0 and since and now - last <= UPSTREAM_STREAK_GAP_S:
        return n + 1, since
    return 1, now


def upstream_backoff(b: dict, run: dict | None = None) -> None:
    m, now = b["meta"], time.time()
    n, since = _outage_streak(int(m.get("upstream_failures") or 0), m.get("upstream_since"), m.get("upstream_last_at"),
                              now)
    if n > 1 and now - since >= UPSTREAM_GIVE_UP_S:
        _outage_lasted(b, run, n, since)
        return
    wait = UPSTREAM_BACKOFF_MINUTES[min(n, len(UPSTREAM_BACKOFF_MINUTES)) - 1]
    db.merge_meta(b["id"], upstream_failures=n, upstream_retry_at=now + wait * 60, upstream_since=since,
                  upstream_last_at=now)
    events.emit("supervisor", f"model provider unavailable (failure {n}) — retrying in {wait} min", business_id=b["id"],
                run_id=(run or {}).get("id"))
    if b["status"] == "running":
        set_status(b["id"], "running", f"model provider unavailable — retrying in {wait} min")
    if n == 1:
        w = outage_words((run or {}).get("runtime"))
        db.notify(b["id"], "warn", f"“{b['name']}”: {w['provider']} is temporarily unavailable. The robot "
                                   f"retries automatically; {w['costs']}.")


def _outage_lasted(b: dict, run: dict | None, n: int, since: float) -> None:
    bid = b["id"]
    db.merge_meta(bid, **OUTAGE_OVER)
    w, lasted = outage_words((run or {}).get("runtime")), _outage_hours(since)
    err = [l for l in ((run or {}).get("error") or "").splitlines() if l.strip()]
    events.emit("supervisor", f"model provider unavailable for {lasted} ({n} failed tries) — the automatic retries "
                              "stop; the member decides", business_id=bid, run_id=(run or {}).get("id"))
    if b["stage"] == "monitor":
        idle(b, f"the Operate pass could not reach the model provider for {lasted}")
        db.notify(bid, "warn", f"“{b['name']}”: {w['provider']} has been unavailable for {lasted}, so the robot's "
                               "Operate pass was given up. Nothing is lost — the next scheduled menu runs as planned.")
        return
    if b["status"] not in ("running", "needs_user"):
        db.notify(bid, "warn", f"“{b['name']}”: {w['provider']} has been unavailable for {lasted}; the robot's "
                               "automatic retries stopped. Resume the business once the provider is back.")
        return
    why = f"{OUTAGE_PARKED}{lasted}"
    set_status(bid, "needs_user", why)
    q = open_main_question(bid)
    if not q or q["title"] != UPSTREAM_GAVE_UP:
        ask(bid, UPSTREAM_GAVE_UP, body=(
            f"{w['Provider']} has not answered the robot for {lasted}: every run since "
            f"{time.strftime('%H:%M UTC', time.gmtime(since))} failed after the agent's own retries ({n} tries, the "
            f"waits growing to {UPSTREAM_BACKOFF_MINUTES[-1]} minutes). The robot did nothing wrong and {w['costs']}. "
            "Retry when the provider is back — the robot continues where it stopped, and retries by itself again if "
            "the outage goes on. If other robots work meanwhile, it may be this one conversation that fails: "
            "simplify the approach — the robot starts afresh, in a new conversation, from the smallest approach "
            "that can trade. Or pause the business."
            + (f"\n\nThe last error: {err[-1][:400]}" if err else "")),
            options=["Retry", "Simplify the approach", "Pause"])
    db.notify(bid, "warn", f"“{b['name']}”: {why} — it waits for you.")


OUTAGE_PROBE_EVERY_S = 15 * 60
OUTAGE_RECOVERED_BY = "the HyperC supervisor (the model provider answers again)"
OUTAGE_PARKED = "the model provider has been unavailable for "
_outage_probe = {"at": 0.0, "busy": False}


def provider_answered_since(since: float, runtime: str | None = None) -> bool:
    from . import runtimes
    rt = runtime or "hyperc"
    if db.q1("SELECT 1 FROM runs WHERE COALESCE(NULLIF(runtime,''),'hyperc')=? AND created_at>? AND "
             "(COALESCE(tokens_in,0)>0 OR COALESCE(tokens_out,0)>0) LIMIT 1", (rt, since)):
        return True
    r = runtimes.get(rt)
    if r is not None and r.own_account:
        return False
    return bool(db.q1("SELECT 1 FROM usage WHERE ts>? AND COALESCE(tokens_out,0)>0 AND source!='agent-own' LIMIT 1",
                      (since,)))


def _probe_provider() -> None:
    """One tiny call to HyperC's provider (metered as any: a usage row — the proof provider_answered_since reads)."""
    try:
        llm.chat([{"role": "user", "content": "Reply with the single word: ok"}], max_tokens=8, source="supervisor",
                 timeout=45, tries=1)
    except Exception:
        pass
    finally:
        _outage_probe["busy"] = False


def _maybe_probe(now: float) -> None:
    if _outage_probe["busy"] or now - _outage_probe["at"] < OUTAGE_PROBE_EVERY_S:
        return
    _outage_probe.update(at=now, busy=True)
    threading.Thread(target=_probe_provider, daemon=True, name="outage-probe").start()


def _outage_question_run(t: dict) -> dict | None:
    return db.q1("SELECT * FROM runs WHERE business_id=? AND ended_at IS NOT NULL AND ended_at<=? "
                 "ORDER BY ended_at DESC LIMIT 1", (t["business_id"], float(t["created_at"]) + 5))


def check_outage_recovered(now: float | None = None) -> list[int]:
    from . import runtimes
    now = now or time.time()
    done, probe = [], False
    for t in db.q("SELECT * FROM tasks WHERE list='question' AND status='open' AND created_by='supervisor' AND "
                  "title IN (?, ?) ORDER BY id", (UPSTREAM_GAVE_UP, STALLED)):
        b = db.business(t["business_id"]) if t["business_id"] else None
        if not b or b["status"] != "needs_user":
            continue
        w = waited_question(b["id"])
        if not w or w["id"] != t["id"]:
            continue
        run = _outage_question_run(t)
        if t["title"] == STALLED and not (run and silent_run(run)):
            continue
        rt = (run or {}).get("runtime") or "hyperc"
        if not provider_answered_since(float(t["created_at"]), rt):
            r = runtimes.get(rt)
            probe = probe or not (r is not None and r.own_account)
            continue
        if not codex_runner.claim("UPDATE tasks SET status='answered', answer='Retry', answered_by=?, answer_seen=0, "
                                  "updated_at=? WHERE id=? AND status='open'", (OUTAGE_RECOVERED_BY, now, t["id"])):
            continue
        events.emit("supervisor", f"the model provider answers again — “{t['title']}” is answered Retry by the "
                                  "supervisor; the robot continues where it stopped", business_id=b["id"])
        db.notify(b["id"], "info", f"“{b['name']}”: the model provider answers again, so the robot continues where it "
                                   f"stopped (its question “{t['title']}” was answered Retry for you).",
                  task_id=t["id"])
        try:
            act_on_answer(b["id"], t["title"], "Retry", who=OUTAGE_RECOVERED_BY)
        except Exception:
            events.emit("error", "resuming after the provider outage failed:\n" + traceback.format_exc()[-1500:],
                        business_id=b["id"])
        events.state(b["id"], "tasks")
        done.append(t["id"])
    for b in db.q("SELECT * FROM businesses WHERE status='needs_user' AND status_reason LIKE ?", (OUTAGE_PARKED + "%",)):
        b = db.business(b["id"]) or b
        w = waited_question(b["id"])
        if w and w["title"] in (UPSTREAM_GAVE_UP, STALLED):
            continue
        since = float(b["meta"].get("status_at") or 0)
        rt = (last_main(b["id"]) or {}).get("runtime") or "hyperc"
        if not since or not provider_answered_since(since, rt):
            r = runtimes.get(rt)
            probe = probe or not (r is not None and r.own_account)
            continue
        events.emit("supervisor", "the model provider answers again — the business the outage parked is resumed; "
                                  "its open question stays yours", business_id=b["id"])
        db.notify(b["id"], "info", f"“{b['name']}”: the model provider answers again, so the robot continues where "
                                   "it stopped.")
        try:
            resume(b["id"], OUTAGE_RESUME, who=OUTAGE_RECOVERED_BY)
        except Exception:
            events.emit("error", "resuming after the provider outage failed:\n" + traceback.format_exc()[-1500:],
                        business_id=b["id"])
    if probe:
        _maybe_probe(now)
    return done


_SIDE_SUFFIX = re.compile(r"( · (retry|nudged|continued|resumed after a restart|resumed after a memory stop))+$")


def _side_title(run: dict) -> str:
    """A side robot's task title without the supervisor's suffixes (an outage retry, a nudge, a hand-off)."""
    return _SIDE_SUFFIX.sub("", run.get("title") or "") or (run.get("role") or "")


def _side_work(run: dict) -> str:
    text = f"{_side_title(run)}\n{without_run_blocks(run.get('prompt') or '').strip()}"
    return hashlib.sha256(text.encode()).hexdigest()[:16]


def _side_key(side: dict, run: dict) -> str | None:
    """The outage record (meta.upstream_side) `run` belongs to: the run it records, that run's retry, or a run of the same conversation (a nudge, the member's answer)."""
    for key, e in side.items():
        if isinstance(e, dict) and (run["id"] in (e.get("run"), e.get("retry"))
                                    or (run.get("thread_id") and e.get("thread") == run["thread_id"])):
            return key
    return None


def _side_outage_over(bid: str, run: dict) -> None:
    """A side robot's run ended for another reason than an outage: the outage record it belongs to (_side_key) is over — its retry count starts afresh."""
    side = ((db.business(bid) or {}).get("meta") or {}).get(UPSTREAM_SIDE) or {}
    if not isinstance(side, dict) or _side_key(side, run) is None:
        return
    with db._write_lock:
        side = dict(((db.business(bid) or {}).get("meta") or {}).get(UPSTREAM_SIDE) or {})
        key = _side_key(side, run)
        if key is not None:
            side.pop(key)
            db.merge_meta(bid, **{UPSTREAM_SIDE: side})


def side_outage_backoff(b: dict, run: dict) -> bool:
    from . import senior
    role = run.get("role") or ""
    if not role or senior.fix_of(run) or role == "senior_review":
        return False
    if ends_here(run):
        events.emit("supervisor", f"model provider unavailable — the “{_side_title(run)}” robot is not retried: "
                                  f"{not_resumed(run)}", business_id=b["id"], run_id=run["id"])
        return False
    now, title = time.time(), _side_title(run)
    with db._write_lock:
        side = dict((db.business(b["id"]) or b)["meta"].get(UPSTREAM_SIDE) or {})
        key = _side_key(side, run)
        prev = side[key] if key is not None else {}
        n, since = _outage_streak(int(prev.get("n") or 0), prev.get("since"), prev.get("last"), now)
        lasted = n > 1 and now - since >= UPSTREAM_GIVE_UP_S
        if key is None:
            key = role if role not in side else f"{role} · {run['id']}"
        if lasted:
            side.pop(key, None)
        else:
            wait = UPSTREAM_BACKOFF_MINUTES[min(n, len(UPSTREAM_BACKOFF_MINUTES)) - 1]
            side[key] = {"role": role, "run": run["id"], "thread": run.get("thread_id") or prev.get("thread"),
                         "work": prev.get("work") or _side_work(run), "title": title, "n": n, "since": since,
                         "last": now, "at": now + wait * 60}
        db.merge_meta(b["id"], **{UPSTREAM_SIDE: side})
    if lasted:
        w = outage_words(run.get("runtime"))
        events.emit("supervisor", f"model provider unavailable for {_outage_hours(since)} — the “{title}” robot is "
                                  f"given up after {n} tries", business_id=b["id"], run_id=run["id"])
        db.notify(b["id"], "warn", f"“{b['name']}”: {w['provider']} has been unavailable for {_outage_hours(since)}, "
                                   f"so the robot's “{title}” run was given up after {n} tries. Start it again once "
                                   "the provider is back; the business's own robot goes on as usual.")
        return False
    events.emit("supervisor", f"model provider unavailable (failure {n}) — the “{title}” robot retries in {wait} min",
                business_id=b["id"], run_id=run["id"])
    if role == "diagnosis":
        events.state(b["id"], "fits")
    return True


OUTAGE_RESUME = "The model provider was unavailable for a while; continue exactly where you left off."


def _side_replaced(b: dict, run: dict, e: dict) -> bool:
    role = e.get("role") or run["role"]
    thread, work = e.get("thread") or run["thread_id"], e.get("work") or _side_work(run)
    return any(role == "diagnosis" or (thread and r["thread_id"] == thread) or _side_work(r) == work
               for r in db.q("SELECT id, role, title, prompt, thread_id FROM runs WHERE business_id=? AND role=? AND "
                             "id!=? AND created_at>?", (b["id"], role, run["id"], float(run["created_at"] or 0))))


def side_retries_due(b: dict) -> list[str]:
    side = b["meta"].get(UPSTREAM_SIDE)
    if not isinstance(side, dict) or not side:
        return []
    now, queued, changed = time.time(), [], False
    with db._write_lock:
        side = dict((db.business(b["id"]) or b)["meta"].get(UPSTREAM_SIDE) or {})
        due = sorted(((k, e if isinstance(e, dict) else {}) for k, e in side.items()
                      if not isinstance(e, dict) or (e.get("at") and float(e["at"]) <= now)),
                     key=lambda ke: float(ke[1].get("at") or 0))
        if not due:
            return []
        busy = {r["role"] for r in active_runs(b["id"], ("subtask", "publish"))}
        for key, e in due:
            role = e.get("role") or key
            run = db.q1("SELECT * FROM runs WHERE id=?", (e.get("run") or "",))
            if not run or _side_replaced(b, run, e) or (role == "diagnosis" and b["stage"] != "fit") \
                    or ends_here({"role": role}):
                side.pop(key, None)
                changed = True
                continue
            if role in busy:
                continue
            meta = db.jload(run.get("meta"), {}) or {}
            prompt = OUTAGE_RESUME if run["thread_id"] else without_run_blocks(run.get("prompt") or "")
            rid = codex_runner.new_run(
                b["id"], kind=run["kind"], role=role, title=_side_title(run) + " · retry",
                prompt=prompt, stage=run["stage"] or b["stage"], thread_id=run["thread_id"],
                runtime=(run.get("runtime") or "") if run["thread_id"] else "", parent_run=run["id"],
                meta={**{k: meta[k] for k in OUTAGE_RETRY_KEEPS if meta.get(k)}, "outage_retry_of": run["id"]})
            side[key] = {**e, "at": None, "retry": rid}
            busy.add(role)
            changed = True
            queued.append((rid, _side_title(run)))
        if changed:
            db.merge_meta(b["id"], **{UPSTREAM_SIDE: side})
    for rid, title in queued:
        events.emit("supervisor", f"the “{title}” robot is retried after the model provider's outage",
                    business_id=b["id"], run_id=rid)
    if queued:
        events.state(b["id"], "runs")
    return [rid for rid, _ in queued]


def outage_state(b: dict, now: float | None = None) -> dict | None:
    """The business's provider-outage waits as facts (the state review's snapshot): the main run's (failures in a row, since when, retry in s) and each side robot's."""
    now = now or time.time()
    m = b["meta"]
    side = {key: {"role": e.get("role") or key, "title": e.get("title"), "run": e.get("run"),
                  "failures": int(e.get("n") or 0), "retry_in_s": int(float(e["at"]) - now) if e.get("at") else None,
                  "since_s": int(now - float(e.get("since") or now))}
            for key, e in (m.get(UPSTREAM_SIDE) or {}).items() if isinstance(e, dict)}
    main = int(m.get("upstream_failures") or 0)
    if not main and not side:
        return None
    return {"main": {"failures": main, "since_s": int(now - float(m.get("upstream_since") or now)),
                     "retry_in_s": int(float(m["upstream_retry_at"]) - now) if m.get("upstream_retry_at") else None}
            if main else None,
            "side": side, "gives_up_after_s": UPSTREAM_GIVE_UP_S}


def upstream_waiting(b: dict, now: float | None = None) -> bool:
    return float((b.get("meta") or {}).get("upstream_retry_at") or 0) > (time.time() if now is None else now)


def _upstream_retry_due(b: dict) -> bool:
    """True while a provider-outage wait is pending (the tick does nothing else for this business); on expiry, resume the main run once."""
    at = b["meta"].get("upstream_retry_at")
    if not at:
        return False
    if time.time() < float(at):
        return True
    db.merge_meta(b["id"], upstream_retry_at=None)
    last = last_main(b["id"])
    if last and last.get("stage") and last["stage"] != b["stage"] and not main_active(b["id"]):
        events.emit("supervisor", "the provider-outage retry of “" + prompts.STAGE_TITLES.get(last["stage"], last["stage"])
                    + "” is dropped — the business is at “" + prompts.STAGE_TITLES.get(b["stage"], b["stage"])
                    + "” now", business_id=b["id"])
        set_status(b["id"], "running")
        if b["stage"] in ("fit", "monitor"):
            return False
        start_stage(db.business(b["id"]) or b)
        return True
    set_status(b["id"], "running")
    if not main_active(b["id"]):
        from . import risk_step
        queue_main(db.business(b["id"]), OUTAGE_RESUME, title=retry_title(b["stage"], run=last), resume=True,
                   **risk_step.retry_kw(last, db.business(b["id"]) or b))
    return True


SUBTASK_QUESTION_ROLES = ("data_request", "schedule", "positions", "portfolio_monitor", "portfolio_cancel")
SUBTASK_QUESTION_ROLES = (*SUBTASK_QUESTION_ROLES, "cart_resize")
SUBTASK_QUESTION_ROLES = (*SUBTASK_QUESTION_ROLES, "instrument")
SUBTASK_QUESTION_ROLES = (*SUBTASK_QUESTION_ROLES, "exit")
SUBTASK_QUESTION_ROLES = (*SUBTASK_QUESTION_ROLES, "costs")
PROCESS_ROLES = ("process", "process_fix", "process_talk")
SUBTASK_QUESTION_ROLES = (*SUBTASK_QUESTION_ROLES, *PROCESS_ROLES)
SUBTASK_QUESTION_ROLES = (*SUBTASK_QUESTION_ROLES, "register")
SUBTASK_QUESTION_ROLES = (*SUBTASK_QUESTION_ROLES, "listings")


RESTART_RESUMED_ROLES = ("diagnosis", "research_execution", "refresh_status", "improve", "memory", "scheme",
                         "data_request", "schedule", "positions", "portfolio_monitor", "portfolio_cancel",
                         "cart_resize", "investigation", "instrument", "exit", "costs", *PROCESS_ROLES, "listings")
RESTART_RESUMES_MAX = 2
RESTART_RESUME_PROMPT = "You were interrupted by an app restart; continue exactly where you left off."


def cut_lead(run: dict) -> str:
    if not codex_runner.memory_stopped(run):
        return "You were interrupted by an app restart"
    return ("You were stopped because the memory that the robots on this machine share ran out — not your fault (run "
            "commands that need much memory through `hcb ram run`)")


def resumes_after_restart(run: dict) -> bool:
    """The stop event and restart recovery share this policy."""
    if not resumable(run):
        return False
    if run.get("kind") == "main":
        return True
    if run.get("kind") != "subtask":
        return False
    if run.get("role") == "label_revision":
        meta = db.jload(run.get("meta"), {}) or {}
        return bool(meta.get("member") and meta.get("labels"))
    return (run.get("role") or "").partition(":")[0] in RESTART_RESUMED_ROLES


def resume_side(b: dict, run: dict) -> str | None:
    if run.get("status") != "interrupted" or run.get("signal") or run.get("kind") != "subtask":
        return None
    if not resumes_after_restart(run):
        return None
    meta = db.jload(run.get("meta"), {}) or {}
    if run.get("role") == "label_revision":
        from . import labels
        with labels._queue_lock:
            bid = b["id"]
            st = labels.state(bid)
            if st["run_id"] != run["id"] or st["run_judged"] or not st["run_at"]:
                return None
            if labels.base_refusal(db.business(bid), scheduled=False):
                return None
            if not meta.get("app_stop") and db.q1("SELECT 1 FROM label_reports WHERE business_id=? AND at>=? LIMIT 1",
                                                  (bid, st["run_at"])):
                return None
            rid = _resume_side(b, run, meta)
            if rid:
                labels._set_state(bid, run_id=rid)
            return rid
    return _resume_side(b, run, meta)


def _resume_side(b: dict, run: dict, meta: dict) -> str | None:
    role = run["role"]
    base, _, oid = role.partition(":")
    n, cut = int(meta.get("restart_resumes") or 0), codex_runner.cut_words(run)
    if n >= RESTART_RESUMES_MAX:
        events.emit("supervisor", f"the “{_side_title(run)}” robot {cut} again — not resumed a {n + 1}th time",
                    business_id=b["id"], run_id=run["id"])
        return None
    moot = None
    if db.q1("SELECT id FROM runs WHERE business_id=? AND role=? AND id!=? AND (status IN ('queued','running') OR "
             "created_at>?) LIMIT 1", (b["id"], role, run["id"], float(run.get("created_at") or 0))):
        moot = "another robot of its kind does that work"
    elif base == "diagnosis":
        f = latest_fit(b["id"])
        if b["stage"] != "fit" or not f or f["status"] != "failed" or f.get("error_code") == "fit_canceled" \
                or float(f.get("submitted_at") or 0) > float(run.get("created_at") or 0):
            moot = "the fit it diagnosed is no longer the business's way on"
    elif base == "cart_resize":
        from . import portfolio
        t = portfolio._row(int(oid)) if oid.isdigit() else None
        if not t or t["status"] not in portfolio.READY:
            moot = "its portfolio is no longer waiting to be placed"
    if moot:
        events.emit("supervisor", f"the “{_side_title(run)}” robot {cut} and is not resumed — {moot}",
                    business_id=b["id"], run_id=run["id"])
        return None
    title = f"{_side_title(run)} · {_resumed_after(run)}"
    prompt = f"{cut_lead(run)}; continue exactly where you left off." if run.get("thread_id") else \
        without_run_blocks(run.get("prompt") or "")
    keep = {k: meta[k] for k in (*OUTAGE_RETRY_KEEPS, "cart_how", "held_seen") if meta.get(k)}
    if role == "label_revision":
        keep.update({k: meta[k] for k in ("labels", "model_pin", "effort_pin") if meta.get(k)})
    paused = int(meta.get(PAUSED_AT_WORK) or 0)
    if paused:
        keep[PAUSED_AT_WORK] = paused
    if meta.get("app_stop") and n < APP_STOP_FREE_RESUMES and not (
            codex_runner.memory_stopped(run) and paused > APP_STOP_FREE_RESUMES):
        keep[WAS_WORKING] = True
    runtime = run.get("runtime") if run.get("thread_id") or role == "label_revision" else ""
    rid = codex_runner.new_run(b["id"], kind="subtask", role=role, title=title, prompt=prompt,
                               stage=run.get("stage") or b["stage"], thread_id=run.get("thread_id"),
                               runtime=runtime or "",
                               parent_run=run["id"],
                               meta={**keep, "restart_resume_of": run["id"], "restart_resumes": n + 1})
    events.emit("supervisor", f"the “{_side_title(run)}” robot {cut} — it is resumed", business_id=b["id"], run_id=rid)
    if base == "diagnosis":
        events.state(b["id"], "fits")
    return rid


DIAGNOSIS_WAITS = ("waiting_data", "no_usable_data")


def diagnosis_waits_for_data(b: dict, run: dict) -> bool:
    sig = run.get("signal")
    kind = (run.get("signal_reason") or "").split(":", 1)[0].strip()
    if sig != "blocked" or kind not in DIAGNOSIS_WAITS:
        return False
    b = db.business(b["id"]) or b
    if b["status"] != "running" or b["stage"] != "fit" or main_active(b["id"]):
        return False
    f = latest_fit(b["id"])
    if not f or not (f["status"] == "failed" or unfinished_empty(f)) or f.get("error_code") == "fit_canceled" \
            or float(f.get("submitted_at") or 0) > float(run.get("created_at") or 0):
        return False
    explain = (run.get("summary") or "").strip() or f"P34 fit {f['id'][:8]} needs more history than there is yet"
    enter_waiting_data(b, explain, reason=kind, retry=waiting_retry_at(b, run))
    events.emit("supervisor", f"the diagnosis of fit {f['id'][:8]} says P34 needs more data — the business waits "
                              "for it (no menu is re-assembled meanwhile)", business_id=b["id"], run_id=run["id"])
    events.state(b["id"], "fits")
    return True


DIAGNOSIS_ASKS = ("need_user", "cant")


def diagnosis_wait(b: dict | None) -> dict | None:
    dw = ((b or {}).get("meta") or {}).get("diagnosis_wait")
    if not isinstance(dw, dict) or not dw.get("run") or not dw.get("question") or b.get("stage") != "fit":
        return None
    if db.q1("SELECT 1 FROM runs WHERE business_id=? AND (kind='main' OR role='diagnosis') AND created_at>? LIMIT 1",
             (b["id"], float(dw.get("at") or 0))):
        return None
    f = latest_fit(b["id"], with_result=False)
    return dw if f and f["id"] == dw.get("fit") else None


def blocked_diagnosis(b: dict, f: dict) -> dict | None:
    run = db.q1("SELECT * FROM runs WHERE business_id=? AND role='diagnosis' AND created_at>=? ORDER BY created_at DESC "
                "LIMIT 1", (b["id"], float(f.get("submitted_at") or 0)))
    kind = ((run or {}).get("signal_reason") or "").split(":", 1)[0].strip()
    return run if run and run.get("signal") == "blocked" and kind in DIAGNOSIS_ASKS else None


def diagnosis_question(b: dict, run: dict, f: dict) -> dict | None:
    q = run_question(b["id"], run["id"])
    if q:
        return q
    from . import contract, descriptions
    cur = db.business(b["id"]) or b
    for mod in (descriptions, contract):
        try:
            p = mod.proposal_question(cur)
        except Exception:
            p = None
        if p and (p.get("holds") or "") == "robot":
            return p
    return db.q1("SELECT t.* FROM tasks t JOIN runs r ON r.id=t.run_id WHERE t.business_id=? AND t.list='question' "
                 "AND t.status='open' AND r.role='diagnosis' AND r.created_at>=? ORDER BY t.id DESC LIMIT 1",
                 (b["id"], float(f.get("submitted_at") or 0)))


def diagnosis_waits_for_member(b: dict, run: dict) -> str:
    sig = run.get("signal")
    kind = (run.get("signal_reason") or "").split(":", 1)[0].strip()
    if sig != "blocked" or kind not in DIAGNOSIS_ASKS:
        return ""
    b = db.business(b["id"]) or b
    bid = b["id"]
    if b["status"] != "running" or b["stage"] != "fit" or main_active(bid) or deciding(bid):
        return ""
    from . import menus
    if not menus.current(bid):
        return ""
    f = latest_fit(bid)
    if not f or not (f["status"] == "failed" or unfinished_empty(f)) or f.get("error_code") == "fit_canceled" \
            or float(f.get("submitted_at") or 0) > float(run.get("created_at") or 0):
        return ""
    if db.q1("SELECT id FROM runs WHERE business_id=? AND role='diagnosis' AND id!=? AND (status IN "
             "('queued','running') OR created_at>?) LIMIT 1", (bid, run["id"], float(run.get("created_at") or 0))):
        return ""
    q = diagnosis_question(b, run, f)
    if not q:
        ans = db.q1("SELECT * FROM tasks WHERE business_id=? AND run_id=? AND list='question' AND status='answered' "
                    "AND answer_seen=0 AND updated_at>=? ORDER BY updated_at DESC, id DESC LIMIT 1",
                    (bid, run["id"], float(run.get("started_at") or run.get("created_at") or 0)))
        if ans and ans["id"] != (db.jload(run.get("meta"), {}) or {}).get("diagnosis_answer"):
            db.merge_meta(bid, diagnosis_wait={"run": run["id"], "fit": f["id"], "question": ans["id"],
                                               "at": time.time()})
            if _diagnosis_continues(db.business(bid), None, "The question you asked was answered", None):
                return "continues"
            return ""
        explain = (run.get("summary") or run.get("signal_reason") or "").strip() or "The robot did not say why."
        tid = ask(bid, f"{run.get('title') or 'The fit’s diagnosis'}: the robot needs your input",
                  body=explain + "\n\nYour answer goes back to that robot, which continues with it — the P34 fit "
                                 "waits for it.", run_id=run["id"])
        q = db.q1("SELECT * FROM tasks WHERE id=?", (tid,))
    db.merge_meta(bid, diagnosis_wait={"run": run["id"], "fit": f["id"], "question": q["id"], "at": time.time()})
    set_status(bid, "needs_user", f"waiting for your answer: {q['title']}")
    events.emit("supervisor", f"the diagnosis of fit {f['id'][:8]} needs your answer to question #{q['id']} — the "
                              "business waits for it (no fit is sent meanwhile); the answer continues that diagnosis",
                business_id=bid, run_id=run["id"])
    events.state(bid, "fits")
    return "waits"


def diagnosis_went_on(task: dict, said: str) -> bool:
    bid = task.get("business_id")
    b = db.business(bid) if bid else None
    dw = diagnosis_wait(b)
    if not dw or dw.get("question") != task.get("id") or b["status"] != "needs_user":
        return False
    resume(bid, said, who=task.get("answered_by") or caller.MEMBER)
    return True


def _diagnosis_continues(b: dict, steer: str | None, who: str, by: str | None) -> str:
    bid = b["id"]
    with db._write_lock:
        dw = diagnosis_wait(db.business(bid))
        if not dw:
            return ""
        db.merge_meta(bid, diagnosis_wait=None)
    run = db.q1("SELECT * FROM runs WHERE id=?", (dw["run"],))
    if not run:
        return ""
    t = db.q1("SELECT * FROM tasks WHERE id=?", (dw["question"],)) or {}
    answered = t.get("status") == "answered" and bool(str(t.get("answer") or "").strip())
    head = ""
    if answered and str(t["answer"]).strip() not in (steer or ""):
        head = f"{prompts.answered(t.get('answered_by'), t.get('title') or '')}:\n> {str(t['answer']).strip()}\n\n"
    prompt = (head + f"{who}; continue the diagnosis where you left off." + prompts._steer(steer, by)
              + "\n\nDo what the fit still needs and send it again as your task says, then end with "
                "`hcb done --summary …` or `hcb blocked …`.")
    if not run.get("thread_id"):
        prompt = without_run_blocks(run.get("prompt") or "")[:8000] + "\n\n" + prompt
    title = re.sub(r"( · (answered|resumed))+$", "", run["title"] or "") + (" · answered" if answered else " · resumed")
    rid = codex_runner.new_run(bid, kind=run["kind"], role=run["role"], title=title, prompt=prompt,
                               stage=b["stage"], thread_id=run.get("thread_id"),
                               meta={"member": True, **({"diagnosis_answer": t["id"]} if answered else {})})
    if answered:
        db.x("UPDATE tasks SET answer_seen=1 WHERE id=?", (t["id"],))
    events.emit("supervisor", f"the “{run['title']}” robot continues — the business waited for you on question "
                              f"#{dw['question']}" + (", now answered" if answered else ""),
                business_id=bid, run_id=rid)
    events.state(bid, "fits")
    return "the fit's diagnosis continues with your answer" if answered else "the fit's diagnosis continues"


def diagnosis_carrying(bid: str) -> dict | None:
    return db.q1("SELECT * FROM runs WHERE business_id=? AND role='diagnosis' AND status IN ('queued','running') "
                 "ORDER BY created_at DESC LIMIT 1", (bid,))


def _after_subtask(b: dict, run: dict) -> None:
    from . import menus
    role = run["role"] or ""
    if role in business_repair.ROLES:
        return
    if role.partition(":")[0] == "register":
        from . import registration; registration.after_run(b, run)
        return
    if resume_side(b, run):
        return
    if role.startswith("cart_resize:"):
        from . import sizing; sizing.after_cart_run(b, run)
    if role.startswith("cart_pay:"):
        from . import autopay; autopay.after_run(b, run)
        return
    if role == "senior_review":
        return
    if role == "investigation":
        from . import investigation; investigation.after_run(b, run)
        return
    if role == "data_cleanup":
        from . import data_clean; data_clean.after_run(b, run)
        return
    if role == "diagnosis":
        f = db.q1("SELECT * FROM fits WHERE business_id=? AND diagnosis_side IS NOT NULL ORDER BY updated_at DESC LIMIT 1",
                  (b["id"],))
        if f and f["diagnosis_side"] == "p34" and (db.get_setting("auto_escalate", True) or open_case(b)):
            if p34_side_count(b) >= int(db.get_setting("p34_side_attempts_before_escalation", 3)):
                escalate(db.business(b["id"]) or b, f, auto=True)
        if diagnosis_waits_for_data(b, run):
            return
    elif role == "refresh_status":
        db.update_business(b["id"], last_status_at=time.time())
    subtask_question(b, run)
    if not main_active(b["id"]) and menus.after_main(db.business(b["id"]) or b, {**run, "signal": None}):
        return
    mid = (db.jload(run.get("meta"), {}) or {}).get("menu_reassembled")
    if mid:
        m = menus.get(mid)
        cur = menus.current(b["id"])
        if cur and cur["id"] == mid and cur["status"] == "assembling":
            set_stage(b["id"], "assemble", f"menu #{m['seq']} was stepped back by the robot's “{run['title']}” run")
            start_stage(db.business(b["id"]))
    if role == "diagnosis":
        diagnosis_waits_for_member(db.business(b["id"]) or b, run)


def subtask_question(b: dict, run: dict) -> int | None:
    role = run.get("role") or ""
    base, _, tid = role.partition(":")
    if base not in SUBTASK_QUESTION_ROLES or run.get("signal") != "blocked":
        return None
    kind = (run.get("signal_reason") or "").split(":", 1)[0].strip()
    if kind not in ("need_user", "cant"):
        return None
    bid = b["id"]
    if db.q1("SELECT id FROM tasks WHERE business_id=? AND run_id=? AND list='question' AND status='open'",
             (bid, run["id"])):
        return None
    if any(t["run_id"] == run["id"] for t in _kept_side_answers(bid, role)):
        return None
    if base == "exit":
        from . import execution
        try:
            why = execution.moot_ask_why(b, run)
        except Exception as e:
            why = ""
            events.emit("error", f"exit: whether the member is needed was not judged: {type(e).__name__}: "
                                 f"{str(e)[:300]}", business_id=bid, run_id=run["id"])
        if why:
            events.emit("supervisor", execution.WORDS["moot_not_asked"].format(title=run.get("title") or "exit",
                                                                                why=why),
                        business_id=bid, run_id=run["id"])
            return None
    if base == "cart_resize" and kind == "cant":
        from . import sizing
        item = sizing.handed_to_member(b, run)
        if item:
            events.emit("supervisor", f"the “{run.get('title') or 'cart'}” robot ended blocked — the member is not "
                                      f"asked: its checklist item #{item} says what to do instead",
                        business_id=bid, run_id=run["id"])
            return None
    explain = (run.get("summary") or run.get("signal_reason") or "").strip() or "The robot did not say why."
    if base == "portfolio_monitor" and not tid.isdigit():
        from . import portfolio
        ids = portfolio._unlinked(bid)
        tid = str(ids[0]) if ids else ""
    if base.startswith("portfolio_") and tid.isdigit():
        from . import portfolio
        dup = db.q1("SELECT id FROM tasks WHERE business_id=? AND ref=? AND category='monitoring' AND list='question' "
                    "AND status='open'", (bid, f"portfolio:{tid}"))
        if dup:
            return None
        if base == "portfolio_cancel":
            title, options = f"Portfolio #{tid}: the robot could not cancel it", list(portfolio.CANCEL_ANSWERS)
            body = explain + "\n\nCancel it at the market yourself if you can, then say how it went."
        else:
            title, options = f"Portfolio #{tid}: the robot cannot see its positions", list(portfolio.ASK_OPTIONS)
            body = explain + "\n\n" + portfolio.ASK_TAIL
        tq = ask(bid, title, body=body, options=options, category="monitoring", ref=f"portfolio:{tid}",
                 run_id=run["id"])
    else:
        register_hooks()
        tq = ask(bid, f"{run.get('title') or 'A side robot'}: the robot needs your input",
                 body=explain + "\n\nYour answer goes back to that robot, which continues with it.",
                 category=SUBTASK_CATEGORY, run_id=run["id"])
    events.emit("supervisor", f"the robot's “{run.get('title')}” run needs the member — asked", business_id=bid,
                run_id=run["id"])
    return tq


SIDE_ANSWER_CATEGORIES = (SUBTASK_CATEGORY, *SIDE_BROWSER_CATEGORIES)


def _kept_side_answers(bid: str, role: str = "") -> list[dict]:
    marks = ",".join("?" * len(SIDE_ANSWER_CATEGORIES))
    return db.q("SELECT t.*, r.role side_role, r.kind side_kind FROM tasks t JOIN runs r ON r.id=t.run_id WHERE "
                "t.business_id=? AND t.list='question' AND t.status='answered' AND t.answer_seen=0 AND "
                f"t.category IN ({marks}) AND t.routed IS NOT NULL AND json_valid(t.routed) AND "
                "json_extract(t.routed, '$.kept')" + (" AND r.role=?" if role else "") + " ORDER BY t.updated_at, t.id",
                (bid, *SIDE_ANSWER_CATEGORIES, *([role] if role else [])))


def _subtask_answer_hook(task: dict, answer: str) -> bool | dict:
    """The member's answer to a side robot's question goes back to that robot (_side_answer)."""
    took = _side_answer(task, answer)
    bid = task.get("business_id")
    b = db.business(bid) or {}
    free = task.get("category") == "browser_handoff" and b.get("status") == "needs_user" and waits_for_browser(last_main(bid))
    if took and (free or task.get("category") in SIDE_BROWSER_CATEGORIES and parked_on(b, task["title"])) and \
            not waited_question(bid):
        if isinstance(took, dict):
            from . import answer_router
            answer_router.record_hook(task, "hook", kept=took)
        resume(bid, (BROWSER_FREE if free else SIDE_GOES_ON).format(title=task["title"]),
               who=task.get("answered_by") or caller.MEMBER)
    return took


def _side_answer(task: dict, answer: str) -> bool | dict:
    if task.get("category") not in SIDE_ANSWER_CATEGORIES or not task.get("run_id") or \
            not task.get("business_id"):
        return False
    run = db.q1("SELECT * FROM runs WHERE id=?", (task["run_id"],))
    b = db.business(task["business_id"])
    if task.get("category") in SIDE_BROWSER_CATEGORIES:
        if not run or run["kind"] not in ("subtask", "publish"):
            return False
        if b and b["status"] == "needs_user" and (diagnosis_wait(b) or {}).get("question") == task.get("id"):
            return False
    if not run or not b:
        return True
    if not resumable(run):
        db.x("UPDATE tasks SET answer_seen=1 WHERE id=?", (task["id"],))
        events.emit("supervisor", f"answer recorded — the “{run['title']}” robot is not continued: "
                                  f"{not_resumed(run)}",
                    business_id=b["id"], run_id=run["id"])
        return True
    if (run.get("role") or "").partition(":")[0] == "register":
        from . import registration
        if registration.is_over(run["role"]):
            db.x("UPDATE tasks SET answer_seen=1 WHERE id=?", (task["id"],))
            return True
    busy = next((r for r in active_runs(b["id"], ("subtask", "publish")) if r["role"] == run["role"]), None)
    if busy:
        events.emit("supervisor", f"answer kept — a “{busy['title']}” robot is already at work; the "
                                  f"“{run['title']}” robot continues with it when that one ends", business_id=b["id"])
        return {"kept": True, "title": busy["title"]}
    check = prompts.instrument_check(b)
    prompt = (f"{prompts.answered(task.get('answered_by'), task['title'])}:\n> {answer.strip()}\n\n"
              + (f"{check}\n\n" if check else "")
              + "Continue the task with it, then end with `hcb done --summary …` or `hcb blocked …`.")
    if not run.get("thread_id"):
        prompt = without_run_blocks(run.get("prompt") or "")[:8000] + "\n\n" + prompt
    title = re.sub(r"( · answered)+$", "", run["title"] or "") + " · answered"
    asked = db.jload(run.get("meta"), {}) or {}
    rid = codex_runner.new_run(b["id"], kind=run["kind"], role=run["role"], title=title, prompt=prompt,
                               stage=b["stage"], thread_id=run.get("thread_id"),
                               meta={"member": True, **({"backfill": asked["backfill"]} if asked.get("backfill") else {}),
                                     **({"correction": asked["correction"]} if asked.get("correction") else {}),
                                     **({k: asked[k] for k in ("job", "step", "who") if k in asked}
                                        if run["role"] in PROCESS_ROLES else {})})
    db.x("UPDATE tasks SET answer_seen=1 WHERE id=?", (task["id"],))
    events.emit("supervisor", f"the answer of {task.get('answered_by') or caller.MEMBER} goes back to the "
                              f"“{run['title']}” robot", business_id=b["id"], run_id=rid)
    return True


def replay_kept_answers(run: dict) -> int:
    try:
        bid, role = run.get("business_id"), run.get("role") or ""
        if not bid or not role or run.get("kind") not in ("subtask", "publish"):
            return 0
        b = db.business(bid)
        if not b or b["status"] in HELD:
            return 0
        from . import answer_router
        rows = _kept_side_answers(bid, role)
        n = 0
        for t in rows:
            asked = db.q1("SELECT title, signal FROM runs WHERE id=?", (t["run_id"],)) or {}
            if t["category"] in SIDE_BROWSER_CATEGORIES and asked.get("signal") == "done":
                answer_router.record_hook(t, "hook")
                continue
            if _subtask_answer_hook(t, t["answer"] or "") is not True:
                break
            answer_router.record_hook(t, "hook", resumed=asked.get("title") or "")
            n += 1
        return n
    except Exception as e:
        events.emit("error", f"the member's kept answers could not go back to their robot: {e}",
                    business_id=run.get("business_id"), run_id=run.get("id"))
        return 0


def kept_roles(bid: str) -> list[dict]:
    """The robot roles (role, kind) with member's answers kept for them (replay_kept_answers' rows: a side robot's question answered while a robot of its role worked), oldest answer first."""
    out: dict[tuple, dict] = {}
    for t in _kept_side_answers(bid):
        out.setdefault((t["side_role"], t["side_kind"]), {"role": t["side_role"], "kind": t["side_kind"],
                                                          "at": t["updated_at"]})
    return list(out.values())


def replay_kept(bid: str) -> int:
    try:
        b = db.business(bid)
        if not b or b["status"] in HELD:
            return 0
        return sum(replay_kept_answers({"business_id": bid, "role": r["role"], "kind": r["kind"]})
                   for r in kept_roles(bid))
    except Exception as e:
        events.emit("error", f"the member's kept answers could not go back to their robots: {e}", business_id=bid)
        return 0


def register_hooks(hooks: list | None = None) -> None:
    if hooks is None:
        from . import app as _app
        hooks = _app.ANSWER_HOOKS
    if _subtask_answer_hook not in hooks:
        hooks.append(_subtask_answer_hook)
    if _fit_submission_answer_hook not in hooks:
        hooks.append(_fit_submission_answer_hook)


def _newer_main(run: dict) -> dict | None:
    """A main run of the business queued after this one: the decision on this one is out of date."""
    return db.q1("SELECT id, title FROM runs WHERE business_id=? AND kind='main' AND id!=? AND created_at>? "
                 "ORDER BY created_at DESC LIMIT 1", (run["business_id"], run["id"], float(run.get("created_at") or 0)))


def fit_guard(b: dict, run: dict) -> bool:
    if b["stage"] != "fit" or run.get("signal") == "blocked":
        return False
    f = stage_fit(b) or _pending_fit(b)
    if not f:
        if _menu_gone_at_fit(b):
            return True
        if fit_wait(b) is None:
            return False
        events.emit("supervisor", "no P34 fit for this stage yet — the supervisor submits it", business_id=b["id"],
                    run_id=run.get("id"))
        return True
    if holds_business(f):
        events.emit("supervisor", f"waiting for P34 fit {f['id']} — its result decides what follows", business_id=b["id"],
                    run_id=run.get("id"))
        return True
    if f["status"] in ("done", "failed") and not f.get("handled_at"):
        hand_off_fit(b, f)
        return True
    return _menu_gone_at_fit(b)


FIRST_MENU_EXPIRIES_MAX = 2
APP_STOP_FREE_RESUMES = 2
RESUMED_AFTER_RESTART = "resumed after a restart"
RESUMED_AFTER_MEMORY = "resumed after a memory stop"


def _resumed_after(run: dict | None) -> str:
    return RESUMED_AFTER_MEMORY if codex_runner.memory_stopped(run) else RESUMED_AFTER_RESTART


_gone_lock = threading.RLock()
STAGE_ATTEMPTS = 6
REVALIDATE_MAX = 2
KEEP_TRYING = f"Keep trying (up to {STAGE_ATTEMPTS} more attempts)"


def stage_attempts(b: dict) -> int:
    """The attempts counted in the stage's window so far (STAGE_ATTEMPTS)."""
    try:
        return int(((b.get("meta") or {}).get("stage_attempts") or {}).get(b["stage"]) or 0)
    except (TypeError, ValueError):
        return 0


def _count_attempt(bid: str, stage: str, was: int) -> bool:
    """decide_after_main: this end is one more attempt of the stage's window — written when it is decided, and only while the count still is what the decision read (`was`)."""
    with db._write_lock:
        cur = db.business(bid)
        if not cur or cur["stage"] != stage:
            return False
        attempts = dict(cur["meta"].get("stage_attempts") or {})
        if int(attempts.get(stage) or 0) != int(was):
            return False
        attempts[stage] = int(was) + 1
        db.merge_meta(bid, stage_attempts=attempts)
    return True


def _stage_step(bid: str, stage: str, kind: str, limit: int) -> bool:
    """One of the app's own steps at a stage (never an attempt): True — and counted, business meta stage_steps[stage][kind] — while the window still has one of this kind; False once `limit` were taken."""
    with db._write_lock:
        cur = db.business(bid)
        if not cur:
            return False
        steps = dict(cur["meta"].get("stage_steps") or {})
        mine = dict(steps.get(stage) or {})
        n = int(mine.get(kind) or 0)
        if n >= limit:
            return False
        mine[kind] = n + 1
        steps[stage] = mine
        db.merge_meta(bid, stage_steps=steps)
    return True


def restart_window(bid: str, why: str, *, quiet: bool = False) -> bool:
    try:
        with db._write_lock:
            cur = db.business(bid)
            if not cur:
                return False
            stage = cur["stage"]
            attempts = dict(cur["meta"].get("stage_attempts") or {})
            steps = dict(cur["meta"].get("stage_steps") or {})
            had = int(attempts.get(stage) or 0)
            if not had and not steps.get(stage):
                return False
            attempts[stage] = 0
            steps.pop(stage, None)
            db.merge_meta(bid, stage_attempts=attempts, stage_steps=steps)
        if had and not quiet:
            events.emit("supervisor", f"“{prompts.STAGE_TITLES.get(stage, stage)}” counts its attempts afresh "
                                      f"({had} so far; up to {STAGE_ATTEMPTS} before the member is asked) — {why}",
                        business_id=bid)
        return True
    except Exception as e:
        events.emit("error", f"the stage's attempts were not counted afresh: {type(e).__name__}: {e}", business_id=bid)
        return False


RECOUNT_SETTING = "stage_attempts_recount"


def recount_once() -> int:
    try:
        if db.get_setting(RECOUNT_SETTING):
            return 0
        n = missed = 0
        for row in db.q("SELECT id FROM businesses"):
            cur = db.business(row["id"])
            if not cur or stage_attempts(cur) <= STAGE_ATTEMPTS:
                continue
            if restart_window(cur["id"], "counted by the rule in force from here on (once, at this update)"):
                n += 1
            else:
                missed += 1
        if not missed:
            db.set_setting(RECOUNT_SETTING, {"at": time.time(), "restarted": n})
        return n
    except Exception:
        events.emit("error", "the stages' attempts were not recounted at this start:\n" + traceback.format_exc()[-1500:])
        return 0


_RETRY_SUFFIX = re.compile(rf"( · (retry|{re.escape(RESUMED_AFTER_RESTART)}|{re.escape(RESUMED_AFTER_MEMORY)}))+$")
STEP_TITLES = ("Re-read documentation",)


def retry_title(stage: str, *, free: bool = False, run: dict | None = None) -> str:
    title = _RETRY_SUFFIX.sub("", str((run or {}).get("title") or "")).strip()
    if not title or (run or {}).get("stage") not in (None, "", stage):
        title = prompts.STAGE_TITLES.get(stage, stage)
    return f"{title} · {_resumed_after(run) if free else 'retry'}"


def _pending_fit(b: dict, with_result: bool = True) -> dict | None:
    f = latest_fit(b["id"], with_result=with_result)
    if not f or f.get("handled_at"):
        return None
    if holds_business(f):
        return f
    if f["status"] in ("done", "failed") and b["meta"].get("fit_deferred") == f["id"]:
        return f
    return None


def _menu_gone_at_fit(b: dict) -> bool:
    from . import menus
    if b["stage"] != "fit" or holds_business(latest_fit(b["id"], with_result=False)) or menus.current(b["id"]):
        return False
    with _gone_lock:
        b = db.business(b["id"]) or b
        if b["stage"] != "fit" or menus.current(b["id"]):
            return True
        return _menu_gone(b)


def _menu_gone(b: dict) -> bool:
    from . import menus, warmup
    if warmup.holds(b):
        return True
    m = menus.latest(b["id"])
    if m and m["status"] == "failed":
        return _menu_failed_at_fit(b, m)
    if not m or m["status"] not in ("no_trade", "expired"):
        return False
    if menus.operating(b):
        bt = (m.get("meta") or {}).get("budget_timeout")
        from . import portfolio_review
        held = portfolio_review.expired_words(b, m) if m["status"] == "expired" and not isinstance(bt, dict) else None
        why = (f"menu #{m['seq']} ended without a portfolio: {(bt.get('why') or 'its calculation budget ran out')[:160]}"
               if isinstance(bt, dict) else
               held if held else
               f"menu #{m['seq']} expired while P34 was still building a model of its cache" if m["status"] == "expired"
               and _waited_fit_of(m) else
               f"menu #{m['seq']} expired before P34 could fit it" if m["status"] == "expired" else
               f"menu #{m['seq']} ended without a trade: {(m.get('note') or 'no reason given')[:160]}")
        set_stage(b["id"], "monitor", why)
        idle(db.business(b["id"]) or b, why)
    elif m["status"] == "expired":
        if _failed_fit_of(m) and any(r.get("role") == "diagnosis" for r in active_runs(b["id"], ("subtask",))):
            return True
        _reassemble_expired_first_menu(b, m)
    else:
        note = (m.get("note") or "no reason given")[:300]
        set_stage(b["id"], "assemble", f"the first menu (#{m['seq']}) ended without a trade")
        _first_menu_waits(b, f"the first menu ended without a trade: {note}",
                          f"The robot found nothing worth proposing on the first menu (#{m['seq']})",
                          f"Its reason: {note}\n\nAssemble a new menu (say what to change, if anything), or pause.",
                          ["Assemble a new menu", "Pause"])
    return True


def _menu_failed_at_fit(b: dict, m: dict) -> bool:
    from . import menus
    rid = (m.get("meta") or {}).get("failed_run")
    if rid and db.q1("SELECT 1 FROM runs WHERE id=? AND status IN ('queued','running')", (rid,)):
        return True
    if menus._claim_failure(m, {"id": None}):
        menus._local_failure(b, m, {"id": None})
        return True
    why = f"menu #{m['seq']} failed: {(m.get('error') or 'no reason given')[:160]}"
    if menus.operating(b):
        set_stage(b["id"], "monitor", why)
        idle(db.business(b["id"]) or b, why)
    else:
        set_stage(b["id"], "assemble", why)
        b = db.business(b["id"]) or b
        if b["status"] == "running" and not main_active(b["id"]):
            start_stage(b)
    return True


def _reassemble_expired_first_menu(b: dict, m: dict) -> None:
    bid = b["id"]
    with _gone_lock:
        b = db.business(bid) or b
        if b["stage"] != "fit":
            return
        _reassemble(b, m)


def _waited_fit_of(m: dict) -> dict | None:
    f = db.q1("SELECT * FROM fits WHERE id=?", (m.get("fit_id"),)) if m.get("fit_id") else None
    return f if f and f.get("ended") == p34.WAITED else None


def _failed_fit_of(m: dict) -> dict | None:
    f = db.q1("SELECT * FROM fits WHERE id=?", (m.get("fit_id"),)) if m.get("fit_id") else None
    return f if f and ((f["status"] == "failed" and (f.get("error_code") or "") != "fit_canceled")
                       or unfinished_empty(f)) else None


def _allowance_held_unsent(m: dict) -> bool:
    return bool((m.get("meta") or {}).get("allowance_held") and not m.get("fit_id")
                and not db.q1("SELECT 1 FROM fits WHERE menu_id=? LIMIT 1", (m["id"],)))


def _diagnosis_words(b: dict, f: dict) -> str:
    r = db.q1("SELECT summary, signal_reason FROM runs WHERE business_id=? AND role='diagnosis' AND created_at>=? AND "
              "status NOT IN ('queued','running') ORDER BY created_at DESC LIMIT 1",
              (b["id"], float(f.get("submitted_at") or 0)))
    text = " ".join(str((r or {}).get("summary") or "").split())
    return reason_words(text) if text else ""


def _reassemble(b: dict, m: dict) -> None:
    from . import archive
    bid = b["id"]
    parked = (m.get("note") or "") == archive.EXPIRED_NOTE
    waited = None if parked else _waited_fit_of(m)
    held = not parked and not waited and _allowance_held_unsent(m)
    n = int(b["meta"].get("first_menu_expiries") or 0) + (0 if parked or waited or held else 1)
    failed = None if parked else _failed_fit_of(m)
    code = (failed or {}).get("error_code") or ("P34 could not finish its analysis" if unfinished_empty(failed)
                                                else "no code")
    from . import portfolio_review
    reviewed = None if parked or failed or waited or held else portfolio_review.expired_words(b, m)
    why = (f"menu #{m['seq']} expired when the business was archived" if parked else
           f"menu #{m['seq']}'s P34 fit failed ({code})" if failed else
           f"menu #{m['seq']} expired while P34 was still building a model of its cache" if waited else
           f"menu #{m['seq']} expired unfitted while the P34 fit allowance held its fit" if held else
           reviewed if reviewed else
           f"menu #{m['seq']} expired before P34's result could be used")
    set_stage(bid, "assemble", f"{why} — the first menu is assembled again from fresh data")
    if (db.business(bid) or b)["status"] == "waiting_data":
        events.emit("supervisor", f"{why} — the first menu is assembled again at the retry, once the data is there",
                    business_id=bid)
        return
    if parked or waited or held or n <= FIRST_MENU_EXPIRIES_MAX:
        if not (parked or waited or held):
            db.merge_meta(bid, first_menu_expiries=n)
        start_stage(db.business(bid) or b)
        return
    db.merge_meta(bid, first_menu_expiries=0)
    if reviewed:
        asked = portfolio_review.first_menu_question(b, m, n)
        if asked:
            _first_menu_waits(b, *asked)
            return
    if failed:
        said = _diagnosis_words(b, failed)
        _first_menu_waits(b, f"the first menu's P34 fit failed {n} times in a row ({code})"
                             + (f": {said}" if said else ""),
                          "P34 cannot fit the first menu yet",
                          f"The last {n} first menus ended without a usable P34 result: their fits failed ({code})."
                          + (f" The diagnosis robot says: {said}" if said else "")
                          + "\n\nAssemble it again (say what to change, if anything), or pause.",
                          ["Assemble it again", "Pause"])
        return
    _first_menu_waits(b, f"the first menu expired {n} times in a row before P34's result could be used",
                      "The first menu keeps expiring before P34's result arrives",
                      f"The last {n} first menus expired before their P34 fit could be used ({why}). Measured: "
                      f"{_expiry_facts(b, m)}. Lengthen the menu's validity (the Schedule tab's “menu valid for”, or "
                      "tell the robot how long the offers really stay valid) or make its assembly faster, then "
                      "assemble it again.",
                      ["Assemble it again", "Pause"])


def _expiry_facts(b: dict, m: dict) -> str:
    from . import menus
    rec = (m.get("meta") or {}).get("context")
    role = "reuse" if isinstance(rec, dict) and rec.get("role") == "reuse" else "full"
    out = f"menu #{m['seq']}'s fit " + ("reused P34's cache" if role == "reuse" else "was a full P34 fit")
    if m.get("expires_at") and m.get("ready_at"):
        out += f", ready {menus._span(max(0.0, float(m['expires_at']) - float(m['ready_at'])))} before its expiry"
    try:
        out += f"; {menus.need_words(b, role)}"
    except Exception:
        pass
    return out


def _first_menu_waits(b: dict, why: str, title: str, body: str, options: list[str]) -> None:
    bid = b["id"]
    set_status(bid, "needs_user", why)
    ask_own(bid, title, body=body, options=options)
    db.notify(bid, "warn", f"“{b['name']}”: {why[:300]} — it waits for you.")


def ask_own(bid: str, title: str, body: str = "", options: list | None = None, links: list | None = None) -> None:
    if not db.q1("SELECT 1 FROM tasks WHERE business_id=? AND list='question' AND status='open' AND title=?",
                 (bid, title)):
        ask(bid, title, body=body, options=options, links=links)


ERROR_STUCK = "The robot keeps failing on a technical error. Retry, or change something?"


def decide_after_main(b: dict, run: dict) -> None:
    from . import menus, senior
    newer = _newer_main(run)
    if newer:
        events.emit("supervisor", f"no decision on “{run.get('title')}” — a newer robot run (“{newer['title']}”) "
                                  "took over", business_id=b["id"], run_id=run["id"])
        return
    from . import portfolio_review
    if portfolio_review.released_fix(run):
        return
    if senior.fix_of(run):
        senior.after_fix(b, run)
        return
    if menus.after_main(b, run):
        return
    if run.get("signal") == "done" and (db.business(b["id"]) or b)["meta"].get("cant_count"):
        db.merge_meta(b["id"], cant_count=0)
    b = db.business(b["id"]) or b
    if _costs_step_back(b) or _risk_step_back(b):
        return
    if fit_guard(b, run):
        return
    sig, reason = run.get("signal"), run.get("signal_reason") or ""
    from . import cost_structure, risk_step
    step_run = cost_structure.is_step_run(run) or risk_step.is_paths_run(run) or risk_step.is_step_run(run) \
        or risk_step.in_assess(run, b)

    if run["status"] in ("failed", "interrupted") and sig is None:
        rmeta = run.get("meta") if isinstance(run.get("meta"), dict) else db.jload(run.get("meta"), {}) or {}
        free, at_work = False, {}
        if run["status"] == "interrupted" and rmeta.get("app_stop"):
            n_stops = int(b["meta"].get("app_stop_resumes") or 0) + 1
            db.merge_meta(b["id"], app_stop_resumes=n_stops)
            free = n_stops <= APP_STOP_FREE_RESUMES
            at_work = {WAS_WORKING: True} if free or not codex_runner.memory_stopped(run) else {}
        if not free and not _retry_budget(b["id"], "error_retries"):
            db.merge_meta(b["id"], error_retries=0, app_stop_resumes=0)
            err = (run.get("error") or ("its last run was interrupted by an app restart"
                                        if run["status"] == "interrupted" else ""))[:200]
            if b["stage"] == "monitor":
                idle(b, f"the Operate pass failed repeatedly: {err}")
                db.notify(b["id"], "warn", f"“{b['name']}”: the robot's Operate pass failed repeatedly ({err}). "
                                           "Nothing is lost — the next scheduled menu runs as planned.")
                return
            if risk_step.after_assess(b, run, failed=True):
                return
            stuck(b, run, f"the robot failed repeatedly: {err}", ERROR_STUCK,
                  (run.get("error") or "")[:3000], ["Retry", "Simplify the approach", "Pause"])
            return
        if risk_step.after_assess(b, run, retrying=True):
            return
        msg = (f"{cut_lead(run)}; continue exactly where you left off." if run["status"] == "interrupted" else
               f"The previous turn ended with an error:\n{(run.get('error') or '')[:2000]}\nWork around it and continue.")
        kw = risk_step.retry_kw(run, b)
        if rmeta.get("steer"):
            kw["meta"] = {**(kw.get("meta") or {}), **STEER_META, "again": run["id"]}
        if at_work:
            kw["meta"] = {**(kw.get("meta") or {}), **at_work}
        queue_main(b, msg, title=retry_title(b["stage"], free=free, run=run), resume=True, **kw)
        return
    db.merge_meta(b["id"], error_retries=0, app_stop_resumes=0)

    if b["stage"] == "assemble" and (b["meta"].get("risk_assess") or {}).get("queued_at") \
            and risk_step.after_assess(b, run):
        return
    if b["stage"] == "collect" and risk_step.admission_takes(b, run):
        return
    if sig == "blocked":
        handle_blocked(b, run, reason)
        return
    if b["stage"] in ("collect", "monitor") and risk_step.after_step(b, run):
        return
    if b["stage"] == "monitor":
        idle(b, (run.get("summary") or "the Operate pass ended")[:200])
        return
    from . import registration
    if sig == "done" and not step_run and registration.carry_next(b["id"]):
        return
    ok, missing = exit_check(b)
    if sig == "done" and ok:
        advance(b, run.get("summary") or "")
        return
    if sig == "done" and b["stage"] == "assemble":
        from . import regroup
        if regroup.wait_for_acceptance(b, missing):
            return
    from . import applicability
    if sig == "done" and missing == applicability.KEPT_GATE and applicability.hold(b, run):
        return
    if sig == "done" and missing == cost_structure.GATE and cost_structure.step_due(db.business(b["id"]) or b):
        cost_structure.queue_step(db.business(b["id"]) or b)
        return
    if sig == "done" and missing == risk_step.PATHS_GATE and risk_step.paths_due(db.business(b["id"]) or b):
        risk_step.queue_paths(db.business(b["id"]) or b)
        return
    if sig == "done" and missing == risk_step.GATE and risk_step.step_due(db.business(b["id"]) or b):
        risk_step.queue_step(db.business(b["id"]) or b)
        return
    if sig == "done" and missing == TABLES_CHANGED:
        changed = tables_changed_after_validate(b)
        if changed and _stage_step(b["id"], b["stage"], "revalidate", REVALIDATE_MAX):
            events.emit("supervisor", f"“{prompts.STAGE_TITLES[b['stage']]}” is done but {changed['file']} changed "
                                      "after the last successful validate — the robot validates again",
                        business_id=b["id"], run_id=run["id"])
            queue_main(b, prompts.revalidate_prompt(changed),
                       title=f"{prompts.STAGE_TITLES[b['stage']]} · validate again", resume=True)
            return
    if sig == "done":
        from . import business_change
        if business_change.catch_up(b, run, missing):
            return
    was = stage_attempts(db.business(b["id"]) or b)
    if was + (0 if step_run else 1) > STAGE_ATTEMPTS:
        stuck(b, run, f"“{prompts.STAGE_TITLES[b['stage']]}” did not converge after {STAGE_ATTEMPTS} runs",
              f"The robot has not finished “{prompts.STAGE_TITLES[b['stage']]}” after {STAGE_ATTEMPTS} attempts. What "
              "should it do?",
              f"Missing: {missing}\nLast summary: {run.get('summary') or ''}",
              [KEEP_TRYING, "Simplify the approach", "Rework from scratch", "Pause"])
        restart_window(b["id"], "", quiet=True)
        return
    name, args = judge(b, run, ok, missing)
    cur = db.business(b["id"]) or b
    if cur["status"] == "archived":
        _decide_later(cur, run)
        return
    if portfolio_review.released_fix(run) or cur["stage"] != b["stage"]:
        return
    if not step_run:
        _count_attempt(b["id"], b["stage"], was)
    if name == "advance":
        advance(b, args.get("summary", ""))
    elif name == "continue_stage":
        queue_main(b, SUPERVISOR_SAYS + args.get("instruction", "Continue the stage."),
                   title=f"{prompts.STAGE_TITLES[b['stage']]} · continue", resume=True)
    elif name == "reread_docs":
        handle_blocked(b, run, args.get("reason", ""), forced="cant")
    elif name == "ask_user":
        set_status(b["id"], "needs_user", args.get("question", ""))
        ask(b["id"], args.get("question") or "The robot needs your input", body=args.get("explanation", ""))
    elif name == "wait_for_data":
        enter_waiting_data(b, args.get("explanation", ""))


def handle_blocked(b: dict, run: dict, reason: str, forced: str | None = None) -> None:
    from . import portfolio_review
    if portfolio_review.released_fix(run):
        return
    kind = forced or (reason.split(":", 1)[0].strip() if reason else "cant")
    explain = run.get("summary") or reason
    if kind == "cant":
        n = int(((db.business(b["id"]) or b)["meta"]).get("cant_count", 0)) + 1
        db.merge_meta(b["id"], cant_count=n)
        if n == 1:
            from . import risk_step
            queue_main(b, prompts.reread_prompt(explain), title="Re-read documentation", resume=True,
                       **risk_step.retry_kw(run, b))
            return
        db.merge_meta(b["id"], cant_count=0)
        stuck(b, run, "the robot explained why it cannot continue",
              "The robot cannot continue on its own — read its explanation and tell it what to do.", explain,
              ["Try another approach", "Simplify", "I will provide what is needed", "Pause"])
    elif kind in ("waiting_data", "no_usable_data"):
        from . import risk_step
        cur = db.business(b["id"]) or b
        if risk_step.takes_blocked(cur, kind) and risk_step.take_blocked(cur, explain, kind,
                                                                         retry=waiting_retry_at(b, run)):
            return
        steered = waiting_instruction(cur)
        from . import watch
        enter_waiting_data(b, explain, reason=kind, retry=waiting_retry_at(b, run), notice=INSTRUCTION_WAIT_NOTICE.format(
            name=b["name"], why=reason_words(watch.first_sentence(_reason_safe(explain)))) if steered else None)
    else:
        from . import answer_router
        marks = ",".join("?" for _ in LOCAL_QUESTION_CATEGORIES)
        rows = db.q("SELECT * FROM tasks WHERE business_id=? AND list='question' AND status='answered' "
                    "AND answer_seen=0 AND updated_at>=? AND ((COALESCE(ref,'')='' AND COALESCE(category,'') "
                    f"NOT IN ({marks})) OR run_id=?) ORDER BY updated_at DESC, id DESC",
                    (b["id"], run.get("started_at") or 0, *LOCAL_QUESTION_CATEGORIES, run["id"]))
        ans = next((r for r in rows if answer_router.handed(r, None)), None)
        own = run_question(b["id"], run["id"])
        if ans and not own and not open_main_question(b["id"]):
            db.x("UPDATE tasks SET answer_seen=1 WHERE id=?", (ans["id"],))
            check = prompts.instrument_check(b)
            _answered_goes_on(b, run, f"{prompts.answered(ans.get('answered_by'), ans['title'], already=True)}: {ans['answer']}. "
                                      "Continue." + (f"\n{check}" if check else ""))
            return
        free = browser_free_again(b["id"], run.get("started_at") or 0) if waits_for_browser(run) and not own and \
            not open_main_question(b["id"]) else None
        if free:
            _answered_goes_on(b, run, (BROWSER_FREE if free["status"] == "answered" else BROWSER_DONE).format(title=free["title"]))
            return
        from . import signin_runner
        done = signin_runner.settled_meanwhile(b["id"], run) if waits_for_browser(run) and not own and \
            not open_main_question(b["id"]) else ""
        if done:
            _answered_goes_on(b, run, done)
            return
        from . import registration_run
        side = not own and registration_run.browser_waited(db.q1("SELECT * FROM runs WHERE id=?", (run["id"],))) and \
            not open_main_question(b["id"])
        if side and not registration_run.holder(b["id"]):
            _answered_goes_on(b, run, registration_run.WORDS["browser_free"])
            return
        told = member_tasks.answered_meanwhile(b["id"], run, explain) if not own and not open_main_question(b["id"]) else ""
        if told:
            _answered_goes_on(b, run, told)
            return
        from . import vault_waits
        saved = "" if own or open_main_question(b["id"]) else vault_waits.saved_meanwhile(b["id"], run)
        if saved:
            set_status(b["id"], "running")
            queue_main(b, saved, title=f"{prompts.STAGE_TITLES[b['stage']]} · answered", resume=True)
            return
        set_status(b["id"], "needs_user", explain or f"waiting for your answer: {(own or {}).get('title', '')}")
        if side and any((r.get("role") or "").startswith("register:") for r in active_runs(b["id"], ("subtask",))):
            return
        from . import browser_link
        if not own and not open_main_question(b["id"]) and not browser_link.front_question(b["id"], ask=True):
            ask(b["id"], "The robot needs your input to continue.", body=explain)


def _answered_goes_on(b: dict, run: dict, said: str) -> None:
    set_status(b["id"], "running")
    if not _instruction_goes_on(b, db.q1("SELECT * FROM runs WHERE id=?", (run["id"],)), said):
        queue_main(b, said, title=f"{prompts.STAGE_TITLES[b['stage']]} · answered", resume=True)


INSTRUCTION_WAIT_NOTICE = "“{name}”: the robot cannot go on with your instruction now and tries again by itself: {why}"
INSTRUCTION_WAIT_OVER = "The time you named for going on is here ({at}). Look whether what you waited for is there now."
INSTRUCTION_LEFT = "(given before this wait: do what is left of it, if anything) {text}"
INSTRUCTION_WAITS_MAX = 3


def waiting_instruction(b: dict) -> dict | None:
    """The business's last main run, when it carried out an instruction and ended naming the time it can go on (`hcb blocked --reason waiting_data --retry-at`: a site that is down)."""
    last = last_main(b["id"])
    meta = db.jload((last or {}).get("meta"), {}) or {}
    if not last or last.get("status") != "done" or last.get("signal") != "blocked" or not meta.get("steer") or not meta.get("retry_at") or \
            str(last.get("signal_reason") or "").split(":", 1)[0].strip() != "waiting_data" or last["stage"] != b["stage"] or \
            int(meta.get("waited") or 0) >= INSTRUCTION_WAITS_MAX:
        return None
    return last


def _before_menus(b: dict) -> bool:
    return b["stage"] in prompts.STAGES and prompts.STAGES.index(b["stage"]) < prompts.STAGES.index("assemble")


WAITING_NOTICE = ("“{name}”: no usable data yet. Collection keeps running and the robot retries automatically — "
                  "consider launching another market meanwhile.")
WAITING_CHANGED_NOTICE = ("“{name}”: still no usable data, for another reason now: {why} The robot retries "
                          "automatically — consider launching another market meanwhile.")


def waiting_key(first: str) -> str:
    return " ".join(re.findall(r"[^\W\d_]+", str(first or "").lower()))[:300]


def enter_waiting_data(b: dict, explanation: str, reason: str | None = None,
                       retry: tuple[float, str] | None = None, notice: str | None = None, *,
                       again: str | None = None) -> None:
    from . import menus, watch
    bid = b["id"]
    meta = (db.business(bid) or b).get("meta") or {}
    first = reason_words(watch.first_sentence(_reason_safe(explanation)))
    key, before = waiting_key(first), meta.get("waiting_key")
    retry_at = meta.get("waiting_retry_at")
    m = menus.latest(bid) if retry_at else None
    retried = bool(m and m.get("trigger") == "retry" and float(m.get("created_at") or 0) >= float(retry_at))
    same = retried and (before is None or before == key)
    try:
        repeats = int(meta.get("waiting_repeats") or 0) + 1 if same else 0
    except (TypeError, ValueError):
        repeats = 1 if same else 0
    now = time.time()
    named = bool(retry)
    if not retry and repeats:
        retry = (now + retry_spacing(repeats), SPACED_HOW.format(n=repeats + 1))
    set_status(bid, "waiting_data", explanation)
    db.merge_meta(bid, waiting_since=now, waiting_key=key, waiting_first=first, waiting_retry_at=None,
                  waiting_reason=reason,
                  waiting_repeats=repeats,
                  waiting_retry_due=float(retry[0]) if retry else None,
                  waiting_retry_how=retry[1] if retry else None)
    if retry:
        events.emit("supervisor", f"waiting for usable data — the retry is at "
                                  f"{time.strftime('%a %H:%M UTC', time.gmtime(float(retry[0])))} "
                                  f"({retry[1]})", business_id=bid)
    if same:
        wait_h = max(1, round(((float(retry[0]) - now) if retry else RETRY_EVERY_S) / 3600))
        nxt = (f"at {time.strftime('%a %H:%M UTC', time.gmtime(float(retry[0])))}" if named else f"in {wait_h} h")
        events.emit("supervisor", again or ("the retry found no usable data again, for the same reason — no new "
                                            f"notification; the next retry is {nxt}"), business_id=bid)
        return
    if retried and first:
        why = first if first[-1] in ".!?…" else first + "."
        db.notify(bid, "warn", notice or WAITING_CHANGED_NOTICE.format(name=b["name"], why=why))
        return
    db.notify(bid, "warn", notice or WAITING_NOTICE.format(name=b["name"]))


PARK_SETUP = "waiting for usable data — the first menu is assembled again at the retry"
PARK_OPERATING = "waiting for usable data — the next menu is assembled at the retry"


def waits_at_fit(b: dict) -> bool:
    if b.get("stage") != "fit" or b.get("status") != "waiting_data" or not b.get("started"):
        return False
    from . import flags, warmup
    bid = b["id"]
    if not flags.run_on(b) or _fit_lock(bid).locked() or _pending_fit(b, with_result=False):
        return False
    if active_runs(bid, ("main",)) or any(r.get("role") == "diagnosis" for r in active_runs(bid, ("subtask",))):
        return False
    return not (warmup.holds(b) or model_wait_holds(b))


def park_waiting(b: dict) -> bool:
    if not waits_at_fit(b):
        return False
    from . import menus
    bid = b["id"]
    if menus.operating(b):
        set_stage(bid, "monitor", PARK_OPERATING)
    else:
        set_stage(bid, "assemble", PARK_SETUP)
    return True


def next_retry(b: dict, now: float | None = None) -> dict | None:
    if b.get("status") != "waiting_data":
        return None
    from . import flags, schedule
    now = now or time.time()
    words = {"title": "Next retry", "when": RETRY_LABEL, "prefix": "in ",
             "done": "due now — it starts once no robot works"}
    if not flags.run_on(b):
        return {**words, "at": None, "timed": False,
                "label": f"{RETRY_LABEL} — not while RUN is off: switch RUN on to retry"}
    at = retry_due(b)
    if _waiting_for_review(b):
        return {**words, "title": "Next review check", "when": "Check the review", "done": "checking the review",
                "at": at, "timed": True, "label": f"Check the review — {schedule._rel(at, now)}"}
    w = _growth_wait(b)
    if w:
        when = FIRST_MENU_WORDS["next_short" if w.get("short") else "next"]
        return {**words, "title": "Next fit", "when": when, "prefix": "at the latest in ", "at": at, "timed": True,
                "label": f"{when} — {schedule._rel(at, now)} at the latest"}
    return {**words, "at": at, "timed": True, "label": f"{RETRY_LABEL} — {schedule._rel(at, now)}"}


def retry_due(b: dict) -> float:
    meta = b.get("meta") or {}
    due = meta.get("waiting_retry_due")
    try:
        if due:
            return float(due)
    except (TypeError, ValueError):
        pass
    return float(meta.get("waiting_since") or 0) + RETRY_EVERY_S


RETRY_AT_MIN_S, RETRY_AT_MAX_S = 600, 7 * 86400
SPACED_HOW = "the same wait {n} times in a row: its retries are spaced out"


def retry_spacing(repeats: int) -> float:
    return float(min(RETRY_EVERY_S * 2 ** max(0, min(int(repeats), 16)), RETRY_AT_MAX_S))


_PERIOD_UNIT = (r"(?:(?:more|completed?|full|whole|decision|labell?ed|hourly|daily|weekly|historical|past|usable|"
                r"reali[sz]ed|closed|settled|distinct|separate)\s+){0,3}(periods?|sessions?|menus?|ticks?|cycles?|"
                r"days?|hours?|weeks?|snapshots?)\b")
_NEED_N = re.compile(r"(?i)\b(?:needs?|requires?|wants?|minimum\s+of)\s+(?:at\s+least\s+|roughly\s+|about\s+|~\s*)?"
                     r"(\d{1,4})\b\s*(?:" + _PERIOD_UNIT + ")?")
_HAVE_N = re.compile(r"(?i)\b(?:have|has|holds?|got|only|there\s+(?:are|is))\s+(?:only\s+|just\s+)?(\d{1,4})\b\s*(?:"
                     + _PERIOD_UNIT + ")?")
_OF_N = re.compile(r"(?i)\b(\d{1,4})\s+(?:of|out\s+of)\s+(?:the\s+)?(?:about\s+|roughly\s+|~\s*)?(\d{1,4})\s+"
                   + _PERIOD_UNIT)
_SENTENCES = re.compile(r"[^.!?\n]+")


def missing_need(text: Any) -> tuple[int, str] | None:
    for sent in _SENTENCES.findall(str(text or "")):
        m = _OF_N.search(sent)
        if m:
            have, need, unit = int(m.group(1)), int(m.group(2)), m.group(3)
        else:
            a, c = _NEED_N.search(sent), _HAVE_N.search(sent)
            if not a or not c or a.start() == c.start():
                continue
            need, have, unit = int(a.group(1)), int(c.group(1)), a.group(2) or c.group(2)
        if unit and need > have >= 0:
            return need - have, unit.lower().rstrip("s")
    return None


def missing_periods(text: Any) -> int | None:
    got = missing_need(text)
    return got[0] if got else None


_UNIT_S = {"hour": 3600.0, "day": 86400.0, "week": 7 * 86400.0}


def _period_s(b: dict) -> tuple[float | None, str]:
    from . import schedule
    try:
        doc, source = schedule.effective(b)
        if source == "schedule" and doc:
            now = time.time()
            a = schedule.next_run(doc, now)
            c = schedule.next_run(doc, a["at"]) if a else None
            if a and c and c["at"] > a["at"]:
                return float(c["at"] - a["at"]), "the schedule's period"
    except Exception:
        pass
    per = scheduler_scripts.parse_every(b.get("cadence") or "")
    return (float(per) * 60, "the cadence") if per and per > 0 else (None, "")


def waiting_retry_at(b: dict, run: dict | None) -> tuple[float, str] | None:
    if not run:
        return None
    now = time.time()
    meta = db.jload(run.get("meta"), {}) if isinstance(run.get("meta"), (str, type(None))) else run.get("meta")
    at, how = None, ""
    try:
        if (meta or {}).get("retry_at"):
            at, how = float(meta["retry_at"]), "the robot's estimate of when enough data is there"
    except (TypeError, ValueError):
        at = None
    if at is None and (run.get("role") or "") == "diagnosis":
        got = missing_need(run.get("summary"))
        if got:
            n, unit = got
            if unit in _UNIT_S:
                per, src = _UNIT_S[unit], f"a{'n' if unit == 'hour' else ''} {unit} each"
            else:
                per, src = _period_s(b)
                per, src = (per, src) if per else (86400.0, "a day each")
            at = now + n * per
            how = f"{n} more completed period{'s' if n != 1 else ''} P34 needs, {src}"
        else:
            from . import schedule
            try:
                doc, source = schedule.effective(b)
                nxt = schedule.next_run(doc, now) if source == "schedule" and doc else None
            except Exception:
                nxt = None
            if nxt:
                at, how = float(nxt["at"]), "the next scheduled menu"
            else:
                at, how = (math.floor(now / 86400) + 1) * 86400.0, "the next UTC day"
    if at is None:
        return None
    return min(max(at, now + RETRY_AT_MIN_S), now + RETRY_AT_MAX_S), how


def advance(b: dict, summary: str) -> None:
    order = prompts.STAGES
    if b["stage"] == order[-1]:
        idle(b, summary[:200] or "the Operate pass ended")
        return
    i = order.index(b["stage"]) if b["stage"] in order else 0
    nxt = order[min(i + 1, len(order) - 1)]
    if b["stage"] == "fit" and nxt == "execute":
        from . import portfolio_review
        said = f" (the run's summary: {summary[:300]})" if summary else ""
        if portfolio_review.holds(db.business(b["id"]) or b):
            g = ((db.business(b["id"]) or b).get("meta") or {}).get("portfolio_gate") or {}
            events.emit("supervisor", portfolio_review.WORDS["advance_held"].format(
                seq=g.get("seq") if g.get("seq") is not None else "?", summary=said), business_id=b["id"])
            return
        ug = portfolio_review.ungated(db.business(b["id"]) or b)
        if ug:
            if time.time() - float(ug.get("handled_at") or 0) <= portfolio_review.ADOPT_AFTER_S:
                return
            if portfolio_review.regate(db.business(b["id"]) or b, ug) == "reviewing":
                g = ((db.business(b["id"]) or b).get("meta") or {}).get("portfolio_gate") or {}
                events.emit("supervisor", portfolio_review.WORDS["advance_ungated"].format(
                    seq=g.get("seq") if g.get("seq") is not None else "?", summary=said), business_id=b["id"])
            return
        r = portfolio_review.unreleased(db.business(b["id"]) or b)
        if r:
            events.emit("supervisor", portfolio_review.WORDS["advance_unreleased"].format(
                rid=r["id"], seq=r["menu_seq"] if r.get("menu_seq") is not None else "?",
                what=portfolio_review.unreleased_words(r), summary=said), business_id=b["id"])
            return
        r = portfolio_review.never_handed_on(db.business(b["id"]) or b)
        if r:
            events.emit("supervisor", portfolio_review.WORDS["advance_never_handed"].format(
                rid=r["id"], seq=r["menu_seq"] if r.get("menu_seq") is not None else "?",
                what=portfolio_review.never_handed_words(r), summary=said), business_id=b["id"])
            return
    from . import flags
    if nxt in flags.RUN_STAGES and not flags.run_on(db.business(b["id"]) or b):
        flags.hold(b, f"“{prompts.STAGE_TITLES.get(nxt, nxt)}”", next_stage=nxt, summary=summary)
        if summary:
            db.notify(b["id"], "success", f"{b['name']}: {summary[:300]}")
        return
    if b["stage"] == "assemble" and nxt == "fit":
        from . import applicability
        if applicability.hold_fit(b, summary):
            return
        from . import senior
        if senior.prefit_gate(db.business(b["id"]) or b, summary):
            return
    set_stage(b["id"], nxt, summary[:200])
    if summary:
        db.notify(b["id"], "success", f"{b['name']}: {summary[:300]}")
    start_stage(db.business(b["id"]))


def start_stage(b: dict, steer: str | None = None, by: str | None = None) -> None:
    if b["status"] in ("paused", "archived", "budget", "resources") or not b["started"]:
        return
    if b["stage"] == "define":
        set_stage(b["id"], "discover", "robot started")
        b = db.business(b["id"])
    from . import flags
    if b["stage"] in flags.RUN_STAGES and not flags.run_on(b):
        flags.hold(b, f"“{prompts.STAGE_TITLES.get(b['stage'], b['stage'])}”")
        return
    if b["stage"] == "fit":
        if _menu_gone_at_fit(b):
            return
        if model_wait_holds(b):
            w = (b.get("meta") or {}).get("p34_model_wait") or {}
            events.emit("supervisor", WAITED_WORDS["resume"].format(seq=w.get("seq", "?"),
                                                                    models=", ".join(w.get("models") or [])
                                                                    or "its models"), business_id=b["id"])
            return
        from . import portfolio_review
        if portfolio_review.hand_on(b):
            return
        if portfolio_review.holds(b):
            g = ((db.business(b["id"]) or b).get("meta") or {}).get("portfolio_gate") or {}
            events.emit("supervisor", portfolio_review.WORDS["no_refit"].format(
                seq=g.get("seq") if g.get("seq") is not None else "?"), business_id=b["id"])
            return
        submit_fit(b)
        return
    if b["stage"] == "execute":
        from . import portfolio_review
        r = portfolio_review.unreleased(b)
        if r:
            events.emit("supervisor", portfolio_review.WORDS["execute_unreleased"].format(
                rid=r["id"], seq=r["menu_seq"] if r.get("menu_seq") is not None else "?",
                what=portfolio_review.unreleased_words(r)), business_id=b["id"])
            return
        r = portfolio_review.never_handed_on(b)
        if r:
            events.emit("supervisor", portfolio_review.WORDS["execute_never_handed"].format(
                rid=r["id"], seq=r["menu_seq"] if r.get("menu_seq") is not None else "?",
                what=portfolio_review.never_handed_words(r)), business_id=b["id"])
            return
    if b["stage"] == "discover" and not steer:
        from . import cost_structure
        if cost_structure.step_due(b):
            cost_structure.queue_step(b)
            return
    if b["stage"] in ("discover", "collect") and not steer:
        from . import risk_step
        if b["stage"] == "discover" and risk_step.paths_due(b):
            risk_step.queue_paths(b)
            return
        if b["stage"] == "collect" and risk_step.step_due(b):
            risk_step.queue_step(b)
            return
    ctx = stage_context(b, steer, by)
    _rid, created = _queue_main(b, prompts.stage_prompt(b["stage"], b, ctx), title=prompts.STAGE_TITLES[b["stage"]])
    if ctx["kit_changed"]:
        db.merge_meta(b["id"], kit_changed=None)
    if created and isinstance(ctx.get("risk"), dict) and ctx["risk"].get("kept_out"):
        from . import risk_step
        risk_step.kept_told(b)
    if ctx.get("variant_steer") and created:
        db.merge_meta(b["id"], variant_steer=None, variant_steer_told=ctx["variant_steer"])



def stage_entered_at(b: dict) -> float:
    """When the business last entered its current stage (meta.stage_history); 0 when nothing records it."""
    for step in reversed(b["meta"].get("stage_history") or []):
        if step.get("to") == b["stage"]:
            return float(step.get("at") or 0)
    return 0.0


def stage_fit(b: dict, with_result: bool = True) -> dict | None:
    cols = fit_select(with_result)
    for step in reversed(b["meta"].get("stage_history") or []):
        if step.get("to") == b["stage"]:
            if step.get("fit_id"):
                f = db.q1(f"SELECT {cols} FROM fits WHERE id=? AND business_id=?", (step["fit_id"], b["id"]))
                if f:
                    newer = db.q1(f"SELECT {cols} FROM fits WHERE business_id=? AND submitted_at>? "
                                  "ORDER BY submitted_at DESC LIMIT 1", (b["id"], float(f["submitted_at"] or 0)))
                    return newer or f
            break
    return db.q1(f"SELECT {cols} FROM fits WHERE business_id=? AND submitted_at>=? ORDER BY submitted_at DESC LIMIT 1",
                 (b["id"], stage_entered_at(b)))


def fit_wait(b: dict) -> dict | None:
    if b["stage"] != "fit" or not b["started"] or b["meta"].get("fit_submission_unknown"):
        return None
    since = stage_entered_at(b)
    if stage_fit(b, with_result=False) or _pending_fit(b, with_result=False):
        return None
    m = b["meta"]
    return {"since": since or None, "error": m.get("fit_error"), "retry_at": m.get("fit_retry_at"),
            "failures": int(m.get("fit_failures") or 0)}


def refit_after_mismatch(b: dict) -> dict | None:
    if b.get("stage") != "fit" or not b.get("started"):
        return None
    f = stage_fit(b, with_result=False)
    if (not f or f.get("status") != "failed" or str(f.get("error_code") or "") != "context_mismatch"
            or not f.get("handled_at") or not f.get("menu_id")):
        return None
    from . import menus, p34_context
    if not p34_context.mismatched(db.q1("SELECT id, api, status, error_code, request FROM fits WHERE id=?",
                                        (f["id"],))):
        return None
    if _pending_fit(b, with_result=False):
        return None
    cur = menus.current(b["id"])
    return f if cur and cur["id"] == f["menu_id"] else None


def fit_due(b: dict) -> bool:
    """business_tick: this stage's fit was never submitted (or the resend after a refused reuse never went — refit_after_mismatch) and no retry wait is pending."""
    return (not b["meta"].get("fit_submission_unknown")
            and (fit_wait(b) is not None or refit_after_mismatch(b) is not None)
            and float(b["meta"].get("fit_retry_at") or 0) <= time.time())



def main_work_pending(b: dict) -> bool:
    return bool((b.get("meta") or {}).get("decision_pending")) or main_active(b["id"]) is not None


def fit_is_next(b: dict) -> bool:
    st = b.get("stage")
    if st == "assemble":
        return not main_work_pending(b)
    if st == "monitor":
        return True
    return st == "fit" and (fit_wait(b) is not None or model_wait_pending(b) or refit_after_mismatch(b) is not None)


def supervisor_sends_fit(b: dict) -> bool:
    from . import fit_burst
    cur = db.business(b["id"]) or b
    st = cur.get("stage")
    return st in fit_burst.AUTO_STAGES and (st == "assemble" or fit_is_next(cur))


_OPEN_MENU: Any = object()


def fit_promise(b: dict, a: dict | None, *, menu: Any = _OPEN_MENU, resent_until: float | None = None,
                now: float | None = None) -> tuple[bool, float | None, bool]:
    from . import menus
    frees = (a or {}).get("frees_at")
    if frees is None or (resent_until is None and not supervisor_sends_fit(b)):
        return False, None, False
    now = time.time() if now is None else float(now)
    m = menus.current(b["id"]) if menu is _OPEN_MENU else menu
    latest = _retry_latest(b, m, now) if m else float("inf")
    if float(frees) <= (latest if resent_until is None else min(latest, float(resent_until))):
        return True, None, False
    if latest <= now:
        return False, None, True
    return False, (latest if float(frees) > latest else None), False


def _v3_decision_inputs(b: dict, menu: dict | None, *, model: str | None, cc: float | None, manual: bool,
                        window: dict | None, policy: str | None, blank: list | None,
                        risk: dict | None = None) -> tuple | None:
    fp0 = ((menu or {}).get("meta", {}).get("fit_params") or {}) if not manual else {}
    dmodel = model or fp0.get("model") or p34.settings(b)["p34_model"]
    dcc = fit_selectivity(b)
    if p34.api_for(False, dmodel, b) != p34.API_V3:
        return None
    return _as_sent(b, window, policy, blank, risk), dmodel, dcc


def allowance_spares(dec: dict | None, *, waits: bool = True) -> bool:
    act = (dec or {}).get("action")
    return act in ("reuse", "hold") or (waits and act == "wait")


def next_fit_decision(b: dict, *, model: str | None = None, confidence_correction: float | None = None,
                      window: dict | None = None, policy: str | None = None, blank: list | None = None,
                      risk: dict | None = None) -> dict | None:
    from . import menus, p34_context
    if not account.capabilities()["p34"]:
        return None
    menu = menus.current(b["id"])
    v3 = _v3_decision_inputs(b, menu, model=model, cc=confidence_correction, manual=False, window=window,
                             policy=policy, blank=blank, risk=risk)
    if not v3:
        return None
    as_sent, dmodel, dcc = v3
    return p34_context.decide(as_sent, menu, model=dmodel, preview=True, cc=dcc)


def next_fit_spared(b: dict, **inputs: Any) -> bool:
    return allowance_spares(next_fit_decision(b, **inputs))


def limit_holds(b: dict) -> str:
    probe = {**b, "status": "running"}
    ok, why = safety.allow("run", probe, release=safety.held_at_cap(b))
    if not ok:
        return why
    why = safety.fit_cap_reason(b["id"])
    if not why or not fit_is_next(b) or next_fit_spared(b):
        return ""
    return why


def limit_release_words(b: dict, now: float | None = None) -> str:
    frees = safety.fit_cap_frees_at(b["id"], now)
    if frees is None:
        return "no limit binds any more"
    now = time.time() if now is None else now
    stage = prompts.STAGE_TITLES.get(b["stage"], b["stage"])
    until = _esc_clock(safety.minute_up(frees), now)
    if b.get("stage") == "assemble" and main_work_pending(b):
        return (f"the P34 fit allowance binds until {until}, but its robot's run (or the decision on it) comes first "
                f"(stage “{stage}”) — the business goes on; the fit it leads to is checked against the allowance")
    if fit_is_next(b):
        if (next_fit_decision(b) or {}).get("action") == "hold":
            return (f"the P34 fit allowance binds until {until}, but the next automatic fit sends nothing — its models "
                    f"refused this same history (stage “{stage}”), so the menu closes without one — the business goes "
                    "on")
        return (f"the P34 fit allowance binds until {until}, but the next automatic fit reuses the kept P34 context "
                f"(stage “{stage}”), which it never limits — the business goes on")
    return (f"the P34 fit allowance binds until {until}, but no automatic fit is next (stage “{stage}”) — the business "
            "goes on; its next automatic full fit is checked against the allowance again")


def release_limited(b: dict, *, by: str = "") -> str:
    bid = b["id"]
    why = (f"{by}: " if by else "") + limit_release_words(b)
    with db.journal_note("status", why=why):
        set_status(bid, "running")
    db.merge_meta(bid, robot_limit=None, robot_limit_caps=None)
    from . import pacing
    pacing.release(bid)
    events.emit("supervisor", why, business_id=bid)
    if b["started"]:
        run_pending_decision(bid)
    return why


def limit_reason_stale(b: dict, why: str) -> bool:
    old = b.get("status_reason") or ""
    if not (safety.is_fit_cap(why) or safety.is_fit_cap(old)):
        return False
    return reason_words(_reason_safe(why)) != old


def hold_moved(b: dict, why: str, *, by: str = "") -> str:
    from . import menus, pacing
    bid = b["id"]
    with db._write_lock:
        cur = db.business(bid)
        if not cur or cur["status"] != "limited" or not limit_reason_stale(cur, why):
            return why
        was = cur.get("status_reason") or ""
        set_status(bid, "limited", why)
        db.journal_record("status", bid, "limited", "limited", business_id=bid, same=True,
                          refs={"stage": cur.get("stage")},
                          why=(f"{by}: " if by else "") + "the limit that holds it now: " + why)
    if safety.is_fit_cap(why):
        db.merge_meta(bid, robot_limit=None, robot_limit_caps=None)
        pacing.release(bid)
        m = menus.current(bid) if cur.get("stage") == "fit" else None
        if m:
            _allowance_refused(cur, why, menu=m, was=was)
    elif not pacing.is_reason(why):
        db.merge_meta(bid, robot_limit=True, robot_limit_caps=safety.caps_now())
    return why


def limited_tick(b: dict) -> str:
    why = limit_holds(b)
    if not why:
        release_limited(b)
        return ""
    if limit_reason_stale(b, why):
        hold_moved(b, why)
    return why


FIT_SUBMISSION_CATEGORY = "fit_submission"
FIT_SUBMISSION_WORDS = {
    "title": "Send the P34 fit again?",
    "body": "The fit's upload to P34 started{at}, but P34's answer never reached the app (the app restarted, or the "
            "connection was lost). P34 may have received it — and may be fitting and billing it — so the app does not "
            "send it again by itself. {check}",
    "check_key": "The app looks for it at P34 by its key: if P34 has it, this question goes away by itself and the "
                 "fit is followed as sent. If P34 never received it, send it again here.",
    "check_none": "P34 cannot be asked about this request. If you send it again and P34 did receive the first one, "
                  "P34 bills both.",
    "ends": " Once menu #{seq} has ended, the app gives this fit up by itself: it is never sent again, you are told that "
            "P34 may have billed it, and the next menus go on. It does so at most once in 24 hours.",
    "again": "Send the fit again",
    "said_again": "{who} chose to send the P34 fit again ({n} unconfirmed send(s) set aside — P34 bills both if it "
                  "received the first): the fit goes at the next tick",
    "said_moot": "{who} answered “{answer}” — the P34 fit's send was settled meanwhile: nothing to do",
    "said_unclear": "{who} answered “{answer}” — the fit stays held (only “Send the fit again” sends it); asked again",
    "said_agent": "{who} answered Question #{tid}; only the member decides whether the fit is sent again — asked again",
    "said_busy": "{who} answered “{answer}” — a P34 fit of this business is being sent right now: nothing is set aside; "
                 "asked again",
}


def _ask_fit_submission(b: dict, sub: Any) -> int:
    sub = sub if isinstance(sub, dict) else {}
    try:
        at = time.strftime(" at %Y-%m-%d %H:%M UTC", time.gmtime(float(sub["created_at"])))
    except (KeyError, TypeError, ValueError, OverflowError):
        at = ""
    keyed = p34.keyed_build(sub, str(sub.get("token") or ""))
    m = p34.lapse_menu(b, pathlib.Path(sub["path"]), sub) if sub.get("path") else None
    W = FIT_SUBMISSION_WORDS
    return ask(b["id"], W["title"], W["body"].format(at=at, check=W["check_key" if keyed else "check_none"])
               + (W["ends"].format(seq=m["seq"]) if m else ""),
               options=[W["again"]], category=FIT_SUBMISSION_CATEGORY)


def fit_submission_unknown(b: dict, exc) -> None:
    """A durable send marker prevents a lost HTTP response from creating another paid fit."""
    first = not b["meta"].get("fit_submission_unknown")
    db.merge_meta(b["id"], fit_submission_unknown=exc.submission, fit_retry_at=None,
                  fit_error="P34 submission may have been accepted; reconcile its receipt before another fit")
    set_status(b["id"], "needs_user", "P34 submission needs reconciliation; automatic resubmission is held")
    if first:
        timeout = isinstance(getattr(exc, "__cause__", None), (httpx.TimeoutException, TimeoutError))
        sent_for = exc.submission.get("context")
        menu_id = sent_for.get("menu_id") if isinstance(sent_for, dict) else None
        business_repair.unsent(b["id"], menu_id, "time" if timeout else "unknown", str(exc), submission="unconfirmed")
        _ask_fit_submission(b, exc.submission)


def _fit_submission_answer_hook(task: dict, answer: str) -> bool:
    if (task.get("category") or "") != FIT_SUBMISSION_CATEGORY or not task.get("business_id"):
        return False
    b = db.business(task["business_id"])
    if not b:
        return True
    who = task.get("answered_by") or caller.MEMBER
    Who = who[:1].upper() + who[1:]
    W = FIT_SUBMISSION_WORDS
    said = " ".join(str(answer).split())[:120]
    if not b["meta"].get("fit_submission_unknown"):
        events.emit("supervisor", W["said_moot"].format(who=Who, answer=said), business_id=b["id"])
        return True
    if not caller.is_member(who) or said.casefold() != W["again"].casefold():
        events.emit("supervisor", (W["said_agent"].format(who=Who, tid=task["id"]) if not caller.is_member(who)
                                   else W["said_unclear"].format(who=Who, answer=said)), business_id=b["id"])
        _ask_fit_submission(b, b["meta"].get("fit_submission_unknown"))
        return True
    lock = _fit_lock(b["id"])
    if not lock.acquire(blocking=False):
        events.emit("supervisor", W["said_busy"].format(who=Who, answer=said), business_id=b["id"])
        _ask_fit_submission(b, b["meta"].get("fit_submission_unknown"))
        return True
    try:
        n = p34.abandon_submissions(b, by=who)
        events.emit("supervisor", W["said_again"].format(who=Who, n=n), business_id=b["id"])
        try:
            p34.ensure_submission_known(b)
        except p34.SubmissionUnknown:
            return True
        _clear_fit_submission_hold(db.business(b["id"]) or b)
    finally:
        lock.release()
    return True


def _clear_fit_submission_hold(b: dict) -> dict:
    """Called only after the durable journal confirms no unresolved send remains."""
    if not b["meta"].get("fit_submission_unknown"):
        return b
    db.merge_meta(b["id"], fit_submission_unknown=None, fit_retry_at=None, fit_error=None)
    db.x("UPDATE tasks SET status='dismissed', updated_at=? WHERE business_id=? AND list='question' "
         "AND category='fit_submission' AND status='open'", (db.now(), b["id"]))
    if b["status"] == "needs_user" and b["status_reason"].startswith(
            ("P34 submission needs reconciliation", f"waiting for your answer: {FIT_SUBMISSION_WORDS['title']}")):
        q = open_main_question(b["id"])
        if q:
            q = waited_question(b["id"]) or q
            set_status(b["id"], "needs_user", f"waiting for your answer: {q['title']}")
        else:
            set_status(b["id"], "running")
    events.state(b["id"], "tasks")
    return db.business(b["id"]) or b


def refresh_fit_submission_hold(b: dict) -> dict:
    if not b["meta"].get("fit_submission_unknown"):
        return b
    lock = _fit_lock(b["id"])
    if not lock.acquire(blocking=False):
        return b
    try:
        p34.ensure_submission_known(b)
    except p34.SubmissionUnknown:
        return b
    else:
        return _clear_fit_submission_hold(b)
    finally:
        lock.release()


def fit_retry_later(b: dict, why: str) -> None:
    n = int(b["meta"].get("fit_failures", 0)) + 1
    wait = FIT_RETRY_MINUTES[min(n, len(FIT_RETRY_MINUTES)) - 1]
    db.merge_meta(b["id"], fit_failures=n, fit_retry_at=time.time() + wait * 60, fit_error=why[:400])
    events.emit("supervisor", f"the P34 fit could not be submitted (attempt {n}: {why[:240]}) — trying again in "
                f"{wait} min", business_id=b["id"])
    if b["status"] == "running":
        set_status(b["id"], "running", f"P34 fit not submitted — trying again in {wait} min")
    if n == 1:
        db.notify(b["id"], "warn", f"“{b['name']}”: the P34 fit could not be submitted ({why[:200]}). It is "
                                   "tried again automatically; nothing was charged.")


def _fit_lock(bid: str) -> threading.Lock:
    with _fit_locks_guard:
        return _fit_locks.setdefault(bid, threading.Lock())


def submit_fit(b: dict, *, mock: bool = False, model: str | None = None, manual: bool = False,
               confidence_correction: float | None = None, created_by: str | None = None,
               window: dict | None = None, policy: str | None = None, blank: list | None = None,
               resent_until: float | None = None, risk: dict | None = None) -> dict | None:
    with _fit_lock(b["id"]):
        b = db.business(b["id"]) or b
        return _submit_fit(b, mock=mock, model=model, manual=manual, confidence_correction=confidence_correction,
                           created_by=created_by, window=window, policy=policy, blank=blank,
                           resent_until=resent_until, **({"risk": risk} if risk is not None else {}))


def submit_fit_background(b: dict) -> None:
    lock = _fit_lock(b["id"])
    if lock.locked():
        return

    def go() -> None:
        try:
            submit_fit(b)
        except Exception:
            events.emit("error", "fit submission failed:\n" + traceback.format_exc()[-1500:], business_id=b["id"])
    threading.Thread(target=go, daemon=True, name=f"fit-{b['id']}").start()


def _validate_sent(b: dict, v: dict) -> dict | None:
    if isinstance(v.get("sent"), dict):
        return v["sent"]
    lv = ((db.business(b["id"]) or {}).get("meta") or {}).get("last_validate") or {}
    return lv.get("sent") if isinstance(lv.get("sent"), dict) else None


def _history_refused(b: dict, errors: list[dict], *, menu: dict | None, who: str, mock: bool, model: str | None,
                     confidence_correction: Any, window: Any, policy: str, blank: Any, risk: Any) -> None:
    _fit_reached_p34(b)
    title, text = label_balance.robot_task(errors)
    try:
        from . import attempts
        attempts.record(b, menu_id=(menu or {}).get("id"), status="rejected", outcome="history_refused",
                        error="\n".join(f"- {e.get('code')}: {e.get('detail')}" for e in errors)[:4000],
                        created_by=who,
                        params={"engine": "p34-mock" if mock else "p34", "model": model,
                                "confidence_correction": confidence_correction, "mock": mock, "window": window,
                                "label_policy": policy, **({"label_blank": blank} if blank else {}),
                                **p34._risk_params(risk)})
    except Exception as e:
        events.emit("error", f"recording the rejected fit attempt failed: {e}", business_id=b["id"])
    set_stage(b["id"], "assemble", "the app held the fit: its check of the history's outcomes")
    queue_main(db.business(b["id"]), text, title=title)
    return None


def _as_sent(b: dict, window: dict | None, policy: str | None, blank: list | None,
             risk: dict | None = None) -> dict:
    if window is None and policy is None and blank is None and risk is None:
        return b
    out = dict(b)
    if window is not None:
        w = p34.norm_window(window)
        out["fit_data"] = json.dumps(w) if w else ""
    if policy is not None:
        out["label_policy"] = p34.norm_policy(policy)
    if blank is not None:
        nb = p34.norm_blank(blank)
        out["label_blank"] = json.dumps(nb) if nb else ""
    if risk is not None:
        from . import risk_cut
        out["label_risk"] = risk_cut.dumps(p34._risk_arg(b, risk))
    return out


def _allowance_refused(b: dict, why: str, *, resent_until: float | None = None, menu: Any = _OPEN_MENU,
                       was: str | None = None) -> None:
    from . import menus
    bid = b["id"]
    a = safety.fit_allowance(bid)
    m = menus.current(bid) if menu is _OPEN_MENU else menu
    business_repair.unsent(bid, (m or {}).get("id"), "budget", why, code="fit_allowance")
    auto, ends, short = fit_promise(b, a, menu=m, resent_until=resent_until)
    words = safety.fit_cap_refusal(a, why, to="member", name=b["name"], auto=auto, ends=ends, short=short,
                                   v3=safety.cache_offered(b))
    key = hashlib.sha1(words.encode()).hexdigest()[:16]
    with db._write_lock:
        cur = db.business(bid) or b
        status, reason = ("limited", was) if was is not None else (cur.get("status"), cur.get("status_reason"))
        told = ((status == "limited" and safety.is_fit_cap(reason))
                or (cur.get("meta") or {}).get("fit_cap_told") == key)
        set_status(bid, "limited", why)
        if not told:
            db.merge_meta(bid, fit_cap_told=key)
    if m and not (m.get("meta") or {}).get("allowance_held"):
        menus._patch_meta(m["id"], {"allowance_held": time.time()})
    if told:
        return None
    db.notify(bid, "warn", words)
    return None


def _submit_fit(b: dict, *, mock: bool, model: str | None, manual: bool,
                confidence_correction: float | None = None, created_by: str | None = None,
                window: dict | None = None, policy: str | None = None, blank: list | None = None,
                resent_until: float | None = None, risk: dict | None = None) -> dict | None:
    from . import flags, menus, p34_context, ram
    try:
        recovered = p34.ensure_submission_known(b)
    except p34.SubmissionUnknown as exc:
        fit_submission_unknown(b, exc)
        return None
    b = _clear_fit_submission_hold(b)
    if recovered:
        return recovered
    if not flags.run_on(b):
        if b["stage"] in flags.RUN_STAGES:
            flags.hold(b, "the P34 fit")
        return None
    held = "" if mock else instrument_fit_hold(b)
    if held:
        return _instrument_fit_held(b, held)
    f = latest_fit(b["id"])
    if holds_business(f):
        return None
    if not manual and _pending_fit(b):
        return None
    if not manual and not mock:
        kind, held = _fit_held(b)
        if held:
            return _held_fit(b, kind, held)
    if not manual and b["meta"].get("maint_hold"):
        from . import maintenance
        if maintenance.holds_collectors(b):
            return None
    if not manual:
        from . import market_updates
        if market_updates.holds_fit(b):
            return None
    ok, why = safety.allow("fit", b, reuse=True) if not manual else (True, "")
    if not ok:
        set_status(b["id"], "limited", why)
        db.notify(b["id"], "warn", f"“{b['name']}”: {why}. Raise it in Settings or press “Fit now”.")
        return None
    who = created_by or ("member" if manual else "supervisor")
    menu = menus.current(b["id"])
    if menus.result_waits(menu):
        events.emit("supervisor", "the P34 fit is not sent: " + menus.result_waits_words(b, menu), business_id=b["id"])
        return None
    from . import warmup
    if menus.expired_for_fit(menu) and not warmup.ignores_expiry(b, menu, mock=mock, manual=manual, model=model):
        return _fit_menu_expired(b, menu)
    dec = None
    capped = "" if manual or mock else safety.fit_cap_reason(b["id"])
    v3 = (_v3_decision_inputs(b, menu, model=model, cc=confidence_correction, manual=manual, window=window,
                              policy=policy, blank=blank, risk=risk)
          if not mock and account.capabilities()["p34"] else None)
    if v3:
        as_sent, dmodel, dcc = v3
        if not capped or allowance_spares(p34_context.decide(as_sent, menu, model=dmodel, preview=True, cc=dcc)):
            dec = p34_context.decide(as_sent, menu, model=dmodel, record=True, cc=dcc, hold=not manual)
    if capped and not allowance_spares(dec):
        return _allowance_refused(b, capped, resent_until=resent_until, menu=menu)
    if dec and dec["action"] == "hold":
        return _hold_on_data(b, menu, dec)
    role = "reuse" if dec and dec["role"] == "reuse" else "full"
    warm = warmup.eligible(b, menu, dec)
    from . import fit_burst
    if not manual and not (dec and p34_context.skip_precheck(dec)) and (fw := fit_burst.precheck(b)):
        business_repair.unsent(b["id"], (menu or {}).get("id"), "budget", fit_burst.unsent(fw), code="fit_window")
        fit_burst.wait(b, fw)
        return None
    late = (menus.too_late_to_send(b, menu, role=role) if not manual and menu and menus._refittable(menu)
            and account.capabilities()["p34"] and not warm else None)
    if late and not menus.is_probe(menu) and menus.probe_due(b):
        menus.mark_probe(b, menu, late)
        menu = menus.get(menu["id"]) or menu
    if late and not menus.is_probe(menu):
        return _fit_menu_expired(b, menu, after="short", role=role)
    if not manual and not late and b["meta"].get("fit_probe_clock") and not menus.is_probe(menu):
        db.merge_meta(b["id"], fit_probe_clock=None)
    if dec and dec["action"] == "wait" and not manual:
        return _context_wait(b, dec)
    if not manual:
        fp = (menu or {}).get("meta", {}).get("fit_params") or {}
        model = model or fp.get("model") or None
    confidence_correction = fit_selectivity(b)
    attempt = int(b["meta"].get("fit_attempt", 0)) + 1
    db.merge_meta(b["id"], fit_attempt=attempt)
    window = p34.window_of(b) if window is None else p34.norm_window(window)
    window = p34.resolve_window(b["folder"], window, p34.horizon_of(b))
    policy = p34.policy_of(b) if policy is None else p34.norm_policy(policy)
    blank = p34.blank_of(b) if blank is None else p34.norm_blank(blank)
    risk = p34._risk_arg(b, risk)
    b = {**b, "fit_data": json.dumps(window) if window else "", "label_policy": policy,
         "label_blank": json.dumps(blank) if blank else ""}
    if risk or b.get("label_risk"):
        from . import risk_cut
        b["label_risk"] = risk_cut.dumps(risk)
    if not account.capabilities()["p34"]:
        return local_model.run_local_fit(b, created_by=who)
    submitting = False
    try:
        if dec and dec["role"] == "reuse":
            v = p34_context.check_menu(b, dec)
        else:
            v = p34.validated_for(b, window)
            if v:
                events.emit("supervisor", "P34 /validate passed on these same tables at "
                            + time.strftime("%H:%M:%S UTC", time.gmtime(float(v["at"])))
                            + " — the fit is sent without validating them again", business_id=b["id"])
            else:
                v = p34.validate(b, send_by=None if warm else menus.send_by(menu))
        if not v.get("ok"):
            errs = "\n".join(f"- {e.get('code')}: {e.get('detail')}" for e in v.get("errors", []))
            if label_balance.is_refusal(v.get("errors")):
                return _history_refused(b, v.get("errors") or [], menu=menu, who=who, mock=mock, model=model,
                                        confidence_correction=confidence_correction, window=window, policy=policy,
                                        blank=blank, risk=risk)
            _fit_reached_p34(b)
            try:
                from . import attempts
                attempts.record(b, menu_id=(menu or {}).get("id"), status="rejected", outcome="validate_rejected",
                                error=errs, created_by=who,
                                params={"engine": "p34-mock" if mock else "p34", "model": model,
                                        "confidence_correction": confidence_correction, "mock": mock,
                                        "window": window, "label_policy": policy,
                                        **({"label_blank": blank} if blank else {}),
                                        **(p34._risk_params(risk, _validate_sent(b, v)) if risk else {})})
            except Exception as e:
                events.emit("error", f"recording the rejected fit attempt failed: {e}", business_id=b["id"])
            set_stage(b["id"], "assemble", "validate failed before the fit")
            from .fit_window import short
            amount = (f"\nP34 was sent only the {short(window)} — the app's cap, the most one request may carry: a "
                      "request still too big is the member's to know about (`hcb ask`); never trim the history for "
                      "it." if window.get("cap") else
                      f"\nP34 was sent only the {short(window)} (the member's fit data amount): an error that the "
                      "request is too big is the member's to fix (less data on the Data tab — tell them with "
                      "`hcb ask`); never trim the history for it." if window else "")
            if v.get("label_policy"):
                amount += f"\n{v['label_policy']}"
            if not window and any(e.get("code") == "menus.row_budget" for e in v.get("errors", [])):
                amount += ("\nOver P34's row limit, the better remedy is the member's fit data amount (less data under "
                           "“Data used for the fit” on the Data tab — the full history stays on disk): ask them with "
                           "`hcb ask`; trim the table itself only as skills/p34-contract.md says (whole older menus).")
            queue_main(db.business(b["id"]), f"P34 /validate rejected the tables:\n{errs}\nFix every error, "
                       f"`hcb p34 validate` until ok, then `hcb done`.{amount}", title="Fix the tables")
            return None
        cur = db.business(b["id"]) or b
        if not flags.run_on(cur):
            events.emit("supervisor", "the P34 fit is not sent: " + flags.run_refusal(cur).split(" — ")[0]
                        + (" (the business was archived)" if cur["status"] == "archived" else ""), business_id=b["id"])
            if flags.data_on(cur) and cur["stage"] in flags.RUN_STAGES:
                flags.hold(cur, "the P34 fit")
            return None
        fresh = menus.get(menu["id"]) if menu else None
        if menus.expired_for_fit(fresh) and not warm:
            return _fit_menu_expired(cur, fresh, after="validate")
        if not manual and not mock:
            kind, held = _fit_held(cur)
            if held:
                return _held_fit(cur, kind, held)
        def still_in_time() -> str | None:
            cur_m = menus.get(menu["id"]) if menu else None
            return menus.too_late_to_send(b, cur_m) if cur_m and not manual and not warm else None

        submitting = True
        deadline = None if warm else menus.send_by(fresh)

        try:
            res = p34.submit_fit(b, mock=mock, model=model, attempt=attempt,
                                 confidence_correction=confidence_correction, created_by=who,
                                 send_by=deadline, max_updates=fit_burst.max_updates_for(b),
                                 decision=dec, still_in_time=still_in_time, may_wait=not manual,
                                 full_refused=capped)
        except p34.P34Error as e:
            fw = None if manual or mock else fit_burst.is_refusal(e)
            sent = model or db.get_setting("p34_model", p34.V2_MODEL) or p34.V2_MODEL
            if not (fw and fit_burst.deeper_only(fw) and sent != p34.V2_MODEL):
                raise
            events.emit("supervisor", fit_burst.WORDS["default_instead"].format(
                label=fw["label"], model=sent, resets=fit_burst._utc(fw.get("resets_at"))), business_id=b["id"])
            model = p34.V2_MODEL
            res = p34.submit_fit(b, mock=mock, model=model, attempt=attempt,
                                 confidence_correction=confidence_correction, created_by=who,
                                 send_by=deadline, max_updates=fit_burst.max_updates_for(b),
                                 still_in_time=still_in_time, may_wait=not manual, full_refused=capped)
    except p34.SubmissionUnknown as exc:
        fit_submission_unknown(b, exc)
        return None
    except p34.FullRefused as exc:
        _fit_reached_p34(b)
        return _allowance_refused(db.business(b["id"]) or b, safety.fit_cap_reason(b["id"]) or exc.why,
                                  resent_until=resent_until, menu=menus.current(b["id"]))
    except p34.ContextWait as exc:
        return _context_wait(b, {"context_id": (dec or {}).get("context_id"), "retry_after": exc.retry_after,
                                 "why": str(exc)})
    except p34.HistoryRefused as exc:
        return _history_refused(b, exc.errors, menu=menu, who=who, mock=mock, model=model,
                                confidence_correction=confidence_correction, window=window, policy=policy,
                                blank=blank, risk=risk)
    except (ram.HostRefused, p34.BuildDeferred) as exc:
        db.merge_meta(b["id"], fit_retry_at=time.time() + p34.DEFERRED_RETRY_S, fit_error=str(exc)[:400])
        events.emit("supervisor", f"the P34 fit {p34.deferred_words(exc)}; no request was sent: {str(exc)[:240]}",
                    business_id=b["id"])
        return None
    except p34.TooLate as exc:
        cur = db.business(b["id"]) or b
        fresh = menus.get(menu["id"]) if menu else None
        if fresh and menus._refittable(fresh):
            return _fit_menu_expired(cur, fresh, after="short" if isinstance(exc, p34.TooLateToSend) else "request")
        events.emit("supervisor", "the P34 fit is not sent: its menu expired while its request waited for memory",
                    business_id=b["id"])
        return None
    except ram.Stopped as e:
        events.emit("supervisor", f"the P34 fit is not sent: {e}", business_id=b["id"])
        return None
    except p34.P34Error as e:
        free = p34.free_key_refusal(e)
        if not mock:
            code = ("free_key_limit" if free is not None else "fit_window" if fit_burst.is_refusal(e) else
                    "wallet" if e.status == 429 and "balance" in str(e.detail).lower() else
                    "timeout" if e.status in (408, 504) else "")
            reason = ("time" if code == "timeout" else "budget" if code else
                      ("intake" if submitting else "validation") if e.status in (400, 413, 422) else "technical")
            business_repair.unsent(b["id"], (menu or {}).get("id"), reason, f"HTTP {e.status} {e.detail}",
                                   submission="rejected" if submitting else "not_sent", code=code)
        if free is not None:
            free_key_blocked(b, free.message)
            return None
        if fw := fit_burst.is_refusal(e):
            fit_burst.wait(b, fw, manual=manual)
            return None
        if e.status == 429 and "balance" in str(e.detail).lower():
            enter_budget_pause(f"P34 wallet: {e.detail}")
            return None
        if e.status >= 500 or e.status in (408, 429):
            fit_retry_later(b, f"P34 answered HTTP {e.status}: {json.dumps(e.detail, default=str)[:200]}")
            return None
        _fit_reached_p34(b)
        set_stage(b["id"], "assemble", "P34 refused the request")
        queue_main(db.business(b["id"]), f"P34 refused the fit request (HTTP {e.status}):\n"
                   f"{json.dumps(e.detail, default=str)[:4000]}\nFix the cause, `hcb p34 validate`, then `hcb done`.",
                   title="Fix the request")
        return None
    except ValueError as e:
        held = "" if mock else instrument_fit_hold(db.business(b["id"]) or b)
        if held and str(e) == held:
            return _instrument_fit_held(b, held)
        if not mock and not manual:
            kind, held = _fit_held(db.business(b["id"]) or b)
            if held and str(e) == held:
                return _held_fit(db.business(b["id"]) or b, kind, held)
        _fit_reached_p34(b)
        set_stage(b["id"], "assemble", str(e))
        queue_main(db.business(b["id"]), f"Cannot build the fit request: {e}. Assemble the tables, then `hcb done`.",
                   title="Assemble the tables")
        return None
    except (httpx.HTTPError, OSError) as e:
        if not mock:
            timeout = isinstance(e, (httpx.TimeoutException, TimeoutError))
            business_repair.unsent(b["id"], (menu or {}).get("id"), "time" if timeout else "technical",
                                   type(e).__name__, submission="unconfirmed" if submitting else "not_sent")
        fit_retry_later(b, f"P34 did not answer ({type(e).__name__}: {str(e)[:200] or 'no detail'})")
        return None
    except Exception as e:
        events.emit("error", "fit submission failed:\n" + traceback.format_exc()[-1500:], business_id=b["id"])
        fit_retry_later(b, f"{type(e).__name__}: {str(e)[:200] or 'no detail'}")
        return None
    _fit_reached_p34(b)
    cur = db.business(b["id"]) or b
    sid = (res or {}).get("session_id") if isinstance(res, dict) else None
    sent = db.q1("SELECT request, menu_id FROM fits WHERE id=?", (sid,)) if warm and sid else None
    if sent and p34.context_role(sent) == "build":
        warmup.mark(cur, menus.get(sent.get("menu_id") or menu["id"]) or menu, dec, sid)
    elif sid and dec and dec.get("role") == "reuse":
        warmup.reused(b["id"])
    if cur["status"] == "archived":
        from . import archive
        try:
            archive.cancel_fits(cur)
        except Exception as e:
            events.emit("error", f"cancelling the fit sent after the archive failed: {e}", business_id=b["id"])
        return res
    if _research_due(b):
        queue_subtask(b, "research_execution", "Research execution", prompts.action_prompt("research_execution", None))
    return res


INSTRUMENT_HOLD_RECHECK_S = 300
INSTRUMENT_STATE_CHECK_S = 300
COMPETITION_CHECK_S = 3600


def instrument_fit_hold(b: dict) -> str:
    try:
        from . import instrument
        return instrument.fit_hold(b)
    except Exception:
        return ""


def _instrument_fit_held(b: dict, why: str) -> None:
    db.merge_meta(b["id"], fit_retry_at=time.time() + INSTRUMENT_HOLD_RECHECK_S, fit_error=why[:400])
    try:
        from . import business_change, instrument
        if why == instrument.WORDS["short_hold"]:
            business_change.end_at_held_fit(business_change.running(b["id"]), instrument.WORDS["short_change_done"])
    except Exception as e:
        events.emit("error", f"ending the instrument change at its held fit: {e}", business_id=b["id"])
    if _every(f"instrument-hold:{b['id']}", 3600):
        events.emit("supervisor", f"the P34 fit is not sent: {why}", business_id=b["id"])
    return None


COSTS_HOLD_RECHECK_S = 60.0
RISK_STEP_BACK_WHY = "the risk strategy changed — the outcomes are rebuilt with it before the fit"


def _fit_held(b: dict) -> tuple[str, str]:
    try:
        from . import cost_structure
        held = cost_structure.fit_hold(b)
        if held:
            return "costs", held
        if b.get("risk_brief"):
            from . import risk
            held = risk.fit_hold(b)
            if held:
                return "risk", held
    except Exception:
        pass
    return "", ""


def _held_fit(b: dict, kind: str, why: str) -> None:
    return _risk_fit_held(b, why) if kind == "risk" else _costs_fit_held(b, why)


def _risk_fit_held(b: dict, why: str) -> None:
    """_submit_fit: the risk strategy changed in a way that needs the outcomes built again, and they are not (risk_step.fit_hold) — nothing is sent, never a failure counted."""
    bid = b["id"]
    db.merge_meta(bid, fit_retry_at=time.time() + COSTS_HOLD_RECHECK_S, fit_error=why[:400])
    try:
        from . import business_change, cost_structure, risk_step
        c = business_change.active(bid)
        waits = bool(c and c.get("kind") == risk_step.KIND and c["status"] == "waiting")
        if not c:
            risk_step.owed_tick(db.business(bid) or b)
        elif not waits and c["status"] == "running" and cost_structure._fit_free(b):
            act = risk_step.ride_running(b)
            if act:
                db.merge_meta(bid, fit_error=None, fit_retry_at=None, p34_model_wait=None)
                set_stage(bid, "collect", RISK_STEP_BACK_WHY)
                business_change._queue_stage(db.business(bid) or b, business_change.get(act["id"]) or act)
    except Exception as e:
        events.emit("error", f"stepping back for the risk strategy: {e}", business_id=bid)
    if _every(f"risk-hold:{bid}", 3600):
        events.emit("supervisor", f"the P34 fit is not sent: {why}", business_id=bid)
    return None


def _risk_step_back(b: dict) -> bool:
    try:
        if b.get("stage") != "fit" or not b.get("risk_brief") or _fit_lock(b["id"]).locked():
            return False
        from . import cost_structure, risk, risk_step
        cur = db.business(b["id"]) or b
        held = risk.fit_hold(cur)
        c = risk_step.change_of(b["id"])
        if not held or not cost_structure._fit_free(cur) or (c and c["status"] == "waiting"):
            return False
        _risk_fit_held(cur, held)
        return (db.business(b["id"]) or cur)["stage"] == "collect"
    except Exception as e:
        events.emit("error", f"stepping back for the risk strategy: {e}", business_id=b.get("id"))
        return False


def _costs_fit_held(b: dict, why: str) -> None:
    bid = b["id"]
    db.merge_meta(bid, fit_retry_at=time.time() + COSTS_HOLD_RECHECK_S, fit_error=why[:400])
    try:
        from . import business_change, cost_structure
        c = business_change.active(bid)
        waits = bool(c and c.get("kind") == cost_structure.KIND and c["status"] == "waiting")
        if not waits and cost_structure._fit_free(b):
            db.merge_meta(bid, fit_error=None, fit_retry_at=None, p34_model_wait=None)
            set_stage(bid, "assemble", "the cost structure changed — the history and the menu are re-assembled with "
                                       "it before the fit")
            start_stage(db.business(bid) or b)
    except Exception as e:
        events.emit("error", f"stepping back for the cost structure: {e}", business_id=bid)
    if _every(f"costs-hold:{bid}", 3600):
        events.emit("supervisor", f"the P34 fit is not sent: {why}", business_id=bid)
    return None


def _costs_step_back(b: dict) -> bool:
    try:
        if b.get("stage") != "fit" or _fit_lock(b["id"]).locked():
            return False
        from . import cost_structure
        cur = db.business(b["id"]) or b
        held = cost_structure.fit_hold(cur)
        c = cost_structure.change_of(b["id"])
        if not held or not cost_structure._fit_free(cur) or (c and c["status"] == "waiting"):
            return False
        _costs_fit_held(cur, held)
        return (db.business(b["id"]) or cur)["stage"] == "assemble"
    except Exception as e:
        events.emit("error", f"stepping back for the cost structure: {e}", business_id=b.get("id"))
        return False


def _context_wait(b: dict, dec: dict) -> None:
    retry = float(dec.get("retry_after") or p34.DEFERRED_RETRY_S)
    db.merge_meta(b["id"], fit_retry_at=time.time() + retry, fit_error=None,
                  p34_context_wait={"context_id": dec.get("context_id"), "at": time.time(), "eta_s": dec.get("eta_s")})
    if _every(f"ctx-wait:{b['id']}", 600):
        events.emit("supervisor", f"the P34 fit waits for the context being built ({dec.get('context_id') or '?'}): "
                                  f"{dec.get('why') or ''} — asked again within {int(retry)} s", business_id=b["id"])
    return None


def _fit_menu_expired(b: dict, m: dict, *, after: str = "", role: str | None = None) -> None:
    from . import menus
    text = menus.expire_unsent(b, m, after=after, role=role)
    events.emit("supervisor", text[0].upper() + text[1:], business_id=b["id"])
    cur = db.business(b["id"]) or b
    ahead = False
    if after == "short":
        starved(cur)
        try:
            from . import p34_context
            ahead = p34_context.preload(cur, f"menu #{m['seq']}'s fit could not answer before its expiry")
        except Exception as e:
            events.emit("error", f"building the context ahead failed: {e}", business_id=b["id"])
    if after == "short" and time.time() - float(cur["meta"].get("fit_short_told_at") or 0) > FIT_SHORT_TELL_S:
        db.merge_meta(b["id"], fit_short_told_at=time.time())
        sz, rows = None, ""
        if not ahead:
            try:
                from .fit_window import _short
                ev = menus.fit_need(cur, role=role)
                sz = ev["size"] if menus.less_history_helps(ev) else None
                rows = _short(sz["rows"]) if sz else ""
            except Exception:
                sz = None
        db.notify(b["id"], "warn", f"“{b['name']}”: {text} — " + (
            "its fit had to build a fresh P34 context, so that context is built ahead now: the next menu's fit reuses "
            "it (minutes instead of a full fit)." if ahead else
            "while its menus stay valid for less time than a fit takes, no fit can be used: lengthen the menus' "
            "validity (the Schedule tab's “menu valid for”, or tell the robot how long the offers really stay valid)."
            + (f" Full fits on this much history (about {rows} rows) are this slow here: less history under “Data "
               "used for the fit” on the Data tab makes them faster." if sz else "")
            + (" One menu a day still sends its fit as a probe, to check whether P34 is faster again."
               if menus.operating(cur) else "")))
    if cur["stage"] == "fit":
        _menu_gone_at_fit(cur)
    return None


def assembly_skip(b: dict, now: float | None = None) -> dict | None:
    from . import menus
    try:
        if not account.capabilities()["p34"]:
            return None
        from . import no_data_hold
        return menus.assembly_skip(b, now) or no_data_hold.skip(b, now)
    except Exception as e:
        events.emit("error", f"the menu-validity check failed: {e}", business_id=b["id"])
        return None


def starved(b: dict) -> None:
    """Its scheduled menus are skipped, or its fits refused as too late: the clock of the daily probe starts (meta.fit_probe_clock — menus.probe_due; ended by a probe done in time or a fit sent as usual)."""
    from . import menus
    if not b["meta"].get("fit_probe_clock") and menus.operating(b):
        db.merge_meta(b["id"], fit_probe_clock=time.time())


def skipped_assembly(b: dict, skip: dict, what: str) -> None:
    if skip.get("kind") == "no_data":
        from . import no_data_hold
        no_data_hold.skipped(b, skip, what)
        return
    bid, now = b["id"], time.time()
    starved(b)
    prev = b["meta"].get("assembly_skip") if isinstance(b["meta"].get("assembly_skip"), dict) else {}
    prev = {} if prev.get("kind") else prev
    db.merge_meta(bid, assembly_skip={"at": now, "since": prev.get("since") or now, "n": int(prev.get("n") or 0) + 1,
                                      "why": skip["why"], "typical_s": skip.get("typical_s"),
                                      "valid_s": skip.get("valid_s"), "what": what[:200]})
    if now - float(b["meta"].get("fit_short_told_at") or 0) > FIT_SHORT_TELL_S:
        db.merge_meta(bid, fit_short_told_at=now)
        if skip.get("ahead"):
            db.notify(bid, "warn", f"“{b['name']}”: {what} was skipped, no robot run — {skip['why']}. The app builds "
                                   "P34's context ahead of the next menu instead; the menus after it reuse it in "
                                   "minutes.")
        else:
            db.notify(bid, "warn", f"“{b['name']}”: {what} was skipped, no robot run — {skip['why']}. Its scheduled "
                                   "menus are skipped (nothing is paid for them) until that changes — one a day still "
                                   "goes as a probe, to check whether P34 is faster again; “Assemble a new menu now” "
                                   "still assembles one.")
    for panel in ("schedule", "menus", "business"):
        events.state(bid, panel)


def _research_due(b: dict) -> bool:
    from . import menus, scheme
    last = db.q1("SELECT MAX(created_at) t FROM runs WHERE business_id=? AND role='research_execution'", (b["id"],))
    last_t = float((last or {}).get("t") or 0)
    if not menus.operating(b):
        since = scheme._reworked_at(b)
        if last_t <= since and scheme._execution_mtime(b) <= since:
            return True
    return time.time() - last_t > RESEARCH_EXECUTION_EVERY_S


def unfinished_empty(f: dict | None) -> bool:
    return bool(f) and f.get("status") == "done" and f.get("engine") == "p34" and p34.ended(f) == "unfinished"


NOT_SUCCEEDED = ("unfinished", "cut", "waited")


def succeeded_sql(a: str = "") -> str:
    return (f"{a}status='done' AND {a}handled_at IS NOT NULL AND COALESCE({a}ended, '') NOT IN "
            f"({', '.join(repr(x) for x in NOT_SUCCEEDED)})")


def p34_side_reset(b: dict, f: dict) -> bool:
    if f.get("status") != "done" or f.get("engine") != "p34" or p34.ended(f) in NOT_SUCCEEDED:
        return False
    meta = b.get("meta") or {}
    n, counted = int(meta.get("p34_side_failures") or 0), [str(x) for x in meta.get("p34_side_fits") or []]
    if not n and not counted:
        return False
    marks = ",".join("?" for _ in counted)
    later = {r["id"] for r in db.q(f"SELECT id FROM fits WHERE business_id=? AND id IN ({marks}) AND submitted_at>?",
                                   (b["id"], *counted, float(f.get("submitted_at") or 0)))} if counted else set()
    keep = [x for x in counted if x in later]
    if n == len(keep) and counted == keep:
        return False
    db.merge_meta(b["id"], p34_side_failures=len(keep), p34_side_fits=keep)
    of = int(db.get_setting("p34_side_attempts_before_escalation", 3))
    events.emit("supervisor", f"P34 fit {f['id']} succeeded: the count of P34-side failures toward an escalation to "
                              f"the HyperC team ({n} of {of}) starts again — it is {len(keep)} now (only failures in a "
                              "row count)", business_id=b["id"])
    return True


def p34_side_stale(b: dict) -> dict:
    counted = [str(x) for x in (b.get("meta") or {}).get("p34_side_fits") or []]
    if not counted:
        return {}
    marks = ",".join("?" for _ in counted)
    rows = db.q("SELECT c.id, (SELECT d.id FROM fits d WHERE d.business_id=c.business_id AND d.engine='p34' AND "
                f"{succeeded_sql('d.')} AND (d.id=c.id OR COALESCE(d.submitted_at, 0)>COALESCE(c.submitted_at, 0)) "
                f"ORDER BY d.submitted_at LIMIT 1) AS done_id FROM fits c WHERE c.business_id=? AND c.id IN ({marks})",
                (b["id"], *counted))
    done = {r["id"]: r["done_id"] for r in rows if r["done_id"]}
    return {x: done[x] for x in counted if x in done}


def p34_side_stale_words(b: dict, stale: dict) -> str:
    meta = b.get("meta") or {}
    n = int(meta.get("p34_side_failures") or 0)
    left = len([x for x in meta.get("p34_side_fits") or [] if str(x) not in stale])
    of = int(db.get_setting("p34_side_attempts_before_escalation", 3))
    gone = ", ".join(x[:8] for x in stale)
    after = ", ".join(sorted({v[:8] for v in stale.values()}))
    return (f"the count of P34-side failures toward an escalation to the HyperC team ({n} of {of}) no longer counts "
            f"fit{'s' if len(stale) > 1 else ''} {gone}: P34 fit {after}, submitted after "
            f"{'them' if len(stale) > 1 else 'it'}, succeeded (only failures in a row count) — it is {left} now")


def p34_side_count(b: dict) -> int:
    with db._write_lock:
        cur = db.business(b["id"]) or b
        stale = p34_side_stale(cur)
        if not stale:
            return int(cur["meta"].get("p34_side_failures") or 0)
        keep = [str(x) for x in cur["meta"].get("p34_side_fits") or [] if str(x) not in stale]
        db.merge_meta(cur["id"], p34_side_failures=len(keep), p34_side_fits=keep)
    words = p34_side_stale_words(cur, stale)
    events.emit("supervisor", words[0].upper() + words[1:], business_id=cur["id"])
    return len(keep)


def p34_side_add(b: dict, f: dict) -> tuple[int, bool]:
    with db._write_lock:
        n = p34_side_count(b)
        cur = db.business(b["id"]) or b
        counted = [str(x) for x in cur["meta"].get("p34_side_fits") or []]
        since = db.q1(f"SELECT 1 FROM fits WHERE business_id=? AND {succeeded_sql()} AND engine='p34' AND id!=? AND "
                      "submitted_at>? LIMIT 1", (cur["id"], f["id"], float(f.get("submitted_at") or 0)))
        if f["id"] in counted or since:
            return n, False
        db.merge_meta(cur["id"], p34_side_failures=n + 1, p34_side_fits=(counted + [f["id"]])[-50:])
        return n + 1, True


def late_p34_side(b: dict, f: dict) -> tuple[str, bool]:
    if f.get("engine") != "p34" or f.get("status") != "failed" or f.get("error_code") not in p34.P34_SIDE_CODES:
        return "", False
    n, added = p34_side_add(b, f)
    if not added:
        return "", False
    of = int(db.get_setting("p34_side_attempts_before_escalation", 3))
    words = (f" {f['error_code']} is a failure on P34's side: it counts toward an escalation to the HyperC team "
             f"({n} of {of} in a row)")
    due = n >= of
    if due and not db.get_setting("auto_escalate", True):
        return words + " — automatic escalation is off in Settings.", False
    return (words if due else words + "."), due


def late_escalation_words(res: dict) -> str:
    if res.get("joined"):
        return f" — it joins the HyperC team's open case {res['joined']} (nothing was sent again)."
    if res.get("delivered"):
        return " — the case went to the HyperC team."
    return (" — but the escalation could not be delivered to the HyperC team: email support@hyperc.com about it (the "
            "count stays, so the next P34-side failure tries again).")


def _fit_reached_p34(b: dict) -> None:
    if b["meta"].get("fit_failures") or b["meta"].get("fit_retry_at"):
        db.merge_meta(b["id"], fit_failures=0, fit_retry_at=None, fit_error=None, fit_window_wait=None)
        cur = db.business(b["id"])
        if cur and cur["status"] == "running" and cur["status_reason"].startswith("P34 fit not submitted"):
            set_status(b["id"], "running")


def free_key_blocked(b: dict, message: str) -> None:
    set_status(b["id"], "needs_user", "not available on a free key — register for full P34")
    db.notify(b["id"], "warn", f"“{b['name']}”: {message[:600]}")
    ask_own(b["id"], "This P34 fit is not available on a free key", body=message,
            options=["I registered — fit again", "Pause"],
            links=[{"title": "Register for full P34", "url": config.REGISTER_URL}])


def on_fit_terminal(b: dict, f: dict) -> None:
    """A finished fit reaches the supervisor (exactly once: hand_off_fit)."""
    from . import attempts, menus
    bid = b["id"]
    before = menus.current(bid)
    if f.get("status") == "done":
        f = {**f, "ended": p34.mark_ended(f, p34.selection(f)["n_selected"])}
    if f.get("engine") == "p34" and f.get("status") in ("done", "failed"):
        f = {**f, "step_ends": p34.mark_steps(f)}
    business_repair.terminal(f)
    for record in (attempts.on_fit_terminal, menus.on_fit_terminal):
        try:
            record(b, f)
        except Exception as e:
            events.emit("error", f"recording the end of fit {f['id']}: {e}", business_id=bid)
    f = db.q1("SELECT * FROM fits WHERE id=?", (f["id"],)) or f
    b = db.business(bid) or b
    from . import deep_step, fit_evidence
    deep_step.on_fit(b, f)
    fit_evidence.note_sweep(b, f)
    from . import risk
    risk.tick(b, "fit", f=f, before=before)
    b = db.business(bid) or b
    if p34_side_reset(b, f):
        b = db.business(bid) or b
    if f["status"] == "done" and escalated_fit_finished(b, f):
        b = db.business(bid) or b
    m = menus.get(f.get("menu_id")) if f.get("menu_id") else None
    if menus.probe_result(b, f):
        b = db.business(bid) or b
    from . import warmup
    warm = warmup.after_fit(b, f, m)
    if warm == "handled":
        return
    if warm == "failed":
        b = db.business(bid) or b
    elif m and _late_result(b, f, m, before):
        return
    if f["status"] == "done":
        from . import investigation
        sel = p34.selection(f)
        if sel["n_selected"] == 0 and f.get("engine") == "p34" and p34.ended_by(f) == p34.WAITED:
            _waited(b, f, m)
            return
        if sel["n_selected"] == 0 and f.get("engine") == "p34" and p34.ended_by(f) == "unfinished":
            if not _retry_failed_again(b, f):
                _unfinished(b, f, m)
            _answered_nothing(db.business(bid) or b, f, m)
            return
        if sel["n_selected"] == 0 and m and menus.operating(b):
            _nothing_selected(b, m, f)
            return
        if sel["n_selected"]:
            from . import portfolio_review
            if portfolio_review.gate(b, f, m) == "reviewing":
                cur = (db.business(bid) or b)["meta"]
                if cur.get("no_selection_streak") or cur.get("first_menu_empty") or cur.get("thin_streak"):
                    db.merge_meta(bid, no_selection_streak=0, no_selection_menu=None, first_menu_empty=0,
                                  first_menu_wait=None, thin_streak=0, thin_menu=None)
                return
            handoff_selection(db.business(bid) or b, f, m)
            return
        db.notify(b["id"], "success" if sel["n_selected"] else "info",
                  f"P34 answered for “{b['name']}”: {sel['n_selected']} selected, predicted "
                  f"profit {float(sel['predicted_profit_sum'] or 0):.2f}." + menus.late_fit_words(m))
        if sel["n_selected"] == 0:
            declined = p34.declined(f, 0)
            verdict = p34.ended_by(f) == "complete" and not deep_step.capped_too_slow(f) and not declined
            n = int(b["meta"].get("first_menu_empty") or 0) + (1 if verdict else 0)
            reviewing = False
            thin = fit_evidence.thin(f) if verdict else None
            if verdict:
                db.merge_meta(bid, first_menu_empty=n)
                if thin:
                    investigation.on_history(b, answered=False)
                else:
                    investigation.on_empty(b)
                _risk_on_menu(db.business(bid) or b, False, f)
                if not thin and FIRST_MENU_REFUSED_REVIEW <= n <= FIRST_MENU_EMPTY_INVESTIGATE:
                    from . import labels
                    refused = p34.refused_words(f)
                    why = (f"P34 finished its analysis of {n} first-menu fit{'' if n == 1 else 's'} in a row "
                           "and selected nothing" + (f" — its models refused the history ({refused})" if refused else ""))
                    if n == FIRST_MENU_EMPTY_INVESTIGATE:
                        reviewing = labels.review_refused(db.business(bid) or b, why, confirm=True)
                    else:
                        labels.review_refused(db.business(bid) or b, why)
            set_stage(b["id"], "assemble", "P34 selected nothing" + (
                f" — {p34.declined_words(declined, again=False)}" if declined else
                f" — {fit_evidence.thin_words(thin)}" if thin else ""))
            if verdict and n >= FIRST_MENU_EMPTY_INVESTIGATE and not reviewing and thin \
                    and _investigate(db.business(bid) or b, THIN_WORDS["first"].format(
                        n=n, model=thin.get("model") or "its last step"), kind=investigation.HISTORY, f=f, thin=thin,
                        first=True):
                return
            if verdict and n >= FIRST_MENU_EMPTY_INVESTIGATE and not reviewing and not thin \
                    and _investigate(db.business(bid) or b, f"P34 finished its analysis of {n} first-menu fits "
                                                            "in a row and selected nothing", f=f, first=True):
                return
            if verdict and n < FIRST_MENU_EMPTY_INVESTIGATE:
                events.emit("supervisor", "P34 selected nothing — collecting more data and features",
                            business_id=b["id"])
                queue_main(db.business(b["id"]), prompts.action_prompt("add_features", None, features_task(b, f)),
                           title="More data & features", meta={"first_improvement": True})
                return
            first_menu_waits(db.business(bid) or b, f, n=n, verdict=verdict, reviewing=reviewing, declined=declined)
            return
        return
    if f.get("error_code") == p34.FreeKeyLimit.CODE:
        free_key_blocked(b, f.get("feedback") or "not available on a free key")
        return
    from . import p34_context
    if p34_context.mismatched(f):
        events.emit("supervisor", f"P34 fit {f['id']}: P34 could not reuse the kept context for menu "
                                  f"#{(m or {}).get('seq', '?')} — its fit goes again with the whole history",
                    business_id=b["id"])
        cur = menus.current(bid)
        if m and cur and cur["id"] == m["id"]:
            submit_fit_background(db.business(bid) or b)
        return
    if _retry_failed_again(b, f):
        return
    db.notify(b["id"], "warn", f"P34 fit {f['id']} failed ({f.get('error_code') or 'see feedback'}); the robot is diagnosing.")
    queue_subtask(b, "diagnosis", f"Diagnose fit {f['id'][:8]}",
                  prompts.diagnosis_prompt(f, p34_side_count(b), diagnosis_case(b)))


def handoff_selection(b: dict, f: dict, m: dict | None, *, released_critical: bool = False,
                      counted: bool = False) -> None:
    from . import investigation, menus
    bid = b["id"]
    b = db.business(bid) or b
    sel = p34.selection(f)
    if not released_critical:
        db.notify(b["id"], "success" if sel["n_selected"] else "info",
                  f"P34 answered for “{b['name']}”: {sel['n_selected']} selected, predicted "
                  f"profit {float(sel['predicted_profit_sum'] or 0):.2f}." + menus.late_fit_words(m))
    if sel["n_selected"] and (b["meta"].get("no_selection_streak") or b["meta"].get("first_menu_expiries")
                              or b["meta"].get("first_menu_empty") or b["meta"].get("thin_streak")):
        db.merge_meta(bid, no_selection_streak=0, no_selection_menu=None, first_menu_expiries=0,
                      first_menu_empty=0, first_menu_wait=None, thin_streak=0, thin_menu=None)
    if sel["n_selected"] and not counted:
        investigation.on_selection(db.business(bid) or b)
        _risk_on_menu(db.business(bid) or b, True, f)
    set_stage(b["id"], "execute", "P34 result received")
    start_stage(db.business(b["id"]))
    from . import portfolio_review
    portfolio_review.after_handoff(db.business(bid) or b, f, m)


def _late_result(b: dict, f: dict, m: dict, before: dict | None) -> bool:
    from . import menus
    bid = b["id"]
    was_current = bool(before and before["id"] == m["id"])
    other = bool(m.get("fit_id") and m["fit_id"] != f["id"]
                 and _live(db.q1("SELECT status FROM fits WHERE id=?", (m["fit_id"],))))
    if was_current and m["status"] != "expired" and not other:
        return False
    now_cur = menus.current(bid)
    nothing = f["status"] == "done" and m["status"] == "expired" and not p34.selection(f)["n_selected"]
    ended = p34.ended_by(f) if nothing else "complete"
    level = "info"
    if f["status"] == "done":
        if nothing:
            text = ({"unfinished": f"P34 could not finish its analysis of menu #{m['seq']}",
                     "cut": f"P34 stopped before finishing and selected nothing on menu #{m['seq']}",
                     p34.WAITED: f"P34 answered menu #{m['seq']} without the models it was still building "
                                 f"({p34.waited_words(f)})"}.get(ended, f"P34 selected nothing on menu #{m['seq']}")
                    + ", and its result arrived after the menu expired — recorded")
        elif m["status"] == "expired" and ((m.get("meta") or {}).get("kept_released") or {}).get("fit_id") == f["id"]:
            text = (f"the result for menu #{m['seq']} arrived after its kept fit was released "
                    f"({m['meta']['kept_released'].get('why') or 'its hold ended'}) — recorded, "
                    f"{menus.RELEASED_LATE}")
        elif m["status"] == "expired":
            text = f"the result for menu #{m['seq']} arrived after it expired — recorded, not executed"
        elif other:
            text = f"an earlier fit of menu #{m['seq']} finished while fit {m['fit_id']} runs — recorded, not executed"
        elif now_cur and now_cur["id"] != m["id"]:
            text = (f"the result for menu #{m['seq']} arrived after menu #{now_cur['seq']} started — recorded, "
                    "not executed")
        else:
            text = (f"the result for menu #{m['seq']} arrived after it closed "
                    f"({menus.STATUS_WORDS.get(m['status'], m['status'])}) — recorded, not executed")
        note, event = f"“{b['name']}”: P34 answered fit {f['id']}, but {text}.", f"P34 fit {f['id']}: {text}"
        if nothing:
            note = (f"“{b['name']}”: {text} (fit {f['id']}) — no trade this time; the next scheduled menu tries "
                    "again.")
    else:
        fit = f"fit {f['id'][:8]} failed ({f.get('error_code') or 'no error code'})"
        if m["status"] == "expired":
            text = f"{fit} after menu #{m['seq']} expired — recorded, not diagnosed"
        elif other:
            text = f"{fit}, an earlier fit of menu #{m['seq']}, while fit {m['fit_id'][:8]} runs — recorded, not diagnosed"
        elif now_cur and now_cur["id"] != m["id"]:
            text = f"{fit} after menu #{now_cur['seq']} started — recorded, not diagnosed"
        else:
            text = (f"{fit} after menu #{m['seq']} closed ({menus.STATUS_WORDS.get(m['status'], m['status'])}) — "
                    "recorded, not diagnosed")
        counted, due = late_p34_side(b, f)
        if due:
            counted += late_escalation_words(escalate(db.business(bid) or b, f, auto=True))
            b = db.business(bid) or b
            level = "info" if counted.endswith(("went to the HyperC team.", "(nothing was sent again).")) else "warn"
        note = f"“{b['name']}”: P34 {text}. The next menu is fitted afresh.{counted}"
        event = f"P34 {text}" + (f";{counted.rstrip('.')}" if counted else "")
    events.emit("supervisor", event, business_id=bid)
    db.notify(bid, level, note)
    events.state(bid, "fits")
    if b["stage"] == "fit" and not holds_business(latest_fit(bid)) and not menus.current(bid):
        if menus.operating(b):
            set_stage(bid, "monitor", text)
            idle(db.business(bid) or b, text)
        elif m["status"] == "expired":
            _reassemble_expired_first_menu(b, m)
        else:
            set_stage(bid, "assemble", f"menu #{m['seq']} cannot be used — the first menu is assembled again")
            start_stage(db.business(bid) or b)
    from . import deep_step, fit_evidence
    if nothing and was_current and menus.operating(b) and ended == "complete" and not deep_step.capped_too_slow(f) \
            and not p34.declined(f, 0):
        _no_selection_streak(db.business(bid) or b, f"P34 selected nothing on menu #{m['seq']}", m["id"],
                             thin=fit_evidence.thin(f))
    elif nothing and was_current and ended == "unfinished":
        _answered_nothing(db.business(bid) or b, f, m)
    return True


FEATURES_EXTRA = ("P34 selected no deal on this menu (often: too little labelled history or weak features). Grow "
                  "labelled history and aligned features, rebuild, validate, `hcb done`.")
HISTORY_EXTRA = ("P34 selected no deal on this menu, and its models said the history is too small to learn from "
                 "({words}). New feature columns do not answer that: add NONE in this run. Grow the labelled history "
                 "instead — more past menus with known outcomes (a longer backfill, older data, the outcomes that "
                 "completed since) — rebuild, validate, `hcb done`.")
FIRST_MENU_WORDS = {
    "growth": ("P34 found nothing worth trading on the first menu. It finished its analysis of {n} first-menu "
               "fit{s} in a row and selected nothing{small}, and {inv}. More features are not added by themselves: the "
               "first menu is assembled and fitted again once the history has grown by a tenth{goal} — on {until} at "
               "the latest."),
    "unmeasured": ("P34 found nothing worth trading on the first menu. It finished its analysis of {n} first-menu "
                   "fit{s} in a row and selected nothing{small}, and {inv}. More features are not added by themselves: "
                   "the history's size is not measured yet, so the first menu is assembled and fitted again on "
                   "{until}."),
    "review": ("A senior review of the outcomes is {state}. P34 selected nothing on the first menu. "
               "The next fit waits for the review to finish or the history to grow by a tenth, "
               "up to {hours} hours after the empty result."),
    "cut": ("P34 stopped before finishing its analysis of the first menu and selected nothing. That is no verdict on "
            "the menu, so nothing is changed: the first menu is assembled and fitted again in {h} h."),
    "declined": ("P34's model declined to trade the first menu: {words}. No features are added: the first menu is "
                 "assembled and fitted again {when}."),
    "declined_when": "once the history has grown by a tenth{goal} — on {until} at the latest",
    "declined_unmeasured": "on {until} (the history's size is not measured yet)",
    "notice_declined": ("“{name}”: P34's model declined to trade the first menu — {words}. It is assembled and fitted "
                        "again {when} — no features are added meanwhile."),
    "plain": ("P34 found nothing worth trading on the first menu. More features are not added by themselves: the "
              "first menu is assembled and fitted again in {h} h."),
    "inv": "the investigation of why ran on {date}",
    "inv_chose": "the investigation of why ran on {date} (you chose “{answer}”)",
    "no_inv": "no investigation of why may start now{why}",
    "small": " — its models said the history is too small to learn from",
    "goal": " (now {now}; at {goal})",
    "notice": ("“{name}”: P34 found nothing worth trading on the first menu again. No more features are added by "
               "themselves — the first menu is fitted again once its history has grown by a tenth, on {until} at the "
               "latest. Collection keeps running."),
    "notice_plain": ("“{name}”: P34 selected nothing on the first menu. It is assembled and fitted again in {h} h — "
                     "no features are added meanwhile."),
    "again": ("P34 answered the retried first menu with nothing again — it waits once more (no new notification)"),
    "event": "P34 selected nothing — no feature pass: {why}",
    "idle": ("P34 selected nothing — no robot is started: the business is {status}; its first menu is assembled "
             "again when it goes on"),
    "open": "P34 selected nothing — the investigation of why is still open: the first menu waits for it",
    "grown": "the history grew by a tenth since the first menu's last fit ({now}) — the first menu is assembled again",
    "grown_split": "then: {then}; now: {now}",
    "grown_sent": "{then} sent then, {now} sent now — every menu on both sides, as one of the counts is not split "
                  "into settled and unsettled menus{apart}",
    "grown_sent_then": ("; of those sent then, by the app's count of each menu's latest T, {parts} were in unsettled "
                        "menus"),
    "grown_sent_now": ("; of those sent now, by the app's count of each menu's latest T, {parts} are in unsettled "
                       "menus{until}"),
    "grown_sent_until": "{until}",
    "next": "once the history has grown by a tenth",
    "short": ("P34 found nothing worth trading on the first menu. It finished its analysis of {n} first-menu fit{s} in "
              "a row and selected nothing{small}, and {inv}. Its menus with an outcome span {span}, less than one "
              "horizon ({horizon}): P34's deeper models check each test block only against outcomes settled before "
              "the block's first menu, so they need outcomes over more than one horizon — a history grown by a tenth "
              "does not have them{older}. The first menu is assembled and fitted again once its outcomes span a "
              "horizon — on {until} at the latest."),
    "notice_short": ("“{name}”: P34 found nothing worth trading on the first menu again. Its menus with an outcome "
                     "span {span}, less than one horizon ({horizon}), and P34's deeper models need more than one — it "
                     "is fitted again once they do, on {until} at the latest. Collection keeps running."),
    "short_why": ("the first menu waits until its outcomes span a horizon (now {span}; the horizon is {horizon}), "
                  "until {until} at the latest"),
    "short_retry": "the latest — sooner once its outcomes span a horizon",
    "next_short": "once its outcomes span a horizon",
    "spanned": "the first menu's outcomes now span {span}, one horizon ({horizon}) — the first menu is assembled again",
    "older": "; {n} older menus have none",
    "older_open": "; the “Collect older evidence” robot is at work on the {n} older menus without one",
    "older_ran": ("; {n} older menus still have none after the “Collect older evidence” robot asked the sources for "
                  "their earliest data ({date})"),
    "older_report": ("; {n} older menus still have none — the “Collect older evidence” robot's labels report says why: "
                     "“{reason}”"),
    "older_sources": ("; {n} older menus have none — the investigation's robot asked each source of the outcome "
                      "evidence for its earliest data ({date})"),
    "backfill_extra": ("P34 finished its analysis of the first menu and selected nothing: {refused}. The history's "
                       "oldest menus are past the horizon without an outcome and no wait gives them one, so the app "
                       "started this run instead of waiting for the history to grow. When you are done the first menu "
                       "is fitted again."),
    "backfill_event": ("P34 selected nothing — its models refused the history as too small, and {n} menus past the "
                       "horizon have no outcome (no wait gives them one): the “Collect older evidence” robot asks the "
                       "business's own sources for their earliest data instead of waiting for the history to grow"),
    "backfill_notice": ("“{name}”: P34 found nothing worth trading on the first menu — its models said the history is "
                        "too small to learn from, and {n} of its {total} menus are past the horizon without an "
                        "outcome, which no wait gives them. The robot asks the business's own sources for their "
                        "earliest data and rebuilds the outcomes (“Collect older evidence”); then the first menu is "
                        "fitted again."),
}
BACKFILL_GAP = "backfill_gap"
REPORT_REASON_MAX = 200


def fit_selectivity(b: dict, now: float | None = None) -> float:
    """The Risk tab's active value, including its explicit default."""
    from . import risk
    return risk.active_confidence(b, now)["cc"]


def fit_selectivity_of(b: dict, now: float | None = None) -> dict | None:
    """A member or Risk decision for the journal and outstanding-fit check."""
    from . import risk
    active = risk.active_confidence(b, now)
    if active["source"] == "default":
        return None
    return {k: active[k] for k in ("cc", "source", "at", "until")}


def features_extra(f: dict | None = None) -> str:
    small = p34.history_too_small(f) if f else ""
    return HISTORY_EXTRA.format(words=small) if small else FEATURES_EXTRA


def features_task(b: dict, f: dict | None = None) -> str:
    from . import p34_columns
    extra = features_extra(f)
    return p34_columns.with_report(b, extra) if extra == FEATURES_EXTRA else extra


HISTORY_SPLIT_WORDS = {
    "settled": "settled ",
    "apart": " (+{parts} in unsettled menus, {until}not counted; the app's count, by each menu's latest T)",
    "apart_inline": " — +{parts} in unsettled menus by the app's count of each menu's latest T, {until}not counted",
    "apart_until": "{until}, ",
    "apart_menus": "{n:,} menu{s}",
    "apart_labeled": "{n:,} deal{s} with an outcome",
}


def _history_until(b: dict) -> str:
    try:
        from . import p34_context
        row = db.q1("SELECT measured FROM data_status WHERE business_id=?", (b["id"],)) or {}
        m = db.jload(row.get("measured"), {}) or {}
        w = m.get("window") or {}
        win = p34.window_of(b)
        d = (w.get("history") if win and p34_context._setting(w.get("spec")) == p34_context._setting(win) else None) \
            or m.get("history") or {}
        if not p34._left_out(d, "menus", m):
            return ""
        return p34._left_until(d, m)
    except Exception:
        return ""


def _history_words(h: dict | None, settled: bool | None = None, until: str = "", inline: bool = False) -> str:
    h = h if isinstance(h, dict) else {}
    split = ("menus_unsettled" in h or "labeled_unsettled" in h) if settled is None else bool(settled)
    word = HISTORY_SPLIT_WORDS["settled"] if split else ""
    parts = []
    if h.get("menus") is not None:
        parts.append(f"{int(h['menus']):,} {word}menu{'' if int(h['menus']) == 1 else 's'}")
    if h.get("labeled") is not None:
        parts.append(f"{int(h['labeled']):,} deal{'' if int(h['labeled']) == 1 else 's'} with an outcome")
    out = " and ".join(parts)
    late = []
    for key, fmt in (("menus_unsettled", "apart_menus"), ("labeled_unsettled", "apart_labeled")):
        try:
            n = int(h.get(key) or 0)
        except (TypeError, ValueError):
            n = 0
        if n:
            late.append(HISTORY_SPLIT_WORDS[fmt].format(n=n, s="" if n == 1 else "s"))
    if out and late:
        from . import unsettled
        when = HISTORY_SPLIT_WORDS["apart_until"].format(
            until=unsettled.out_until(until, h.get("menus_unsettled")).lstrip(", ").strip())
        out += HISTORY_SPLIT_WORDS["apart_inline" if inline else "apart"].format(
            parts=" and ".join(late), until=when if until else "")
    return out


def _growth_wait(b: dict) -> dict | None:
    """The business's wait for its history to grow (meta.first_menu_wait: {base, until, at, fit, n}) while it is the wait it is in (status waiting_data, meta.waiting_reason FIRST_MENU_WAIT) — else None."""
    meta = b.get("meta") if isinstance(b.get("meta"), dict) else {}
    w = meta.get("first_menu_wait")
    if b.get("status") != "waiting_data" or meta.get("waiting_reason") != FIRST_MENU_WAIT or not isinstance(w, dict):
        return None
    return w


def _refused_for_history(f: dict | None) -> str:
    if not f:
        return ""
    try:
        from . import fit_evidence
        small = p34.history_too_small(f)
        if small:
            return small
        t = fit_evidence.thin(f)
        return fit_evidence.thin_words(t) if t else ""
    except Exception:
        return ""


def backfill_fp(gap: dict) -> str:
    edge = gap.get("edge")
    return f"edge:{edge}" if edge not in (None, "") else f"menus:{int(gap.get('menus') or 0)}"


def note_backfill(b: dict, gap: dict | None, run_id: str | None, *, by: str, fit: str | None = None) -> None:
    if not gap:
        return
    try:
        db.merge_meta(b["id"], **{BACKFILL_GAP: {"fp": backfill_fp(gap), "menus": int(gap.get("menus") or 0),
                                                 "edge": gap.get("edge"), "at": time.time(), "run": run_id or None,
                                                 "by": by, "fit": fit}})
    except Exception as e:
        events.emit("error", f"recording the coverage gap the older evidence is collected for failed: "
                             f"{type(e).__name__}: {e}", business_id=b.get("id"))


def _backfill_open(bid: str) -> dict | None:
    from . import investigation
    title = investigation.BACKFILL_WORDS["title"]
    return next((r for r in active_runs(bid, ("main", "subtask")) if str(r.get("title") or "").startswith(title)),
                None)


def _backfill_shown(b: dict, n: str = "") -> str:
    from . import investigation
    bid = b["id"]
    try:
        r = db.q1("SELECT CASE WHEN json_valid(lr.doc) THEN json_extract(lr.doc, '$.unlabeled.reason') END reason "
                  "FROM label_reports lr JOIN runs r ON r.id = lr.run_id WHERE lr.business_id=? AND r.title LIKE ? "
                  "ORDER BY lr.id DESC LIMIT 1", (bid, investigation.BACKFILL_WORDS["title"] + "%"))
        reason = " ".join(str((r or {}).get("reason") or "").split())
        if reason:
            if len(reason) > REPORT_REASON_MAX:
                reason = reason[:REPORT_REASON_MAX - 1].rstrip() + "…"
            return FIRST_MENU_WORDS["older_report"].format(n=n, reason=reason)
        inv = investigation.latest(bid)
        rep = (inv or {}).get("report")
        if isinstance(rep, dict) and rep.get("direction") != "backfill" \
                and investigation._sources_ok(rep.get("sources_checked")):
            at = float(inv.get("updated_at") or inv["created_at"])
            return FIRST_MENU_WORDS["older_sources"].format(n=n, date=time.strftime("%Y-%m-%d", time.gmtime(at)))
    except Exception as e:
        events.emit("error", f"reading whether the sources have older evidence failed: {type(e).__name__}: {e}",
                    business_id=bid)
    return ""


def _older_words(b: dict, gap: dict | None) -> str:
    if not gap:
        return ""
    n = f"{int(gap.get('menus') or 0):,}"
    if _backfill_open(b["id"]):
        return FIRST_MENU_WORDS["older_open"].format(n=n)
    shown = _backfill_shown(b, n)
    if shown:
        return shown
    last = (b.get("meta") or {}).get(BACKFILL_GAP)
    if isinstance(last, dict) and last.get("fp") == backfill_fp(gap):
        return FIRST_MENU_WORDS["older_ran"].format(
            n=n, date=time.strftime("%Y-%m-%d", time.gmtime(float(last.get("at") or 0))))
    return FIRST_MENU_WORDS["older"].format(n=n)


def first_menu_backfill(b: dict, f: dict | None) -> bool:
    from . import fit_evidence, investigation
    bid = b["id"]
    try:
        refused = _refused_for_history(f)
        if not refused:
            return False
        gap = fit_evidence.coverage_gap(b)
        if not gap:
            return False
        last = (b.get("meta") or {}).get(BACKFILL_GAP)
        if isinstance(last, dict) and last.get("fp") == backfill_fp(gap):
            return False
        if _backfill_open(bid) or _backfill_shown(b):
            return False
        extra = (FIRST_MENU_WORDS["backfill_extra"].format(refused=refused) + "\n"
                 + investigation.BACKFILL_WORDS["steer"].format(gap=fit_evidence.gap_words(gap)))
        rid, created = _queue_main(db.business(bid) or b, prompts.action_prompt("backfill_evidence", None, extra),
                                   title=investigation.BACKFILL_WORDS["title"])
        if rid and not created:
            return False
        db.merge_meta(bid, first_menu_wait=None)
        note_backfill(b, gap, rid, by="app", fit=(f or {}).get("id"))
        n_gap = f"{int(gap['menus']):,}"
        events.emit("supervisor", FIRST_MENU_WORDS["backfill_event"].format(n=n_gap), business_id=bid)
        db.notify(bid, "info", FIRST_MENU_WORDS["backfill_notice"].format(
            name=b["name"], n=n_gap, total=f"{int(gap.get('history_menus') or 0):,}"))
        return True
    except Exception as e:
        events.emit("error", f"starting the “Collect older evidence” robot for the first menu failed: "
                             f"{type(e).__name__}: {e}", business_id=bid)
        return False


def _waiting_for_review(b: dict) -> bool:
    meta = b.get("meta") or {}
    return (meta.get("waiting_reason") == FIRST_MENU_WAIT and
            meta.get("waiting_retry_how") == FIRST_MENU_REVIEW_HOW)


def _missed_first_investigation(b: dict) -> dict | None:
    """At an old wait's normal retry, recover only an admission refused at this hand-off."""
    from . import investigation, labels
    meta = b["meta"]
    if (not _waiting_for_review(b) or meta.get("first_menu_review") or b["stage"] != "assemble"
            or meta.get("first_menu_empty") != FIRST_MENU_EMPTY_INVESTIGATE):
        return None
    held = labels.held_review(b) or {}
    since = meta.get("waiting_since")
    if (not since or not held.get("limit") or not (held.get("keep") or {}).get("refused")
            or abs((held.get("tried_at") or 0) - since) > 60 or investigation.label_review(b["id"])):
        return None
    f = latest_fit(b["id"])
    if (f and f["status"] == "done" and f["submitted_at"] <= since and p34.ended_by(f) == "complete"
            and not p34.selection(f)["n_selected"] and not p34.declined(f, 0)):
        return f
    return None


def _review_words(review: dict | None) -> str:
    return FIRST_MENU_WORDS["review"].format(
        state="queued" if review and review["status"] == "queued" else "under way",
        hours=FIRST_MENU_REVIEW_MAX_S // 3600)


def _review_still_pending(b: dict, now: float) -> bool:
    """Check the same eligible review at the deadline."""
    if not _waiting_for_review(b):
        return False
    from . import investigation, p34_context
    meta = b["meta"]
    until = float(meta.get("waiting_since") or 0) + FIRST_MENU_REVIEW_MAX_S
    if now >= until:
        return False
    wait = meta.get("first_menu_review") or {}
    review = investigation.label_review(b["id"])
    if not review or (wait.get("run") and wait["run"] != review["id"]):
        return False
    if wait.get("base") and p34_context.grew(b, wait["base"]):
        return False
    if not wait:
        wait = {"run": review["id"], "base": p34_context.history_now(b)}
    with db._write_lock:
        cur = db.business(b["id"])
        if not cur or cur["status"] != "waiting_data" or not _waiting_for_review(cur) or (
                cur["meta"].get("waiting_since") != meta.get("waiting_since")):
            return True
        db.merge_meta(b["id"], first_menu_review=wait, waiting_retry_due=min(until, now + FIRST_MENU_GROWTH_CHECK_S))
        set_status(b["id"], "waiting_data", _review_words(review))
    return True


def first_menu_waits(b: dict, f: dict, *, n: int, verdict: bool, reviewing: bool = False,
                     declined: dict | None = None) -> None:
    bid = b["id"]
    try:
        from . import fit_evidence, investigation, p34_context
        cur = db.business(bid) or b
        inv = investigation.open_one(bid)
        if inv and inv.get("first_menu"):
            events.emit("supervisor", FIRST_MENU_WORDS["open"], business_id=bid)
            return
        if cur["status"] != "running":
            events.emit("supervisor", FIRST_MENU_WORDS["idle"].format(status=cur["status"]), business_id=bid)
            return
        now = time.time()
        why_not = None if (reviewing or not verdict) else investigation.not_due(cur, now)
        review = investigation.label_review(bid) if reviewing or why_not == investigation.REVIEW_FIRST else None
        if not declined and (not verdict or review):
            wait_s = FIRST_MENU_REVIEW_RETRY_S if verdict else RETRY_EVERY_S
            h = max(1, round(wait_s / 3600))
            wait = {"run": review["id"], "base": p34_context.history_now(cur)} if review else None
            db.merge_meta(bid, first_menu_wait=None, first_menu_review=wait)
            words = _review_words(review) if verdict else FIRST_MENU_WORDS["cut"].format(h=h)
            why = f"check the senior review in {h} h" if verdict else f"it is assembled and fitted again in {h} h"
            events.emit("supervisor", FIRST_MENU_WORDS["event"].format(why=why), business_id=bid)
            enter_waiting_data(cur, words, reason=FIRST_MENU_WAIT,
                               retry=(now + wait_s, FIRST_MENU_REVIEW_HOW if verdict else "P34 cut its analysis short"),
                               notice=(f"“{cur['name']}” — {words}" if verdict else
                                       FIRST_MENU_WORDS["notice_plain"].format(name=cur["name"], h=h)),
                               again=FIRST_MENU_WORDS["again"])
            return
        if first_menu_backfill(cur, f):
            return
        base = p34_context.history_now(cur)
        measured = any(v is not None for v in base.values())
        until = now + (FIRST_MENU_WAIT_MAX_S if measured else FIRST_MENU_UNMEASURED_S)
        until_words = time.strftime("%a %d %b %H:%M UTC", time.gmtime(until))
        split = "menus_unsettled" in base or "labeled_unsettled" in base
        goal = _history_words(p34_context.growth_goal(base), settled=split)
        now_words = _history_words(base, until=_history_until(cur) if split else "", inline=True)
        goal_words = (FIRST_MENU_WORDS["goal"].format(now=now_words, goal=goal.replace(" and ", " or "))
                      if goal else "")
        if declined:
            said = p34.declined_words(declined, again=False)
            when = FIRST_MENU_WORDS["declined_when" if measured else "declined_unmeasured"].format(
                goal=goal_words, until=until_words)
            db.merge_meta(bid, first_menu_wait={"base": base, "until": until, "at": now, "fit": f.get("id"), "n": n})
            _last.pop(f"grow:{bid}", None)
            events.emit("supervisor", FIRST_MENU_WORDS["event"].format(
                why=f"P34's model declined to trade ({said}); the first menu is fitted again {when}"), business_id=bid)
            enter_waiting_data(cur, FIRST_MENU_WORDS["declined"].format(words=said, when=when),
                               reason=FIRST_MENU_WAIT,
                               retry=(until, "the latest — sooner once the history has grown by a tenth"),
                               notice=FIRST_MENU_WORDS["notice_declined"].format(name=cur["name"], words=said,
                                                                                 when=when),
                               again=FIRST_MENU_WORDS["again"])
            return
        last = investigation.latest(bid)
        if last:
            date = time.strftime("%Y-%m-%d", time.gmtime(float(last["created_at"])))
            answer = " ".join(str(last.get("answer") or "").split())[:80]
            inv_words = (FIRST_MENU_WORDS["inv_chose"].format(date=date, answer=answer) if answer
                         else FIRST_MENU_WORDS["inv"].format(date=date))
        else:
            inv_words = FIRST_MENU_WORDS["no_inv"].format(why=f" ({why_not})" if why_not else "")
        small = FIRST_MENU_WORDS["small"] if p34.history_too_small(f) else ""
        mat = fit_evidence.maturity(cur) if _refused_for_history(f) else None
        span = fit_evidence.outcome_span(cur, mat) if mat else None
        short = bool(span and span["short"])
        if short:
            sw = {"span": fit_evidence.span_words(span["span"], span["t_hours"]),
                  "horizon": fit_evidence.span_words(span["horizon"], span["t_hours"])}
            words = FIRST_MENU_WORDS["short"].format(n=n, s="" if n == 1 else "s", small=small, inv=inv_words,
                                                     until=until_words,
                                                     older=_older_words(cur, fit_evidence.coverage_gap(cur, mat)),
                                                     **sw)
            why = FIRST_MENU_WORDS["short_why"].format(until=until_words, **sw)
            how = FIRST_MENU_WORDS["short_retry"]
            notice = FIRST_MENU_WORDS["notice_short"].format(name=cur["name"], until=until_words, **sw)
        else:
            words = FIRST_MENU_WORDS["growth" if measured else "unmeasured"].format(
                n=n, s="" if n == 1 else "s", small=small, inv=inv_words, until=until_words, goal=goal_words)
            why = ("the first menu waits for its history to grow by a tenth"
                   + (f" (now {now_words})" if measured else "") + f", until {until_words} at the latest")
            how = "the latest — sooner once the history has grown by a tenth"
            notice = FIRST_MENU_WORDS["notice"].format(name=cur["name"], until=until_words)
        db.merge_meta(bid, first_menu_wait={"base": base, "until": until, "at": now, "fit": f.get("id"), "n": n,
                                            **({"short": True} if short else {})})
        _last.pop(f"grow:{bid}", None)
        events.emit("supervisor", FIRST_MENU_WORDS["event"].format(why=why), business_id=bid)
        enter_waiting_data(cur, words, reason=FIRST_MENU_WAIT, retry=(until, how), notice=notice,
                           again=FIRST_MENU_WORDS["again"])
    except Exception as e:
        events.emit("error", f"the first menu's wait after P34's empty answer could not be set up: "
                             f"{type(e).__name__}: {e}", business_id=bid)
        try:
            if (db.business(bid) or b)["status"] == "running":
                enter_waiting_data(db.business(bid) or b, FIRST_MENU_WORDS["plain"].format(h=RETRY_EVERY_S // 3600),
                                   reason=FIRST_MENU_WAIT)
        except Exception:
            pass


def _grown_words(b: dict, base: Any, now_v: dict) -> str:
    from . import p34_context
    split_then, split_now = p34_context._split_count(base), p34_context._split_count(now_v)
    if not split_then and not split_now:
        return f"{_history_words(base)} then, {_history_words(now_v)} now"
    if split_then and split_now:
        return FIRST_MENU_WORDS["grown_split"].format(
            then=_history_words(base, inline=True), now=_history_words(now_v, until=_history_until(b), inline=True))
    parts = _unsettled_parts(base if split_then else now_v)
    if not parts:
        apart = ""
    elif split_then:
        apart = FIRST_MENU_WORDS["grown_sent_then"].format(parts=parts)
    else:
        from . import unsettled
        until = _history_until(b)
        when = FIRST_MENU_WORDS["grown_sent_until"].format(
            until=unsettled.out_until(until, now_v.get("menus_unsettled")))
        apart = FIRST_MENU_WORDS["grown_sent_now"].format(parts=parts, until=when if until else "")
    return FIRST_MENU_WORDS["grown_sent"].format(then=_history_words(p34_context._sent_counts(base), settled=False),
                                                 now=_history_words(p34_context._sent_counts(now_v), settled=False),
                                                 apart=apart)


def _unsettled_parts(h: Any) -> str:
    h = h if isinstance(h, dict) else {}
    part = {}
    for key, out in (("menus_unsettled", "menus"), ("labeled_unsettled", "labeled")):
        try:
            n = int(h.get(key) or 0)
        except (TypeError, ValueError):
            n = 0
        if n > 0:
            part[out] = n
    return _history_words(part, settled=False) if part else ""


def first_menu_grew(b: dict, now: float | None = None) -> bool:
    try:
        w = _growth_wait(b)
        if not w:
            return False
        now = now or time.time()
        key = f"grow:{b['id']}"
        if now - _last.get(key, 0.0) < FIRST_MENU_GROWTH_CHECK_S:
            return False
        _last[key] = now
        from . import fit_evidence, p34_context
        span = fit_evidence.outcome_span(b) if w.get("short") else None
        if span is not None:
            if span["short"]:
                return False
            events.emit("supervisor", FIRST_MENU_WORDS["spanned"].format(
                span=fit_evidence.span_words(span["span"], span["t_hours"]),
                horizon=fit_evidence.span_words(span["horizon"], span["t_hours"])), business_id=b["id"])
            return True
        if not p34_context.grew(b, w.get("base")):
            return False
        events.emit("supervisor", FIRST_MENU_WORDS["grown"].format(
            now=_grown_words(b, w.get("base"), p34_context.history_now(b))), business_id=b["id"])
        return True
    except Exception as e:
        events.emit("error", f"reading the first menu's growth failed: {type(e).__name__}: {e}",
                    business_id=b.get("id"))
        return False


def _nothing_selected(b: dict, m: dict, f: dict | None = None) -> None:
    from . import deep_step, fit_evidence
    bid = b["id"]
    verdict = f is None or p34.ended_by(f) == "complete"
    declined = p34.declined(f, 0) if f else None
    thin = fit_evidence.thin(f) if f and verdict and not declined else None
    why = (f"P34 selected nothing on menu #{m['seq']}" if verdict else
           f"P34 stopped before finishing and selected nothing on menu #{m['seq']}")
    if declined:
        why += f" — {p34.declined_words(declined, again=False)}"
    elif thin:
        why += f" — {fit_evidence.thin_words(thin)}"
    elif f and (said := p34.verdict_words(f)):
        why += f" — {said}"
    if f and (swept := fit_evidence.sweep_words(f)) and fit_evidence.sweep_lower(fit_evidence.sweep(f)):
        why += f". {swept} — review the confidence setting on the Risk tab"
    if b["stage"] != "monitor":
        set_stage(bid, "monitor", why)
    idle(db.business(bid) or b, why)
    db.notify(bid, "info", f"“{b['name']}”: {why} — no trade this time; the next scheduled menu tries again.")
    if verdict and not deep_step.capped_too_slow(f) and not declined:
        _no_selection_streak(b, why, m["id"], thin=thin)


def _hold_on_data(b: dict, m: dict | None, dec: dict) -> None:
    from . import p34_context
    bid = b["id"]
    why = dec.get("why") or p34_context.reason_words("data_refused")
    if b.get("status") == "escalated":
        release_escalation(b, "P34's models refused this business's history itself — no P34 failure")
        b = db.business(bid) or b
    if not m:
        return None
    from . import menus
    if not menus.refused_by_data(b, m, why, dec.get("context_id")):
        return None
    again = ("" if dec.get("code") in p34_context.NO_GROWTH_HOLDS else " The first menu after that tries again;"
             if dec.get("code") == "data_settling" else " The next menu tries again;")
    db.notify(bid, "info", f"“{b['name']}”: no P34 fit for menu #{m['seq']} — {why}.{again} “Fit now” builds one "
                           "anyway.")
    if b["stage"] != "monitor":
        set_stage(bid, "monitor", f"menu #{m['seq']}: {why[:200]}")
    idle(db.business(bid) or b, f"no P34 fit for menu #{m['seq']}: P34's models refused this history")
    if dec.get("code") != "data_settling":
        from . import fit_evidence
        thin = fit_evidence.thin_hold(dec)
        if business_repair.enabled():
            business_repair.unsent(bid, m["id"], "thin" if thin else "refused", why, context=dec.get("context_id"))
            if not thin:
                return None
        _no_selection_streak(db.business(bid) or b, f"P34's models refused the history of menu #{m['seq']}", m["id"],
                             thin=thin)
    return None


THIN_WORDS = {
    "operating": ("P34's deeper analysis could not run on {n} menus in a row — the history is too small for it "
                  "({model})"),
    "first": ("P34's deeper analysis could not run on {n} first-menu fits in a row — the history is too small for "
              "it ({model})"),
}


def _thin_streak(b: dict, why: str, menu_id: str | None, thin: dict) -> None:
    from . import investigation
    bid = b["id"]
    with db._write_lock:
        meta = (db.business(bid) or b)["meta"]
        if menu_id and meta.get("thin_menu") == menu_id:
            return
        streak = int(meta.get("thin_streak") or 0) + 1
        db.merge_meta(bid, thin_streak=streak, **({"thin_menu": menu_id} if menu_id else {}))
    investigation.on_history(b, answered=False)
    _risk_on_menu(db.business(bid) or b, False, None, menu_id)
    if streak >= THIN_STREAK:
        _investigate(db.business(bid) or b, THIN_WORDS["operating"].format(
            n=streak, model=thin.get("model") or "its last step"), kind=investigation.HISTORY, thin=thin)


def _no_selection_streak(b: dict, why: str, menu_id: str | None = None, thin: dict | None = None) -> None:
    from . import investigation, labels
    bid = b["id"]
    if not thin and business_repair.enabled() and menu_id and business_repair.full_answer(bid, menu_id) is False:
        count = business_repair.refusal_menus(bid)
        if REFUSED_REVIEW_STREAK <= count <= NO_SELECTION_STREAK:
            labels.review_refused(b, f"P34 reported a data refusal on {count} menus. "
                                     "Check the affected models and the history. These fits were incomplete.")
        return
    if thin:
        _thin_streak(b, why, menu_id, thin)
        return
    with db._write_lock:
        meta = (db.business(bid) or b)["meta"]
        if menu_id and meta.get("no_selection_menu") == menu_id:
            return
        streak = int(meta.get("no_selection_streak") or 0) + 1
        db.merge_meta(bid, no_selection_streak=streak, **({"no_selection_menu": menu_id} if menu_id else {}),
                      **({"thin_streak": 0, "thin_menu": None} if meta.get("thin_streak") else {}))
    investigation.on_empty(b)
    _risk_on_menu(db.business(bid) or b, False, None, menu_id)
    reviewing = False
    if REFUSED_REVIEW_STREAK <= streak <= NO_SELECTION_STREAK:
        reviewing = labels.review_refused(db.business(bid) or b, f"P34 answered {streak} menus in a row and selected "
                                                                 f"nothing; the last: {why}")
    if streak >= NO_SELECTION_STREAK and not reviewing:
        _investigate(db.business(bid) or b, f"P34 answered {streak} menus in a row and selected nothing")


def _investigate(b: dict, why: str, *, kind: str = "", f: dict | None = None, thin: dict | None = None,
                 first: bool = False) -> bool:
    from . import investigation
    took = "none"
    try:
        from . import risk_ladder
        took = risk_ladder.step(b, why, kind=kind, f=f, thin=thin, first=first)
    except Exception as e:
        events.emit("error", f"the risk ladder failed: {type(e).__name__}: {e}"[:300], business_id=b.get("id"))
    if took == "none":
        if business_repair.enabled() and not first and not kind and b["meta"].get("no_selection_menu") and \
                business_repair.full_answer(b["id"], b["meta"]["no_selection_menu"]):
            business_repair.request(b["id"], business_repair.IMPROVE, "repeated_completed_empty")
            return True
        return investigation.start(db.business(b["id"]) or b, why, kind=kind)
    return took in ("stepped", "asked")


def _risk_on_menu(b: dict, selected: bool, f: dict | None = None, menu_id: str | None = None) -> None:
    try:
        if not (b or {}).get("risk_brief"):
            return
        from . import risk_ladder
        risk_ladder.on_menu(b, selected=selected, menu_id=menu_id or (f or {}).get("menu_id"), f=f)
    except Exception as e:
        events.emit("error", f"the risk ladder's menu count failed: {type(e).__name__}: {e}"[:300],
                    business_id=(b or {}).get("id"))


def _answered_nothing(b: dict, f: dict, m: dict | None) -> None:
    try:
        from . import menus
        end = p34._end(f)
        if not m or not menus.operating(b) or p34.answered(f) < 1 or not p34.has_verdict(end.get("models"),
                                                                                         end.get("steps")):
            return
        if p34.declined_steps(end.get("steps")):
            return
        from . import fit_evidence
        _no_selection_streak(b, f"P34 selected nothing on menu #{m['seq']} (a deeper step of its analysis could not "
                                "run)", m["id"], thin=fit_evidence.thin(f))
    except Exception as e:
        events.emit("error", f"counting fit {f.get('id')} in the no-selection streak failed: {type(e).__name__}: "
                             f"{e}", business_id=b.get("id"))


def _unfinished(b: dict, f: dict, m: dict | None) -> None:
    words = "; ".join(p34.why_lines(f, 4))
    db.notify(b["id"], "warn", f"“{b['name']}”: P34 could not finish its analysis of fit {f['id'][:8]}"
                               + (f" (menu #{m['seq']})" if m else "") + " and selected nothing — no verdict on the "
                               "menu; the robot is diagnosing.")
    events.emit("supervisor", f"P34 could not finish its analysis of fit {f['id']}" + (f" ({words[:400]})" if words
                                                                                        else "")
                + " — the robot diagnoses it", business_id=b["id"])
    queue_subtask(b, "diagnosis", f"Diagnose fit {f['id'][:8]}",
                  prompts.diagnosis_prompt(f, p34_side_count(b), diagnosis_case(b)))


WAITED_WORDS = {
    "waits": ("P34 answered menu #{seq}'s fit {fid} without the models it was still building — {words}: no failure "
              "and no verdict on the menu; it is fitted again once {models} {are} ready at P34 (until {until} at "
              "most)"),
    "no_time": ("P34 answered menu #{seq}'s fit {fid} without the models it was still building — {words}: no failure; "
                "too little time is left to fit the menu again before its expiry, so the next menu reuses them"),
    "ready": "{models} {are} ready at P34 — menu #{seq} is fitted again on P34's cache",
    "built": "P34 is no longer building {models} ({states}) — menu #{seq}'s fit goes again",
    "again": ("P34 answered menu #{seq}'s fit {fid} without a step again although it showed nothing still being built "
              "— {words}: no failure counted; the menu is not fitted again for it (its expiry, or the next menu, "
              "decides)"),
    "gone": "the wait for P34's models for menu #{seq} ended: {why}",
    "gone_menu": "the menu ended",
    "gone_fit": "another fit of the business was sent",
    "gone_time": "they were not ready while the menu could still be fitted again",
    "gone_context": "P34's context {cid} ended",
    "newer": "P34's context {old} ended and a newer one, {cid}, is ready — menu #{seq}'s fit goes again",
    "resume": "menu #{seq} waits for P34's models ({models}) — it is fitted again once they are ready, not now",
}


def _waited(b: dict, f: dict, m: dict | None) -> None:
    from . import menus
    bid = b["id"]
    words = p34.waited_words(f)
    names = p34.building_models(p34._end(f).get("models"))
    req = db.jload(f.get("request"), {}) if isinstance(f.get("request"), str) else (f.get("request") or {})
    ctx = req.get("context") if isinstance(req, dict) and isinstance(req.get("context"), dict) else {}
    cid = f.get("context_id") or ctx.get("id") or (db.q1(
        "SELECT CASE WHEN json_valid(result) THEN json_extract(result, '$.context.id') END cid FROM fits WHERE id=?",
        (f["id"],)) or {}).get("cid")
    cur = menus.current(bid)
    mm = menus.get(m["id"]) if m else None
    seq = (mm or m or {}).get("seq", "?")
    fit_again = bool(cid and mm and cur and cur["id"] == mm["id"] and menus._refittable(mm)
                     and not menus.expired_for_fit(mm) and not menus.too_late_to_send(b, mm, role="reuse"))
    W = WAITED_WORDS
    again = bool(fit_again and not names and db.q1("SELECT 1 FROM fits WHERE menu_id=? AND ended=? AND id!=? LIMIT 1",
                                                   (mm["id"], p34.WAITED, f["id"])))
    if again:
        text = W["again"].format(seq=seq, fid=f["id"][:8], words=words)
    elif fit_again:
        db.merge_meta(bid, p34_model_wait={"context_id": cid, "models": names, "menu_id": mm["id"], "seq": mm["seq"],
                                           "fit_id": f["id"], "at": time.time()})
        text = W["waits"].format(seq=seq, fid=f["id"][:8], words=words, models=", ".join(names) or "they",
                                 are="is" if len(names) == 1 else "are",
                                 until=time.strftime("%H:%M UTC", time.gmtime(float(mm["expires_at"])))
                                 if mm.get("expires_at") else "its expiry")
    else:
        text = W["no_time"].format(seq=seq, fid=f["id"][:8], words=words)
    events.emit("supervisor", text, business_id=bid)
    db.notify(bid, "info", f"“{b['name']}”: {text}.")
    events.state(bid, "fits")


def _end_model_wait(b: dict, why: str, *, quiet: bool = False) -> None:
    from . import p34_context
    w = p34_context.model_wait(b)
    if not w:
        return
    db.merge_meta(b["id"], p34_model_wait=None)
    if not quiet:
        events.emit("supervisor", WAITED_WORDS["gone"].format(seq=w.get("seq", "?"), why=why), business_id=b["id"])


def model_wait_holds(b: dict) -> bool:
    from . import menus, p34_context
    w = p34_context.model_wait(b)
    cur = menus.current(b["id"]) if w else None
    return bool(w and cur and cur["id"] == w.get("menu_id"))


def _model_wait_answered(bid: str, w: dict) -> bool:
    return bool(db.q1("SELECT 1 FROM fits WHERE business_id=? AND submitted_at>? LIMIT 1",
                      (bid, float(w.get("at") or 0))))


def model_wait_pending(b: dict) -> bool:
    """model_wait_holds, and no fit sent since the wait began (_model_wait_answered): its refit is still to go — model_wait_tick sends it."""
    from . import p34_context
    w = p34_context.model_wait(b)
    return bool(w) and model_wait_holds(b) and not _model_wait_answered(b["id"], w)


def model_wait_tick(b: dict) -> None:
    from . import flags, menus, p34_context
    w = p34_context.model_wait(b)
    if not w:
        return
    bid = b["id"]
    W = WAITED_WORDS
    if _model_wait_answered(bid, w):
        return _end_model_wait(b, W["gone_fit"], quiet=True)
    m = menus.current(bid)
    if b["stage"] != "fit" or not m or m["id"] != w.get("menu_id") or not menus._refittable(m):
        return _end_model_wait(b, W["gone_menu"])
    if menus.expired_for_fit(m) or menus.too_late_to_send(b, m, role="reuse"):
        return _end_model_wait(b, W["gone_time"])
    if not flags.run_on(b) or float(b["meta"].get("fit_retry_at") or 0) > time.time():
        return
    row = p34_context.get(w["context_id"])
    if not row or row.get("status") not in p34_context.LIVE:
        newer = p34_context.ready(bid)
        if not newer or newer["id"] == w["context_id"]:
            return _end_model_wait(b, W["gone_context"].format(cid=w["context_id"]))
        if not w.get("said"):
            db.merge_meta(bid, p34_model_wait={**w, "said": time.time()})
            events.emit("supervisor", W["newer"].format(old=w["context_id"], cid=newer["id"], seq=w.get("seq", "?")),
                        business_id=bid)
        return _model_wait_send(b)
    if p34_context.still_building(row, w.get("models") or None):
        return
    names = [str(x) for x in w.get("models") or []]
    if not w.get("said"):
        db.merge_meta(bid, p34_model_wait={**w, "said": time.time()})
        states = ((row.get("p34") or {}).get("states") or {}) if isinstance(row.get("p34"), dict) else {}
        other = {n: states.get(n) for n in names if states.get(n) and states.get(n) != "ready"}
        events.emit("supervisor", (W["built"].format(models=", ".join(names), seq=w.get("seq", "?"),
                                                     states=", ".join(f"{k} {v}" for k, v in other.items()))
                                   if other else
                                   W["ready"].format(models=", ".join(names) or "its models",
                                                     are="is" if len(names) == 1 else "are", seq=w.get("seq", "?"))),
                    business_id=bid)
    _model_wait_send(b)


MODEL_WAIT_SEND_EVERY_S = 60


def _model_wait_send(b: dict) -> None:
    """model_wait_tick's refit, at most once per MODEL_WAIT_SEND_EVERY_S: a send that did not go out without a retry time of its own (a hold, a cap) is tried again then, never at every tick."""
    if _every(f"model-wait:{b['id']}", MODEL_WAIT_SEND_EVERY_S):
        submit_fit_background(db.business(b["id"]) or b)


def claim_fit(fid: str, *, finished: bool = True) -> bool:
    """A fit's hand-off to the supervisor as an atomic claim — the poller, the state review, a restore and Resume may all see it finish: True for the one caller that takes it."""
    return codex_runner.claim("UPDATE fits SET handled_at=? WHERE id=? AND handled_at IS NULL"
                              + (" AND status IN ('done','failed')" if finished else ""), (time.time(), fid))


def instrument_stopped(b: dict) -> bool:
    try:
        if b.get("status") != "needs_user":
            return False
        from . import instrument
        return instrument._stop_brief(b)
    except Exception:
        return False


def hand_off_fit(b: dict, f: dict) -> bool:
    """on_fit_terminal for a finished fit, exactly once."""
    from . import flags
    cur = db.business(b["id"]) or b
    if cur["status"] != "archived" and not flags.run_on(cur):
        if cur["meta"].get("fit_deferred") != f["id"]:
            db.merge_meta(cur["id"], fit_deferred=f["id"], fit_deferred_at=time.time())
            events.emit("supervisor", f"P34 fit {f['id']} finished while RUN is off — its result waits until RUN is "
                                      "switched on", business_id=cur["id"])
            events.state(cur["id"], "fits")
        return False
    if instrument_stopped(cur):
        if cur["meta"].get("fit_deferred") != f["id"]:
            db.merge_meta(cur["id"], fit_deferred=f["id"], fit_deferred_at=time.time())
            events.emit("supervisor", f"P34 fit {f['id']} finished while the robot is stopped for the member's "
                                      "decision about the unsupported instrument — its result is handed on once they "
                                      "decide", business_id=cur["id"])
            events.state(cur["id"], "fits")
        return False
    if not claim_fit(f["id"]):
        return False
    if (db.business(b["id"]) or b)["meta"].get("fit_deferred") == f["id"]:
        db.merge_meta(b["id"], fit_deferred=None, fit_deferred_at=None)
    on_fit_terminal(b, db.q1("SELECT * FROM fits WHERE id=?", (f["id"],)) or f)
    return True


def _hand_off_when_free(b: dict, f: dict) -> bool:
    """A fit finished: hand it on — unless a robot run of the business is active, the supervisor is deciding on one, a pause holds it, or the unsupported instrument stopped the robot (instrument_stopped)."""
    bid = b["id"]
    if b["status"] in HELD or main_active(bid) or deciding(bid) or instrument_stopped(b):
        if (db.business(bid) or b)["meta"].get("fit_deferred") != f["id"]:
            db.merge_meta(bid, fit_deferred=f["id"], fit_deferred_at=time.time())
            events.emit("supervisor", f"P34 fit {f['id']} finished while the business is busy — its result is handed "
                                      "on when the robot's run ends", business_id=bid)
        return False
    return hand_off_fit(b, f)


def _deferred_fits() -> None:
    """The finished fits that waited for a busy business (_hand_off_when_free), handed on once it is free."""
    for r in db.q("SELECT id FROM businesses WHERE status!='archived' AND CASE WHEN json_valid(meta) THEN "
                  "json_extract(meta, '$.fit_deferred') END IS NOT NULL"):
        b = db.business(r["id"])
        fid = (b or {}).get("meta", {}).get("fit_deferred")
        if not b or not fid:
            continue
        f = db.q1("SELECT * FROM fits WHERE id=? AND business_id=?", (fid, b["id"]))
        if not f or f.get("handled_at") or f["status"] not in ("done", "failed"):
            db.merge_meta(b["id"], fit_deferred=None, fit_deferred_at=None)
            continue
        if b["status"] in HELD or main_active(b["id"]) or deciding(b["id"]) or instrument_stopped(b):
            continue
        hand_off_fit(b, f)


def unhandled_fit(b: dict, with_result: bool = True) -> dict | None:
    if b["stage"] != "fit":
        return None
    f = stage_fit(b, with_result) or _pending_fit(b, with_result)
    if not f or f["status"] not in ("done", "failed") or f.get("handled_at") or f.get("error_code") == "fit_canceled":
        return None
    if b["meta"].get("reconcile_fit_handled") == f["id"]:
        return None
    if f["status"] == "failed" and db.q1("SELECT id FROM runs WHERE business_id=? AND role='diagnosis' AND "
                                         "created_at>=?", (b["id"], f["submitted_at"])):
        return None
    return f


_HELD_WORDS = {"paused": "paused", "archived": "archived", "budget": "out of budget",
               "resources": "stopped for machine resources"}


def fit_handling(b: dict, f: dict | None = None) -> dict | None:
    f = f or latest_fit(b["id"])
    if not f or not (f["status"] == "failed" or unfinished_empty(f)):
        return None
    diag = db.q("SELECT id, status, error, created_at, ended_at FROM runs WHERE business_id=? AND role='diagnosis' "
                "AND created_at>=? ORDER BY created_at DESC", (b["id"], float(f["submitted_at"] or 0)))
    live = [r for r in diag if r["status"] in ("queued", "running")]
    retry = next((e for k, e in (b["meta"].get(UPSTREAM_SIDE) or {}).items()
                  if isinstance(e, dict) and (e.get("role") or k) == "diagnosis" and e.get("at")
                  and any(r["id"] == e.get("run") for r in diag)), None)
    main = main_active(b["id"])
    side = f.get("diagnosis_side")
    said = {"p34": "diagnosed as a P34-side problem", "self": "diagnosed as a problem in the business's own data"}.get(
        side, "diagnosed")
    if b["status"] in _HELD_WORDS:
        state, text = "held", f"waits — the business is {_HELD_WORDS[b['status']]}"
    elif b["status"] == "escalated":
        state, text = "escalated", "sent to the HyperC team"
    elif not f.get("handled_at") and (unhandled_fit(b, with_result=False) or {}).get("id") == f["id"]:
        state, text = "waiting", "not handed to the robot yet"
    elif live:
        state = "diagnosing"
        text = "the robot is diagnosing it" if live[0]["status"] == "running" else "a diagnosis robot is queued"
    elif retry:
        state = "diagnosing"
        text = (f"the model provider is unavailable — the diagnosis robot retries at "
                f"{time.strftime('%H:%M UTC', time.gmtime(float(retry['at'])))}")
    elif main:
        state, text = "robot", (f"{said} — " if side else "") + "the robot is working on it"
    elif f.get("error_code") == "fit_canceled":
        from . import attempts
        state, text = "canceled", attempts.cancel_words(f)
    elif side or any(r["status"] == "done" for r in diag):
        state, text = "diagnosed", said
        dw = diagnosis_wait(b)
        if dw and dw.get("fit") == f["id"] and b["status"] == "needs_user":
            text += f" — its diagnosis waits for your answer to question #{dw['question']}"
    elif diag:
        state, text = "lost", "its diagnosis stopped before a result — no robot is working on it"
    else:
        state, text = "idle", "no robot is working on it"
    return {"fit_id": f["id"], "state": state, "text": text, "side": side,
            "robot": main["title"] if main else None,
            "diagnosis_runs": [{"id": r["id"], "status": r["status"], "error": (r["error"] or "")[:200],
                                "ended_at": r["ended_at"]} for r in diag[:3]]}


def diagnosis_due(b: dict) -> dict | None:
    if b["stage"] != "fit":
        return None
    f = stage_fit(b)
    if not f or not (f["status"] == "failed" or unfinished_empty(f)) or f.get("error_code") == "fit_canceled":
        return None
    h = fit_handling(b, f)
    return f if h and h["state"] in ("lost", "idle") else None


def rediagnose(b: dict, f: dict, who: str) -> str | None:
    from . import flags
    if not flags.run_on(db.business(b["id"]) or b):
        return None
    rid = queue_subtask(b, "diagnosis", f"Diagnose fit {f['id'][:8]} · again",
                        prompts.diagnosis_prompt(f, p34_side_count(b), diagnosis_case(b)))
    if rid:
        done = dict(db.business(b["id"])["meta"].get("rediagnosed") or {})
        done[f["id"]] = time.time()
        db.merge_meta(b["id"], rediagnosed=done)
        events.emit("supervisor", f"{who}: the diagnosis of fit {f['id'][:8]} was lost — a diagnosis robot is "
                                  "queued again", business_id=b["id"], run_id=rid)
        events.state(b["id"], "fits")
    return rid


def poll_fits() -> None:
    for f in db.q("SELECT * FROM fits WHERE status IN ('grounding','queued','processing') AND engine!='local'"):
        try:
            nf = p34.poll(f["id"])
        except p34.P34Error as e:
            from . import fit_burst
            if e.status == 429 and not fit_burst.is_refusal(e):
                enter_budget_pause(f"P34: {e.detail}")
            continue
        except Exception as e:
            events.emit("error", f"poll {f['id']}: {e}", business_id=f["business_id"])
            continue
        if nf and nf["status"] in p34.LIVE:
            try:
                nf = _budget_pass(nf) or nf
            except Exception:
                events.emit("error", f"the calculation budget of fit {f['id']} failed:\n"
                            + traceback.format_exc()[-1500:], business_id=f["business_id"])
        if nf and nf["status"] in ("done", "failed") and not nf.get("observing") and \
                (db.jload(nf.get("budget"), {}) or {}).get("observe"):
            try:
                from . import calc_budget
                calc_budget.on_observed(db.business(f["business_id"]) or {"id": f["business_id"], "name": ""}, nf)
            except Exception as e:
                events.emit("error", f"counting the experiment fit {f['id']}: {e}", business_id=f["business_id"])
        if nf and nf["status"] in ("done", "failed") and not nf.get("handled_at"):
            b = db.business(f["business_id"])
            if b and b["status"] != "archived":
                _hand_off_when_free(b, nf)
    try:
        _observe_fits()
    except Exception:
        events.emit("error", "observing the experiment fits failed:\n" + traceback.format_exc()[-1500:])
    for f in db.q("SELECT * FROM fits WHERE engine='local' AND status IN ('done','failed') AND handled_at IS NULL "
                  "AND COALESCE(diagnosis, '')!='seen'"):
        b = db.business(f["business_id"])
        if b and b["status"] in PAUSES:
            continue
        if b and b["status"] != "archived" and b["stage"] == "fit":
            _hand_off_when_free(b, f)
        else:
            claim_fit(f["id"])
    try:
        _deferred_fits()
    except Exception:
        events.emit("error", "handing on the fits that waited failed:\n" + traceback.format_exc()[-1500:])


def _budget_pass(f: dict) -> dict | None:
    from . import calc_budget, menus
    b = db.business(f["business_id"])
    if not b or b["status"] == "archived":
        return None
    m = menus.get(f["menu_id"]) if f.get("menu_id") else None
    act = calc_budget.due(b, f, m)
    return end_calculation(b, f, m, act) if act else None


def end_calculation(b: dict, f: dict, m: dict | None, act: dict) -> dict | None:
    from . import calc_budget
    from . import menus
    fid, bid = f["id"], b["id"]
    if act["op"] in ("cancel_kept", "expire"):
        if m and not cancel_expired_fit(b, f, m, release=act["why"] if act["op"] == "cancel_kept" else None) \
                and act["op"] == "cancel_kept":
            fr = db.q1("SELECT * FROM fits WHERE id=?", (fid,)) or f
            if fr["status"] in p34.LIVE and not fr.get("released_at"):
                menus.release_kept(b, menus.get(m["id"]) or m, fr, act["why"])
        return db.q1("SELECT * FROM fits WHERE id=?", (fid,))
    if act["op"] == "take":
        nf = p34.take(fid, why=act["why"])
        if nf and nf["status"] == "done":
            n = p34.selection(nf)["n_selected"]
            events.emit("supervisor", f"P34 fit {fid}: {act['why']} — its portfolio ({n} trade{'s' if n != 1 else ''}) "
                                      "is taken and goes on; P34 calculates on to measure what each further update "
                                      "adds (the calculation budget experiment)", business_id=bid)
        return _handed(b, fid) if nf else None
    try:
        nf = p34.stop(fid, by=act["by"], why=act["why"])
    except (p34.P34Error, httpx.HTTPError) as e:
        if _every(f"stop-failed:{fid}", 600):
            events.emit("supervisor", f"stopping P34 fit {fid} ({act['why']}) failed: "
                                      f"{str(e)[:200] or type(e).__name__} — tried again at the next poll",
                        business_id=bid)
        return None
    if not nf:
        return None
    if nf["status"] == "done":
        n = p34.selection(nf)["n_selected"]
        events.emit("supervisor", f"P34 fit {fid}: {act['why']} — the calculation was stopped, and its portfolio ("
                                  f"{n} trade{'s' if n != 1 else ''}) "
                                  + ("is recorded, never traded" if f.get("released_at") else "goes on")
                    + (f" ({calc_budget.fit_words(nf)})" if calc_budget.fit_words(nf) else ""), business_id=bid)
        if act["by"] == "use_by" and m:
            menus.cut_short(b, m, f)
    elif nf["status"] == "failed" and act["by"] == "time":
        _budget_timeout(b, nf, m, act)
    return _handed(b, fid)


def _handed(b: dict, fid: str) -> dict | None:
    nf = db.q1("SELECT * FROM fits WHERE id=?", (fid,))
    cur = db.business(b["id"]) or b
    if nf and nf["status"] in ("done", "failed") and not nf.get("handled_at") and cur["status"] != "archived":
        _hand_off_when_free(cur, nf)
        nf = db.q1("SELECT * FROM fits WHERE id=?", (fid,)) or nf
    return nf


def _budget_timeout(b: dict, f: dict, m: dict | None, act: dict) -> None:
    """The calculation was stopped with no portfolio served (a time budget ran out): no portfolio will come."""
    from . import attempts, menus
    bid = b["id"]
    if not claim_fit(f["id"]):
        return
    for record in (attempts.on_fit_terminal, menus.on_fit_terminal):
        try:
            record(db.business(bid) or b, f)
        except Exception as e:
            events.emit("error", f"recording the stopped fit {f['id']}: {e}", business_id=bid)
    text = f"P34 fit {f['id']}: {act['why']} before P34 served a portfolio — the calculation was cancelled"
    cur = menus.get(m["id"]) if m else None
    if cur and cur["status"] in ("ready", "fitting"):
        menus.end_without_portfolio(cur, f, act["why"])
        text += f"; menu #{cur['seq']} ends without a trade"
    events.emit("supervisor", text, business_id=bid)
    db.notify(bid, "warn", f"“{b['name']}”: {text}. A longer time budget (or the third update) on the Menus tab lets "
                           "P34 serve one.")
    events.state(bid, "fits")
    events.state(bid, "menus")
    cur_b = db.business(bid) or b
    if cur_b["stage"] == "fit":
        _menu_gone_at_fit(cur_b)


def _observe_fits() -> None:
    from . import calc_budget
    for r in db.q("SELECT id, business_id FROM fits WHERE observing=1"):
        try:
            res = p34.observe(r["id"])
        except Exception as e:
            events.emit("error", f"observing fit {r['id']}: {e}", business_id=r["business_id"])
            continue
        if res and res.get("status") in ("final", "failed"):
            b, f = db.business(r["business_id"]), db.q1("SELECT * FROM fits WHERE id=?", (r["id"],))
            if b and f:
                try:
                    calc_budget.on_observed(b, f)
                except Exception as e:
                    events.emit("error", f"counting the experiment fit {r['id']}: {e}", business_id=r["business_id"])


ESC_RUNNER_FIELDS = ("state", "hcd_status", "updated_at", "auto_retries", "model_version")
ESC_RECOVERY_FIELDS = ("status", "attempt", "limit", "pending", "reason")
ESC_FEEDBACK_MAX = 20000
_ESC_COUNT = re.compile(r"rows|columns", re.I)
_ESC_WORD = re.compile(r"^[\w .:+-]{1,120}$")


def _esc_obj(raw: Any) -> dict:
    v = raw if isinstance(raw, dict) else db.jload(raw, {}) if isinstance(raw, str) else {}
    return v if isinstance(v, dict) else {}


def _esc_pick(d: Any, names: tuple) -> dict:
    """The named fields of `d` whose values are flags, finite numbers or short words."""
    out = {}
    for k in names:
        v = d.get(k) if isinstance(d, dict) else None
        if isinstance(v, bool) or (isinstance(v, (int, float)) and math.isfinite(v)) \
                or (isinstance(v, str) and _ESC_WORD.match(v)):
            out[k] = v
    return out


def _esc_iso(ts: Any) -> str | None:
    try:
        return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(float(ts))) if ts else None
    except (TypeError, ValueError, OverflowError, OSError):
        return None


def _esc_hours(ts: Any, now: float) -> float | None:
    try:
        return round((now - float(ts)) / 3600, 2) if ts else None
    except (TypeError, ValueError):
        return None


def _esc_ago(hours: float | None) -> str:
    if hours is None:
        return "at an unknown time"
    return (f"{max(0, round(hours * 60))} min ago" if hours < 1.5 else f"{hours:.1f} h ago" if hours < 48
            else f"{hours / 24:.1f} days ago")


def _esc_menu(m: dict, now: float) -> dict:
    from . import menus
    exp = m.get("expires_at")
    return {"id": m["id"], "seq": m["seq"], "status": m["status"], "expires_at": _esc_iso(exp),
            "closed_at": _esc_iso(m.get("closed_at")), "closed": m["status"] in menus.CLOSED,
            "expired": bool(exp) and float(exp) < now}


def escalation_facts(b: dict, f: dict, now: float | None = None) -> dict:
    from . import attempts, menus
    now = now or time.time()
    bid = b["id"]
    b = db.business(bid) or b
    model, cc = p34.fit_settings(f)
    live = _live(f)
    fit = {"id": f["id"], "engine": f.get("engine"), "model": model or f.get("model") or None,
           "confidence_correction": cc, "status": f.get("status"), "phase": f.get("phase"),
           "error_code": f.get("error_code"), "attempt": f.get("attempt"), "live": live,
           "cancelled": attempts.cancel_words(f, robot=True) or None,
           "submitted_at": _esc_iso(f.get("submitted_at")), "submitted_hours_ago": _esc_hours(f.get("submitted_at"), now),
           "polled_at": _esc_iso(f.get("updated_at")), "polled_hours_ago": _esc_hours(f.get("updated_at"), now)}
    prog = _esc_obj(f.get("progress"))
    runner = prog.get("runner") if isinstance(prog.get("runner"), dict) else {}
    progress = _esc_pick(prog, ("phase",))
    run = _esc_pick(runner, ESC_RUNNER_FIELDS)
    rec = _esc_pick(runner.get("recovery"), ESC_RECOVERY_FIELDS)
    if rec:
        run["recovery"] = rec
    if run:
        progress["runner"] = run
    pr = _esc_obj(_esc_obj(f.get("request")).get("parse_report"))
    sizes = {k: v for k, v in list(pr.items())[:200] if isinstance(k, str) and len(k) <= 80 and _ESC_COUNT.search(k)
             and isinstance(v, int) and not isinstance(v, bool)}
    m = menus.get(f.get("menu_id")) if f.get("menu_id") else None
    menu = _esc_menu(m, now) if m else ({"id": f["menu_id"], "note": "this menu is no longer recorded"}
                                         if f.get("menu_id") else {"note": "none: the fit is from before menus"})
    nf = newer_fit(f)
    if m and nf:
        menu["newer_fit"] = {"id": nf["id"], "status": nf["status"], "live": _live(nf),
                             "submitted_at": _esc_iso(nf.get("submitted_at"))}
    business = {"stage": b.get("stage"), "status": b.get("status")}
    cur = menus.current(bid)
    if cur and cur["id"] != f.get("menu_id"):
        newest = latest_fit(bid)
        om = _esc_menu(cur, now)
        business["open_menu"] = {**{k: om[k] for k in ("id", "seq", "status", "expires_at", "expired")},
                                 "held_back": live and bool(newest) and newest["id"] == f["id"]}
    tag = f["id"][:8]
    qs = db.q("SELECT id, title FROM tasks WHERE business_id=? AND list='question' AND status='open' "
              "AND (instr(title, ?) > 0 OR instr(body, ?) > 0) ORDER BY id LIMIT 10", (bid, tag, tag))
    return {"observed_at": _esc_iso(now), "fit": fit, "p34_progress": progress, "request": sizes, "menu": menu,
            "business": business, "open_questions": [{"id": q["id"], "title": (q["title"] or "")[:200]} for q in qs]}


def escalation_facts_text(facts: dict) -> str:
    fit = facts.get("fit") or {}
    parts = [f"status {fit.get('status')}" + (f" / phase {fit['phase']}" if fit.get("phase") else ""),
             f"submitted {_esc_ago(fit.get('submitted_hours_ago'))}"]
    if fit.get("model"):
        parts.append(f"model {fit['model']}" + (f", selectivity {fit['confidence_correction']:g}"
                                                 if fit.get("confidence_correction") is not None else ""))
    if fit.get("error_code"):
        parts.append(f"error code {fit['error_code']}" + (f" ({fit['cancelled']})" if fit.get("cancelled") else ""))
    run = (facts.get("p34_progress") or {}).get("runner") or {}
    if run:
        rec = run.get("recovery") or {}
        line = f"P34 runner: {run.get('state') or 'state unknown'}"
        if rec:
            line += (f", recovery attempt {rec.get('attempt', '?')} of {rec.get('limit', '?')}"
                     + (f", {rec['status']}" if rec.get("status") else "")
                     + (f" ({rec['reason']})" if rec.get("reason") else ""))
        if run.get("auto_retries"):
            line += f", {run['auto_retries']} automatic retr{'y' if run['auto_retries'] == 1 else 'ies'}"
        parts.append(line)
    sizes = facts.get("request") or {}
    if sizes:
        parts.append("request " + ", ".join(f"{k} {v}" for k, v in list(sizes.items())[:8]))
    m = facts.get("menu") or {}
    if m.get("seq") is None:
        parts.append("menu: " + ("no longer recorded" if m.get("id") else "none (fit from before menus)"))
    elif m.get("closed"):
        parts.append(f"menu #{m['seq']} {m['status']}" + (f" at {m['closed_at']}" if m.get("closed_at") else ""))
    else:
        parts.append(f"menu #{m['seq']} {m['status']}" + ((f", valid until {m['expires_at']}"
                                                            + (" (passed)" if m.get("expired") else ""))
                                                           if m.get("expires_at") else ""))
    nf = m.get("newer_fit")
    if nf:
        parts.append(f"the same menu was submitted again since: fit {nf['id']}, "
                     + ("still running at P34" if nf.get("live") else f"status {nf.get('status')}"))
    biz = facts.get("business") or {}
    om = biz.get("open_menu")
    if om:
        say = f"#{om['seq']} ({om['status']}" + (f", valid until {om['expires_at']}" if om.get("expires_at") else "") + ")"
        parts.append(f"holding back menu {say}" if om.get("held_back") else f"the business's open menu: {say}")
    parts.append(f"business at stage {biz.get('stage')}, status {biz.get('status')}")
    qs = facts.get("open_questions") or []
    if qs:
        parts.append(f"{len(qs)} open member question{'s' if len(qs) != 1 else ''} naming this fit: "
                     + "; ".join(f"“{q['title'][:100]}”" for q in qs[:3]))
    return f"As the app last saw this fit (polled {_esc_ago(fit.get('polled_hours_ago'))}): " + "; ".join(parts) + "."


def _menu_closed(f: dict) -> bool:
    """The fit's menu ended (expired, no trade, superseded…): its tables are never submitted again."""
    from . import menus
    m = menus.get(f["menu_id"]) if f.get("menu_id") else None
    return bool(m and m["status"] in menus.CLOSED)


MOVED_ON = (*p34.LIVE, "done")


def newer_fit(f: dict, statuses: tuple[str, ...] | None = None) -> dict | None:
    if not f.get("menu_id"):
        return None
    st = tuple(statuses or ())
    return db.q1("SELECT * FROM fits WHERE business_id=? AND menu_id=? AND id!=? AND COALESCE(submitted_at, 0)>? "
                 + (f"AND status IN ({','.join('?' * len(st))}) " if st else "") + "ORDER BY submitted_at DESC LIMIT 1",
                 (f["business_id"], f["menu_id"], f["id"], float(f.get("submitted_at") or 0), *st))


CASE_JOIN_S = 24 * 3600
CASE_JOINED_MAX = 50
CASE_TELL_S = 6 * 3600


def case_fit_id(e: dict | None) -> str | None:
    """The fit escalation `e` is about now: the newest failure that joined the case (_join_case), else the fit it was sent for."""
    if not e:
        return None
    joined = [j for j in e.get("joined") or [] if isinstance(j, dict) and j.get("fit")]
    return joined[-1]["fit"] if joined else e.get("fit")


def open_case(b: dict, now: float | None = None) -> dict | None:
    e = last_escalation(b)
    if not e or not e.get("fit") or not _awaiting_answer(e) or (e.get("answer") or "").strip():
        return None
    if (now or time.time()) - float(e.get("last_at") or e.get("at") or 0) > CASE_JOIN_S:
        return None
    ef = db.q1("SELECT submitted_at FROM fits WHERE id=? AND business_id=?", (e["fit"], b["id"]))
    since = float((ef or {}).get("submitted_at") or e.get("at") or 0)
    if db.q1(f"SELECT 1 FROM fits WHERE business_id=? AND engine='p34' AND {succeeded_sql()} AND "
             "(id=? OR COALESCE(submitted_at, 0)>?) LIMIT 1", (b["id"], e["fit"], since)):
        return None
    return e


def diagnosis_case(b: dict) -> dict | None:
    e = open_case(b)
    if not e:
        return None
    return e if p34_side_count(b) + 1 >= int(db.get_setting("p34_side_attempts_before_escalation", 3)) else None


def _join_case(b: dict, f: dict, case: dict, auto: bool) -> dict:
    bid, now = b["id"], time.time()
    newer = newer_fit(f, MOVED_ON)
    with db._write_lock:
        es = [dict(x) for x in (db.business(bid) or b)["meta"].get("escalations") or []]
        if es:
            joined = [j for j in es[-1].get("joined") or [] if isinstance(j, dict) and j.get("fit") != f["id"]]
            es[-1].update(joined=(joined + [{"fit": f["id"], "at": now, "code": f.get("error_code"),
                                             "auto": auto}])[-CASE_JOINED_MAX:], last_at=now)
            db.merge_meta(bid, escalations=es)
    cid = case.get("id") or "?"
    lead = (f"fit {f['id']} failed on P34's side again — it joins the HyperC team's open case {cid} (sent "
            f"{_esc_clock(case.get('at'), now)}); nothing is sent again")
    res = {"delivered": True, "joined": cid, "id": case.get("id"), "state": "open", "live": False, "parked": False,
           "facts": {}}
    cancelled = f.get("error_code") == "fit_canceled"
    if cancelled or _menu_closed(f) or newer:
        on = (f"with fit {newer['id']}" if newer and not cancelled and not _menu_closed(f)
              else "with its next menus")
        events.emit("supervisor", f"{lead}; the business goes on {on}", business_id=bid)
        res["note"] = f"Fit {f['id']} joined the HyperC team's open case {cid}; the business goes on {on}."
    else:
        res["parked"] = True
        set_status(bid, "escalated", f"P34 keeps failing on its side (fit {f['id']}) — the HyperC team has the case")
        plan = p34_retry_plan(db.business(bid) or b, now)
        events.emit("supervisor", f"{lead}. The business waits: {p34_retry_words(plan, now)}", business_id=bid)
        res["note"] = (f"Fit {f['id']} joined the HyperC team's open case {cid}; nothing was sent again. The business "
                       f"waits: {p34_retry_words(plan, now)}. Do not resubmit.")
        with db._write_lock:
            es = [dict(x) for x in (db.business(bid) or b)["meta"].get("escalations") or []]
            told = float(es[-1].get("told_at") or 0) if es else 0.0
            if es and (not told or now - told > CASE_TELL_S):
                es[-1]["told_at"] = now
                db.merge_meta(bid, escalations=es)
                db.notify(bid, "warn", f"“{b['name']}”: P34 still fails on its side (fit {f['id']}). The HyperC team "
                                       f"has the case since {_esc_clock(case.get('at'), now)}; nothing was sent "
                                       f"again. {p34_retry_words(plan, now)[0].upper()}"
                                       f"{p34_retry_words(plan, now)[1:]}.")
    events.state(bid, "business")
    return res


def escalate(b: dict, f: dict, auto: bool = False) -> dict:
    import httpx
    live = _live(f)
    case = None if live else open_case(b)
    if case:
        return _join_case(b, f, case, auto)
    newer = None if live else newer_fit(f, MOVED_ON)
    facts = escalation_facts(b, f)
    fb = (f.get("feedback") or "").strip()
    feedback = escalation_facts_text(facts) + "\n\n" + (f"P34's feedback:\n{fb}" if fb else
                                                        "P34 has sent no feedback for this fit yet.")
    payload = {"business_name": b["name"], "market_id": b["market_id"], "session_ids": [f["id"]],
               "attempts": p34_side_count(b), "error_code": f.get("error_code"),
               "p34_feedback": feedback[:ESC_FEEDBACK_MAX], "agent_diagnosis": (f.get("diagnosis") or "")[:8000],
               "facts": facts, "automatic": auto, "install_id": markets.install_id(), "edition": config.EDITION}
    res: dict = {"delivered": False}
    key = account.p34_key()
    if key:
        try:
            r = outbound.post(f"{config.HUB_URL}/v1/escalations", json=payload, timeout=30,
                              headers={"Authorization": f"Bearer {key}", "User-Agent": config.USER_AGENT})
            res = {"delivered": r.status_code < 300, "status": r.status_code, "response": r.text[:500]}
            if res["delivered"]:
                try:
                    res["id"] = (r.json() or {}).get("id")
                except ValueError:
                    pass
                res["state"] = "open"
        except httpx.HTTPError as e:
            res = {"delivered": False, "error": str(e)}
    with db._write_lock:
        es = (db.business(b["id"]) or b)["meta"].get("escalations") or []
        db.merge_meta(b["id"], escalations=es + [{"at": time.time(), "fit": f["id"], **res,
                                                   **({"live": True} if live else {}),
                                                   **({"newer_fit": newer["id"]} if newer else {})}])
    who = "the supervisor" if auto else "the robot"
    parked = False
    if live:
        if res.get("delivered"):
            db.notify(b["id"], "info", f"“{b['name']}”: {who} asked the HyperC team to look at P34 fit {f['id']}, "
                                       "which is still running at P34. The business keeps waiting on the fit; the "
                                       "team's answer will show here.")
            events.emit("supervisor", f"fit {f['id']} (still running at P34) sent to the HyperC team; the business "
                                      "keeps waiting on it", business_id=b["id"])
        else:
            db.notify(b["id"], "warn", f"“{b['name']}”: {who}'s escalation of P34 fit {f['id']}, which is still "
                                       "running at P34, could not be delivered to the HyperC team. The business "
                                       "keeps waiting on the fit; if it stays stuck, email support@hyperc.com.")
            events.emit("supervisor", f"the escalation of fit {f['id']} (still running at P34) could not be "
                                      f"delivered: {res.get('error') or res.get('status') or 'no P34 key'}",
                        business_id=b["id"])
    elif f.get("error_code") == "fit_canceled" or _menu_closed(f) or newer:
        from . import attempts
        cancelled = f.get("error_code") == "fit_canceled"
        ended = not cancelled and _menu_closed(f)
        if cancelled or ended:
            what = f"was {attempts.cancel_words(f)}" if cancelled else "belongs to a menu that has ended"
            on, short = "with its next menus", "cancelled" if cancelled else "its menu ended"
        else:
            what = (f"was already followed by fit {newer['id']} for the same menu ("
                    + ("still running at P34)" if _live(newer) else "finished)"))
            on, short = f"with fit {newer['id']}", f"its menu was submitted again as fit {newer['id']}"
        if res.get("delivered"):
            db.notify(b["id"], "info", f"“{b['name']}”: {who} asked the HyperC team to look at P34 fit {f['id']}, "
                                       f"which {what}. The business goes on {on}; the team's "
                                       "answer will show here.")
        else:
            db.notify(b["id"], "warn", f"“{b['name']}”: {who}'s escalation of P34 fit {f['id']}, which {what}, could "
                                       "not be delivered to the HyperC team "
                                       f"({res.get('error') or res.get('status') or 'no P34 key'}). The business goes "
                                       f"on {on}; email support@hyperc.com about the fit if P34 keeps failing on its "
                                       "side.")
        events.emit("supervisor", f"fit {f['id']} ({short}) "
                                  + (f"sent to the HyperC team; the business goes on {on}"
                                     if res.get("delivered") else "could not be sent to the HyperC team: "
                                     f"{res.get('error') or res.get('status') or 'no P34 key'}"),
                    business_id=b["id"])
    elif res.get("delivered"):
        parked = True
        set_status(b["id"], "escalated", f"fit {f['id']} sent to the HyperC team for manual review")
        from . import member_asks
        db.notify(b["id"], "warn", f"P34 kept failing on its side for “{b['name']}”; the case went to the HyperC team.",
                  task_id=member_asks._guard("a case with the HyperC team", member_asks.escalation, b["id"], bell=False,
                                             bid=b["id"]))
    else:
        set_status(b["id"], "needs_user", "escalation could not be delivered")
        ask(b["id"], "P34 keeps failing on its side and the escalation could not be delivered — please email support.",
            body=json.dumps(payload, indent=1)[:4000],
            links=[{"title": "Email support@hyperc.com", "url": f"mailto:support@hyperc.com?subject=P34%20fit%20{f['id']}"}])
    events.state(b["id"], "business")
    return {**res, "live": live, "parked": parked, "facts": facts}



_esc_sync_lock = threading.Lock()


def last_escalation(b: dict) -> dict | None:
    """The business's latest escalation as recorded on it (meta.escalations), or None."""
    es = b["meta"].get("escalations") or []
    return es[-1] if es else None


def _escalated_fit(b: dict) -> dict | None:
    """The fit the business's latest escalation is about now (its fits row: case_fit_id — the newest failure that joined the case, else the fit it was sent for), or None."""
    fid = case_fit_id(last_escalation(b))
    if not fid:
        return None
    return db.q1("SELECT * FROM fits WHERE id=? AND business_id=?", (fid, b["id"]))


def release_escalation(b: dict, why: str) -> bool:
    bid = b["id"]
    with db._write_lock:
        cur = db.business(bid)
        if not cur or cur["status"] != "escalated":
            return False
        es = [dict(x) for x in cur["meta"].get("escalations") or []]
        if es:
            es[-1].update(released_at=time.time(), released=why[:300])
        db.merge_meta(bid, status_at=time.time(), **OUTAGE_OVER, **({"escalations": es} if es else {}))
        db.update_business(bid, status="running", status_reason="")
    events.emit("supervisor", "status → running", business_id=bid)
    e = es[-1] if es else {}
    answer = ("The team's answer is with the robots." if (e.get("answer") or "").strip() else
              "The team's answer will still show here and reach the robots.")
    events.emit("supervisor", f"{why} — the business no longer waits for the HyperC team and goes on",
                business_id=bid)
    db.notify(bid, "info", f"“{cur['name']}”: {why} — the business no longer waits for the HyperC team"
                           + (f" about fit {case_fit_id(e)}" if e.get("fit") else "") + f" and goes on. {answer}")
    events.state(bid, "business")
    from . import member_asks
    member_asks._guard("a case with the HyperC team", member_asks.escalation, bid, bid=bid)
    return True


def escalation_moot(b: dict) -> str | None:
    from . import menus
    if b.get("status") != "escalated":
        return None
    f = _escalated_fit(b)
    if not f or not f.get("menu_id"):
        return None
    m = menus.get(f["menu_id"])
    if m and m["status"] in menus.CLOSED:
        return f"menu #{m['seq']} has ended ({menus.STATUS_WORDS.get(m['status'], m['status'])})"
    nf = newer_fit(f, MOVED_ON)
    if nf:
        return (f"fit {nf['id']}, submitted again for " + (f"menu #{m['seq']}" if m else "the same menu")
                + (", is running at P34" if _live(nf) else ", finished"))
    return None


def escalated_fit_finished(b: dict, f: dict) -> bool:
    e = last_escalation(b)
    if b["status"] != "escalated" or not e or not e.get("fit") or f["status"] != "done" or unfinished_empty(f):
        return False
    if case_fit_id(e) != f["id"]:
        ef = _escalated_fit(b)
        if not (ef and ef.get("menu_id") and ef["menu_id"] == f.get("menu_id")
                and float(f.get("submitted_at") or 0) > float(ef.get("submitted_at") or 0)):
            return False
        return release_escalation(b, f"fit {f['id']}, submitted again for the same menu as fit {ef['id']}, finished")
    with db._write_lock:
        es = [dict(x) for x in db.business(b["id"])["meta"].get("escalations") or []]
        if es and case_fit_id(es[-1]) == f["id"]:
            es[-1]["fit_finished_at"] = time.time()
            db.merge_meta(b["id"], escalations=es)
    return release_escalation(b, f"P34 finished fit {f['id']} after all")


def escalation_open_for(b: dict, fid: str) -> bool:
    """The business's latest escalation is about fit `fid` (sent for it, or `fid` joined it) and still waits for the HyperC team."""
    e = last_escalation(b)
    return bool(e and (e.get("fit") == fid or any(isinstance(j, dict) and j.get("fit") == fid
                                                  for j in e.get("joined") or [])) and _awaiting_answer(e))


P34_RETRY_MINUTES = (30, 60, 120)
P34_RETRY_MAX = 8
P34_RETRY_GAP_S = 10 * 60


def _p34_side_fit(f: dict | None) -> bool:
    if f and unfinished_empty(f):
        return f.get("diagnosis_side") == "p34"
    return bool(f and f.get("status") == "failed" and f.get("error_code") != "fit_canceled"
                and (f.get("diagnosis_side") == "p34" or f.get("error_code") in p34.P34_SIDE_CODES))


def p34_works_since(since: float) -> dict | None:
    return db.q1("SELECT f.id, f.business_id, COALESCE(f.changed_at, f.updated_at) AS at, b.name FROM fits f "
                 f"LEFT JOIN businesses b ON b.id=f.business_id WHERE f.engine='p34' AND {succeeded_sql('f.')} AND "
                 "COALESCE(f.changed_at, f.updated_at)>? ORDER BY at LIMIT 1", (since,))


def _retry_inputs(fid: str) -> dict:
    prev = db.q1("SELECT id, business_id, model, request FROM fits WHERE id=?", (fid,)) or {}
    model, _ = p34.fit_settings(prev)
    return {"model": model, "window": p34.fit_window_used(prev),
            "policy": p34.label_policy_used(prev), "blank": p34.label_blank_used(prev),
            **_own_risk(prev, db.business(prev["business_id"]) if prev.get("business_id") else None)}


def _own_risk(prev: dict | None, b: dict | None) -> dict:
    used = p34.label_risk_used(prev)
    return {"risk": used} if used or (b or {}).get("label_risk") else {}


def _retry_latest(b: dict, m: dict, now: float) -> float:
    """The latest time the parked-case retry may send menu `m`'s fit: its expiry less this business's fit time (menus.fit_need); no expiry, never too late."""
    from . import menus
    return (float(m["expires_at"]) - float(menus.fit_need(b, now)["need_s"]) if m.get("expires_at")
            else float("inf"))


def p34_retry_plan(b: dict, now: float | None = None) -> dict | None:
    from . import flags, menus
    if not b or b.get("status") != "escalated" or not flags.run_on(b):
        return None
    e = last_escalation(b)
    if not e or not _awaiting_answer(e) or (e.get("answer") or "").strip():
        return None
    f = _escalated_fit(b)
    if not _p34_side_fit(f) or not f.get("menu_id"):
        return None
    m = menus.get(f["menu_id"])
    if not m or m["status"] in menus.CLOSED or menus.expired_for_fit(m):
        return None
    now = now or time.time()
    done = [r for r in e.get("retries") or [] if isinstance(r, dict) and r.get("menu_id") == m["id"]]
    tried = [r for r in done if r.get("sent") is not False]
    if len(tried) >= P34_RETRY_MAX:
        return None
    unsent = 0
    for r in reversed(done):
        if r.get("sent") is not False:
            break
        unsent += 1
    parked = float(b["meta"].get("status_at") or e.get("last_at") or e.get("at") or now)
    proof = p34_works_since(parked)
    wait = (min(P34_RETRY_GAP_S * 2 ** (unsent - 1), P34_RETRY_MINUTES[-1] * 60) if unsent else
            P34_RETRY_MINUTES[min(len(tried), len(P34_RETRY_MINUTES) - 1)] * 60)
    latest = _retry_latest(b, m, now)
    at = now if proof else min(parked + wait, latest)
    allowance = safety.fit_allowance(b["id"], now)
    capped = safety.minute_up(allowance["frees_at"]) if allowance and allowance["frees_at"] is not None else None
    if capped is not None and next_fit_spared(b, **_retry_inputs(f["id"])):
        capped = None
    if capped is not None:
        at = max(at, capped)
    if at > latest or (not proof and at < parked + P34_RETRY_GAP_S):
        return None
    if proof:
        who = (f"“{proof['name']}”" if proof.get("name") and proof["business_id"] != b["id"]
               else "this business")
        why = f"P34 works again: fit {proof['id']} of {who} finished at {_esc_clock(proof['at'], now)}"
    elif unsent:
        why = (f"{max(1, round((now - parked) / 60))} min after a retry that was not sent, trying whether P34 works "
               "again")
    else:
        why = f"{max(1, round((now - parked) / 60))} min after the park, trying whether P34 works again"
    if capped is not None and capped > now:
        why += "; " + safety.fit_cap_words(allowance, to="clause", clock=_esc_clock(capped, now))
    return {"at": at, "why": why, "proof": bool(proof), "n": len(tried) + 1, "menu_id": m["id"],
            "menu_seq": m["seq"], "fit": f["id"], "case": e.get("id"),
            **({"capped": capped} if capped is not None and capped > now else {})}


def p34_retry_words(plan: dict | None, now: float | None = None) -> str:
    if not plan:
        return "it goes on when its menu ends, or when the member resumes it"
    now = now or time.time()
    when = "now" if plan["at"] <= now else f"at {_esc_clock(plan['at'], now)}"
    if plan.get("capped") and plan["at"] > now:
        return (f"the supervisor fits menu #{plan['menu_seq']} again by itself {when}, when the P34 fit allowance "
                "lets it")
    return (f"the supervisor fits menu #{plan['menu_seq']} again by itself {when}"
            + ("" if plan.get("proof") else ", or sooner once another P34 fit succeeds"))


def retry_p34_case(b: dict, plan: dict, *, background: bool = True) -> bool:
    bid, now = b["id"], time.time()
    with db._write_lock:
        cur = db.business(bid)
        if not cur or cur["status"] != "escalated":
            return False
        es = [dict(x) for x in cur["meta"].get("escalations") or []]
        if not es or es[-1].get("id") != plan.get("case"):
            return False
        es[-1]["retries"] = (list(es[-1].get("retries") or [])
                             + [{"at": now, "menu_id": plan["menu_id"], "why": plan["why"][:300]}])[-CASE_JOINED_MAX:]
        db.merge_meta(bid, status_at=now, **OUTAGE_OVER, escalations=es)
        db.update_business(bid, status="running", status_reason="")
    events.emit("supervisor", "status → running", business_id=bid)
    if cur["stage"] != "fit":
        set_stage(bid, "fit", f"the supervisor fits menu #{plan['menu_seq']} again after the P34-side failures")
    events.emit("supervisor", f"{plan['why']} — menu #{plan['menu_seq']} is fitted again unchanged (try "
                              f"{plan['n']} of {P34_RETRY_MAX}); the HyperC team's case {plan.get('case') or '?'} "
                              "stays open", business_id=bid)
    if plan["n"] == 1 or plan.get("proof"):
        db.notify(bid, "info", f"“{cur['name']}”: {plan['why']}, so menu #{plan['menu_seq']} is fitted again as it "
                               "was. The HyperC team's case stays open.")
    events.state(bid, "business")
    inputs = _retry_inputs(plan["fit"])
    from . import menus
    m = menus.get(plan["menu_id"])
    latest = _retry_latest(cur, m, now) if m else float("-inf")
    resend = latest if latest >= now + P34_RETRY_GAP_S else float("-inf")

    def go() -> None:
        try:
            res = submit_fit(db.business(bid) or cur, created_by="supervisor", resent_until=resend, **inputs)
        except Exception:
            events.emit("error", "the retry fit after the P34-side failures failed:\n"
                        + traceback.format_exc()[-1500:], business_id=bid)
            res = None
        sid = (res or {}).get("session_id")
        if not sid:
            from . import business_change, cost_structure, risk_step
            if _fit_held(db.business(bid) or cur)[1]:
                c = business_change.active(bid)
                if c and c.get("kind") in (cost_structure.KIND, risk_step.KIND) and c["status"] == "waiting":
                    business_change.try_start(c)
                return
        with db._write_lock:
            es2 = [dict(x) for x in (db.business(bid) or cur)["meta"].get("escalations") or []]
            rs = [dict(r) for r in es2[-1].get("retries") or []] if es2 else []
            if rs and rs[-1].get("at") == now:
                rs[-1].update(fit=sid, **({} if sid else {"sent": False}))
                es2[-1]["retries"] = rs
                db.merge_meta(bid, escalations=es2)
        if not sid and not _unsent_retry_parks(bid, cur["status_reason"], plan, now):
            events.emit("supervisor", f"the retry of menu #{plan['menu_seq']} was not sent to P34 — the business goes "
                                      "on as for any fit that was not sent", business_id=bid)

    if background:
        threading.Thread(target=go, daemon=True, name=f"p34-retry-{bid}").start()
    else:
        go()
    return True


def _unsent_retry_parks(bid: str, reason: str, plan: dict, started: float) -> bool:
    from . import menus
    with db._write_lock:
        cur = db.business(bid)
        if not cur or cur["status"] not in ("running", "limited") or cur["stage"] != "fit":
            return False
        es = cur["meta"].get("escalations") or []
        if not es or es[-1].get("id") != plan.get("case"):
            return False
        m = menus.get(plan["menu_id"])
        if not m or m["status"] in menus.CLOSED or menus.expired_for_fit(m):
            return False
        if db.q1("SELECT 1 FROM fits WHERE business_id=? AND submitted_at>=?", (bid, started)):
            return False
        rs = [dict(r) for r in es[-1].get("retries") or [] if isinstance(r, dict)]
        if rs and float(rs[-1].get("at") or 0) == float(started) and not rs[-1].get("fit") and "sent" not in rs[-1]:
            es = [dict(x) for x in es]
            rs[-1]["sent"] = False
            es[-1]["retries"] = rs
            db.merge_meta(bid, escalations=es)
        db.merge_meta(bid, status_at=time.time())
        db.update_business(bid, status="escalated", status_reason=reason or "P34 keeps failing on its side")
    why = " ".join(str((cur["status_reason"] if cur["status"] == "limited" else cur["meta"].get("fit_error"))
                       or "").split())[:200]
    events.emit("supervisor", "status → escalated", business_id=bid)
    events.emit("supervisor", f"the retry of menu #{plan['menu_seq']} was not sent to P34"
                              + (f" ({why})" if why else "") + " — the business is back on the HyperC team's case "
                              f"{plan.get('case') or '?'}; it is no try: "
                              + p34_retry_words(p34_retry_plan(db.business(bid))), business_id=bid)
    events.state(bid, "business")
    return True


RETRY_UNSENT_GRACE_S = 10 * 60


def stuck_retry(b: dict, now: float | None = None) -> dict | None:
    from . import flags, menus
    if not b or b.get("status") != "running" or b.get("stage") != "fit" or not b.get("started") \
            or not flags.run_on(b):
        return None
    e = last_escalation(b)
    if not e or not _awaiting_answer(e) or (e.get("answer") or "").strip():
        return None
    rs = [r for r in e.get("retries") or [] if isinstance(r, dict) and r.get("menu_id")]
    if not rs:
        return None
    r = rs[-1]
    now = now or time.time()
    started = float(r.get("at") or 0)
    if not started or now - started < RETRY_UNSENT_GRACE_S or _fit_lock(b["id"]).locked():
        return None
    if any(float(e.get(k) or 0) >= started for k in ("released_at", "resumed_at")):
        return None
    ef = _escalated_fit(b)
    st = stage_fit(b, with_result=False)
    if not ef or not _p34_side_fit(ef) or not st or st.get("id") != ef["id"]:
        return None
    if db.q1("SELECT 1 FROM fits WHERE business_id=? AND submitted_at>=?", (b["id"], started)):
        return None
    m = menus.get(r["menu_id"])
    if not m or m["status"] in menus.CLOSED or menus.expired_for_fit(m):
        return None
    return {"plan": {"case": e.get("id"), "menu_id": m["id"], "menu_seq": m["seq"]}, "started": started,
            "reason": f"P34 keeps failing on its side (fit {ef['id']}) — the HyperC team has the case"}


def check_p34_recovered(now: float | None = None, *, background: bool = True) -> list[str]:
    now = now or time.time()
    out = []
    for row in db.q("SELECT id FROM businesses WHERE status='escalated'"):
        b = db.business(row["id"])
        plan = p34_retry_plan(b, now) if b else None
        if plan and plan["at"] <= now and retry_p34_case(b, plan, background=background):
            out.append(b["id"])
    return out


def _retry_failed_again(b: dict, f: dict) -> bool:
    e = last_escalation(b)
    unfinished = unfinished_empty(f)
    if (not e or not (unfinished or (f.get("status") == "failed" and f.get("error_code") in p34.P34_SIDE_CODES))
            or not any(isinstance(r, dict) and r.get("fit") == f["id"] for r in e.get("retries") or [])
            or not open_case(b)):
        return False
    how = ("P34 could not finish its analysis of it again" if unfinished
           else f"failed the same way ({f['error_code']})")
    db.update("fits", "id", f["id"], {"diagnosis_side": "p34", "updated_at": time.time(), "diagnosis": (
        f"The supervisor's retry after the P34-side failures: {how} — P34 still fails on its side, no diagnosis "
        "robot; it joins the HyperC team's open case.")})
    f = db.q1("SELECT * FROM fits WHERE id=?", (f["id"],)) or f
    p34_side_add(b, f)
    escalate(db.business(b["id"]) or b, f, auto=True)
    events.state(b["id"], "fits")
    return True


def cancel_expired_fit(b: dict, f: dict, m: dict, *, release: str | None = None) -> bool:
    from . import attempts, menus
    fid, bid = f["id"], b["id"]
    if not release and menus.keeps_fit(db.business(bid) or b, menus.get(m["id"]) or m):
        return False
    if release and menus._team_holds(db.business(bid) or b, f):
        return False
    if not claim_fit(fid, finished=False):
        return False
    v2 = (db.q1("SELECT api FROM fits WHERE id=?", (fid,)) or {}).get("api") in p34.PROGRESSIVE
    try:
        if v2:
            p34.stop(fid, by="expiry", why=release or "its menu expired")
        else:
            p34.cancel(fid)
    except Exception as e:
        db.update("fits", "id", fid, {"handled_at": None})
        if release:
            if _every(f"release-instead:{fid}", 600):
                events.emit("supervisor", f"P34 did not cancel fit {fid} ({str(e)[:200] or type(e).__name__}) — its "
                                          "hold ended, so it is released instead", business_id=bid)
            return False
        first = menus.record_cancel_refused(m, fid, str(e)[:200] or type(e).__name__)
        event, told = menus.cancel_refused_words(db.business(bid) or b, menus.get(m["id"]) or m)
        events.emit("supervisor", event, business_id=bid)
        if first and not (isinstance(e, p34.P34Error) and e.status == 409):
            db.notify(bid, "warn", f"“{b['name']}”: {told}.")
        events.state(bid, "menus")
        events.state(bid, "business")
        return False
    now = time.time()
    stopped = db.q1("SELECT status FROM fits WHERE id=?", (fid,)) or {}
    if v2 and release and stopped.get("status") == "done" and menus.keep_mode(db.business(bid) or b, m) == "first" \
            and p34.selection(db.q1("SELECT * FROM fits WHERE id=?", (fid,)) or f)["n_selected"]:
        db.update("fits", "id", fid, {"handled_at": None})
        events.emit("supervisor", f"fit {fid}: its first portfolio came as it was stopped at the cap — it goes on as a "
                                  "late result", business_id=bid)
        cur = db.business(bid) or b
        if cur["status"] != "archived":
            _hand_off_when_free(cur, db.q1("SELECT * FROM fits WHERE id=?", (fid,)) or f)
        return False
    if not v2 or stopped.get("status") != "done":
        db.update("fits", "id", fid, {"status": "failed", "error_code": "fit_canceled", "canceled_by": "expiry",
                                      "updated_at": now, "changed_at": now})
    if release:
        menus._patch_meta(m["id"], {"kept_released": {"fit_id": fid, "at": now, "why": release, "action": "cancelled"}})
    mm = menus.get(m["id"]) or m
    first = (not release and not menus.is_probe(mm) and not (v2 and stopped.get("status") == "done")
             and menus.first_at_size(db.business(bid) or b, fid))
    if release or menus.is_probe(mm) or first:
        try:
            fr = db.q1("SELECT * FROM fits WHERE id=?", (fid,)) or f
            until = (menus.hold_limit(db.business(bid) or b, mm, fr)[0] if release and mm.get("expires_at") else
                     float(mm.get("expires_at") or now))
        except Exception:
            until = now
        menus.note_late(db.business(bid) or b, mm, {"id": fid}, min(until, now))
    text, advice = menus.expiry_cancel_words(db.business(bid) or b, menus.get(m["id"]) or m, fid)
    if v2 and stopped.get("status") == "done":
        n = p34.selection(db.q1("SELECT * FROM fits WHERE id=?", (fid,)) or f)["n_selected"]
        text = text.replace(f"fit {fid} was cancelled", f"fit {fid}'s calculation was stopped — the portfolio it had "
                            f"served ({n} trade{'s' if n != 1 else ''}) is recorded, never traded", 1)
        if not release:
            menus.cut_short(b, mm, f, by="expiry", notify=False)
    events.emit("supervisor", text, business_id=bid)
    db.notify(bid, "info", f"“{b['name']}”: {text}.{advice}")
    ended = db.q1("SELECT * FROM fits WHERE id=?", (fid,)) or f
    business_repair.terminal(ended, traded=False)
    for record in (attempts.on_fit_terminal, menus.on_fit_terminal):
        try:
            record(db.business(bid) or b, ended)
        except Exception as e:
            events.emit("error", f"recording the cancelled fit {fid}: {e}", business_id=bid)
    from . import deep_step
    deep_step.on_cancelled(db.business(bid) or b, ended)
    events.state(bid, "fits")
    events.state(bid, "business")
    return True


ESC_OPEN = {"label": "Open", "tip": "Open the business: Resume sends the robot back to the tables without waiting "
                                    "for the HyperC team (with their answer, when there is one)"}


def _esc_clock(ts: Any, now: float) -> str:
    try:
        t = float(ts)
    except (TypeError, ValueError):
        return "an unknown time"
    return time.strftime("%H:%M UTC" if time.gmtime(t)[:3] == time.gmtime(now)[:3] else "%a %H:%M UTC",
                         time.gmtime(t))


def escalation_words(e: dict, now: float | None = None, plan: dict | None = None) -> str:
    now = now or time.time()
    st = e.get("state") or ("open" if e.get("delivered") else None)
    if (e.get("answer") or "").strip():
        return (f"The HyperC team answered at {_esc_clock(e.get('received_at') or e.get('answered_at'), now)} — "
                "Resume to go on with their answer")
    if st == "closed":
        return "The HyperC team closed the case without an answer — Resume to go on"
    since = f" since {_esc_clock(e['at'], now)}" if e.get("at") else ""
    if plan:
        when = "now" if plan["at"] <= now else f"at {_esc_clock(plan['at'], now)}"
        return (f"Waiting for the HyperC team{since} — the app fits menu #{plan['menu_seq']} again by itself {when}"
                + ("" if plan.get("proof") else " (sooner once another P34 fit succeeds)")
                + " — Resume to go on without them")
    return f"Waiting for the HyperC team{since} — Resume to go on without them"


def escalation_view(b: dict) -> dict | None:
    e = last_escalation(b) if b["status"] == "escalated" else None
    if not e:
        return None
    plan = p34_retry_plan(b)
    return {"id": e.get("id"), "at": e.get("at"), "fit": case_fit_id(e), "delivered": bool(e.get("delivered")),
            "state": e.get("state") or ("open" if e.get("delivered") else None), "answer": e.get("answer"),
            "answered_at": e.get("answered_at"), "label": escalation_words(e, plan=plan), "open": dict(ESC_OPEN),
            "joined": len([j for j in e.get("joined") or [] if isinstance(j, dict)]),
            "retry": ({"at": plan["at"], "menu_seq": plan["menu_seq"], "n": plan["n"], "max": P34_RETRY_MAX}
                      if plan else None)}


def _awaiting_answer(e: dict) -> bool:
    return bool(e.get("delivered")) and (e.get("state") or "open") == "open"


def _tracked(e: dict) -> bool:
    return _awaiting_answer(e) or (bool(e.get("delivered")) and e.get("state") == "answered"
                                   and not e.get("archived_at"))


def _hub_row_for(e: dict, rows: list[dict]) -> dict | None:
    """The hub's row for one recorded escalation: by its id, or — recorded before the app kept the id — by the fit it was about and its time."""
    if e.get("id"):
        return next((r for r in rows if r.get("id") == e["id"]), None)
    for r in rows:
        try:
            sessions = json.loads(r.get("session_ids") or "[]")
        except (TypeError, ValueError):
            sessions = []
        if e.get("fit") in sessions and abs(float(r.get("ts") or 0) - float(e.get("at") or 0)) < 600:
            return r
    return None


def sync_escalations() -> int:
    if not _esc_sync_lock.acquire(blocking=False):
        return 0
    try:
        waiting = [b for b in db.businesses() if any(_tracked(e) for e in b["meta"].get("escalations") or [])]
        key = account.p34_key()
        if not waiting or not key:
            return 0
        try:
            r = outbound.get(f"{config.HUB_URL}/v1/escalations", timeout=30,
                             headers={"Authorization": f"Bearer {key}", "User-Agent": config.USER_AGENT})
            rows = [x for x in (r.json().get("escalations") or []) if isinstance(x, dict)] if r.status_code == 200 else []
        except (httpx.HTTPError, ValueError, AttributeError):
            return 0
        changed = 0
        for b in waiting:
            news = []
            with db._write_lock:
                es = [dict(e) for e in db.business(b["id"])["meta"].get("escalations") or []]
                for e in es:
                    row = _hub_row_for(e, rows) if _tracked(e) else None
                    if not row or (row.get("status") in (None, "open") and not row.get("answer")):
                        continue
                    if (row.get("status") == e.get("state") and (row.get("answer") or None) == (e.get("answer") or None)
                            and row.get("answered_at") == e.get("answered_at")):
                        continue
                    edited = bool((e.get("answer") or "").strip())
                    e.update(id=e.get("id") or row.get("id"), state=row.get("status") or "open",
                             answer=row.get("answer"), answered_at=row.get("answered_at"))
                    if (e.get("answer") or "").strip():
                        e.update(received_at=time.time(), edited=edited or None)
                    news.append(e)
                if news:
                    db.merge_meta(b["id"], escalations=es)
                    if es[-1] in news and (es[-1].get("state") != "open" or (es[-1].get("answer") or "").strip()):
                        db.merge_meta(b["id"], p34_side_failures=0, p34_side_fits=[])
            if news:
                from . import hyperc_answers
                hyperc_answers.received(b["id"])
                why = escalation_moot(db.business(b["id"]) or b)
                if why:
                    said = "answered" if any((e.get("answer") or "").strip() for e in news) else "closed the case"
                    release_escalation(db.business(b["id"]) or b, f"the HyperC team {said}, and {why}")
            from . import member_asks
            ask_id = member_asks._guard("a case with the HyperC team", member_asks.escalation, b["id"], bell=False,
                                        bid=b["id"]) if news else None
            for e in news:
                changed += 1
                if e.get("answer"):
                    text = (f"The HyperC team {'updated its answer' if e.get('edited') else 'answered'} about fit "
                            f"{e.get('fit')}: {e['answer'][:600]}")
                    db.notify(b["id"], "info", f"“{b['name']}”: {text}", task_id=ask_id if e is es[-1] else None)
                else:
                    text = f"The HyperC team closed the escalation of fit {e.get('fit')} without an answer."
                    db.notify(b["id"], "info", f"“{b['name']}”: {text}", task_id=ask_id if e is es[-1] else None)
                events.emit("supervisor", text, business_id=b["id"])
            if news:
                events.state(b["id"], "business")
        return changed
    finally:
        _esc_sync_lock.release()


def resume_escalated(bid: str, steer: str | None = None, *, refit: bool = False, who: str = caller.MEMBER) -> str:
    """The member continues a business its robot escalated to the HyperC team."""
    b = db.business(bid)
    from . import flags
    if not flags.run_on(b):
        return flags.RUN_OFF
    e = dict(last_escalation(b) or {})
    with db._write_lock:
        es = list(db.business(bid)["meta"].get("escalations") or [])
        if es:
            es[-1] = {**es[-1], "resumed_at": time.time(), "resumed": "refit" if refit else "robot"}
            db.merge_meta(bid, escalations=es)
    db.update_business(bid, started=1)
    set_status(bid, "running")
    db.merge_meta(bid, **OUTAGE_OVER, p34_side_failures=0, p34_side_fits=[])
    telemetry_active(db.business(bid))
    if refit:
        if db.business(bid)["stage"] != "fit":
            set_stage(bid, "fit", "the member asked for the fit again after the escalation")
        prev = (db.q1("SELECT * FROM fits WHERE id=? AND business_id=?", (case_fit_id(e), bid))
                if e.get("fit") else None)
        window = policy = blank = None
        own: dict = {}
        if prev:
            model, _ = p34.fit_settings(prev)
            window = p34.fit_window_used(prev)
            policy = p34.label_policy_used(prev)
            blank = p34.label_blank_used(prev)
            own = _own_risk(prev, db.business(bid))
        else:
            from . import menus
            fp = ((menus.current(bid) or {}).get("meta") or {}).get("fit_params") or {}
            model = fp.get("model") or None
        res = submit_fit(db.business(bid), manual=True, model=model, window=window,
                         policy=policy, blank=blank, **own)
        return "submitted the fit again" if res else "could not submit the fit again"
    refresh_kit(db.business(bid))
    b = db.business(bid)
    kit = b["meta"].get("kit_changed") or []
    if b["stage"] in ("fit", "assemble"):
        if b["stage"] == "fit":
            set_stage(bid, "assemble", "resumed after the escalation to the HyperC team")
        queue_main(db.business(bid), prompts.escalation_resume_prompt(e, steer, kit),
                   title="Assemble · after the escalation")
        db.merge_meta(bid, kit_changed=None)
        return "the robot reviews the tables with the HyperC team's answer"
    by = caller.third_person(who)
    return continue_business(bid, steer, who=f"{prompts._who(by)} resumed this business{prompts._behalf(by)} after its "
                                             "escalation to the HyperC team" + prompts.escalation_note(e, kit), by=by)


def refresh_kit(b: dict) -> list[str]:
    try:
        files = businesses.refresh_kit(b)
    except Exception as e:
        events.emit("error", f"refreshing the market kit failed: {e}", business_id=b["id"])
        return []
    if files:
        with db._write_lock:
            prev = db.business(b["id"])["meta"].get("kit_changed") or []
            db.merge_meta(b["id"], kit_changed=sorted(set(prev) | set(files)), kit_updated_at=time.time())
        events.emit("supervisor", "HyperC updated the market kit: " + ", ".join(f"skills/market/{f}" for f in files)
                    + " — the robot re-reads it at its next step", business_id=b["id"])
    return files



def enter_budget_pause(reason: str) -> None:
    st = db.get_setting("budget_state", {}) or {}
    if st.get("paused"):
        return
    db.set_setting("budget_state", {"paused": True, "since": time.time(), "reason": reason[:500]})
    for b0 in db.businesses():
        with db._write_lock:
            b = db.business(b0["id"])
            if not b or b["status"] not in ("running", "waiting_data", "needs_user", "limited"):
                continue
            db.merge_meta(b["id"], status_before_budget=b["status"], status_reason_before_budget=b["status_reason"])
            db.update_business(b["id"], status="budget", status_reason="token budget exhausted — resumes when replenished")
        codex_runner.stop_business(b["id"], "budget")
        say_status(b["id"], "budget", "token budget exhausted — resumes when replenished")
        events.state(b["id"], "business")
    from . import member_asks
    db.notify(None, "error", "Token budget exhausted — every robot is paused and will resume automatically when the "
                             f"balance is replenished. ({reason[:200]})",
              task_id=member_asks._guard("the balance", member_asks.budget, bell=False))
    events.emit("supervisor", f"BUDGET PAUSE: {reason}")


def check_budget_recovery(now: bool = False) -> None:
    st = db.get_setting("budget_state", {}) or {}
    if not st.get("paused"):
        return
    if not now and not _every("budget_poll", float(db.get_setting("budget_poll_minutes", 10)) * 60):
        return
    ok = False
    try:
        if account.llm_provider() == "hub":
            hub = account.hub_account(force=True) or {}
            if "budget" in hub:
                bud = hub["budget"] if isinstance(hub["budget"], dict) else {}
                ok = bool(bud.get("ok")) or str(bud.get("reason") or "").startswith("robot_allowance")
            else:
                bal = account.p34_balance(force=True) or {}
                ok = float(bal.get("balance") or 0) > 0
        else:
            r = outbound.get(f"{config.DEEPSEEK_URL}/user/balance", timeout=15,
                             headers={"Authorization": f"Bearer {account.byok_key()}"})
            ok = bool(r.json().get("is_available"))
    except Exception:
        ok = False
    events.emit("supervisor", f"budget check: {'replenished — resuming' if ok else 'still exhausted'}")
    if not ok:
        return
    db.set_setting("budget_state", {"paused": False, "resumed_at": time.time(), "last_since": st.get("since")})
    from . import member_asks
    member_asks._guard("the balance", member_asks.budget, bell=False)
    for b in db.businesses():
        if b["status"] == "budget":
            restore_after_budget(b)
    db.notify(None, "success", "Token budget replenished — robots resumed.")


def restore_after_budget(b: dict) -> str:
    """One business back from the budget pause (check_budget_recovery; the state review once the pause is over): the status the pause found, then what the pause held back."""
    prev = b["meta"].get("status_before_budget") or "running"
    st = db.get_setting("budget_state", {}) or {}
    from . import portfolio_review
    restore_status(b["id"], prev, portfolio_review.restored_reason(
        b["id"], prev, b["meta"].get("status_reason_before_budget") or ""))
    say_status(b["id"], prev, "the token budget was replenished")
    after_pause(b["id"], prev, stopped="budget",
                prompt="The token budget was replenished; continue where you left off.",
                since=st.get("since") if st.get("paused") else st.get("last_since"))
    return prev



def restore_status(bid: str, status: str, reason: str = "") -> None:
    """Put back the status a pause found, stamping when (the state review's clock)."""
    db.update_business(bid, status=status, status_reason=reason)
    db.merge_meta(bid, status_at=time.time())
    events.state(bid, "business")


def after_pause(bid: str, prev: str, *, stopped: str, prompt: str, since: float | None = None) -> None:
    """A pause (the token budget, machine resources) ended and status `prev` is back."""
    b = db.business(bid)
    if not b:
        return
    if b["started"] and prev not in HELD and not run_pending_decision(bid):
        f = unhandled_fit(b)
        if f:
            hand_off_fit(b, f)
        elif prev in ("running", "limited") and not main_active(bid):
            last = last_main(bid)
            from . import risk_step
            if last and last["status"] == "stopped" and (last.get("error") or "") == stopped \
                    and not risk_step.dead_side(last, b):
                from . import portfolio_review
                if portfolio_review.stale_fix(b, last):
                    continue_business(bid, who="The pause ended")
                else:
                    kw = risk_step.retry_kw(last, b)
                    if place := kept_place(last):
                        kw["meta"] = {**(kw.get("meta") or {}), **place}
                    queue_main(b, prompt, title=f"{prompts.STAGE_TITLES.get(b['stage'], b['stage'])} · resumed",
                               resume=True, **kw)
    if b["started"] and prev not in HELD and since is not None:
        try:
            resume_side_runs(db.business(bid) or b, stopped=stopped, since=since, prompt=prompt)
        except Exception as e:
            events.emit("error", f"the side robots the pause stopped could not be queued again: {e}", business_id=bid)
    release_answers(bid)


PAUSE_SINCE_SLACK = 5.0


def resume_side_runs(b: dict, *, stopped: str, since: float, prompt: str) -> list[str]:
    from . import runtimes, senior
    bid = b["id"]
    out: list[str] = []
    rows = db.q("SELECT * FROM runs WHERE business_id=? AND kind IN ('subtask','publish') AND status='stopped' AND "
                "error=? AND COALESCE(ended_at, created_at)>=? ORDER BY created_at", (bid, stopped,
                                                                                         since - PAUSE_SINCE_SLACK))
    for r in rows:
        with db._write_lock:
            cur = db.q1("SELECT meta FROM runs WHERE id=?", (r["id"],)) or {}
            meta = db.jload(cur.get("meta"), {}) or {}
            if "pause_resumed" in meta:
                continue
            title = re.sub(r"( · resumed)+$", "", r["title"] or "") or "A side robot"
            why = ""
            busy = next((x for x in active_runs(bid, ("subtask", "publish")) if x["role"] == r["role"]), None)
            if ends_here(r):
                why = not_resumed(r)
            elif r["role"] == senior.REVIEW_ROLE or (meta.get("senior") or {}).get("kind") == "review":
                why = "a senior review ends with what it wrote"
            elif not b["started"] and not meta.get("member"):
                why = "the business was never started"
            elif b["status"] in HELD:
                why = status_refusal(b).split(" — ")[0]
            elif busy:
                why = f"“{busy['title']}” does that work now"
            elif db.q1("SELECT id FROM runs WHERE business_id=? AND role=? AND kind IN ('subtask','publish') AND "
                       "created_at>? AND id!=?", (bid, r["role"], r["created_at"], r["id"])):
                why = "a newer robot of its kind ran since"
            rid = ""
            if not why:
                owner = ((runtimes.thread_owner(r["thread_id"]) or r.get("runtime") or "hyperc")
                         if r["thread_id"] else "")
                thread = r["thread_id"] if r["thread_id"] and owner == runtimes.effective(b) else None
                own = without_run_blocks(r["prompt"] or "")[:8000]
                task = prompt if thread else (codex_runner.FRESH_PREFIX + own + "\n\n" + prompt) if r["thread_id"] \
                    else own
                keep = {k: meta[k] for k in ("member", "ram_repair", "costs_job", "who", "instruction", "job", "step",
                                             "restart_resumes", "found") if k in meta}
                keep |= kept_place({"started_at": r.get("started_at"), "meta": meta})
                rid = codex_runner.new_run(bid, kind=r["kind"], role=r["role"], title=f"{title} · resumed",
                                           prompt=task, stage=b["stage"], thread_id=thread, parent_run=r["id"],
                                           meta={**keep, "pause_resume_of": r["id"]})
                out.append(rid)
            db.update("runs", "id", r["id"], {"meta": db.jdump({**meta, "pause_resumed": rid})})
        if rid:
            events.emit("supervisor", f"the “{title}” robot the pause stopped continues where it left off",
                        business_id=bid, run_id=rid)
        else:
            events.emit("supervisor", f"the “{title}” robot the pause stopped is not started again: {why}",
                        business_id=bid, run_id=r["id"])
    return out


def hold_answer(bid: str, tid: int) -> str:
    with db._write_lock:
        b = db.business(bid) or {}
        db.merge_meta(bid, answers_held=[*((b.get("meta") or {}).get("answers_held") or []), tid])
    run = held_by_run_when_back(b)
    tail = " and RUN is switched on" if run else ""
    if b.get("status") == "archived":
        events.emit("supervisor", f"answer kept — the robot acts on it when the business is unarchived{tail}",
                    business_id=bid)
    else:
        events.emit("supervisor", f"answer kept — the robot acts on it when the pause ends{tail}", business_id=bid)
    return kept_said(b, run)


ANSWER_SENT = "Answer sent — the robot continues"
ANSWER_RUN_OFF = "Answer saved — RUN is off for this business: the robot reads it when you switch RUN on"
ANSWER_OFF = "Answer saved — DATA and RUN are off for this business: the robot reads it when you switch them on"
ANSWER_NEXT_RUN = "Answer saved — the robot reads it at its next run"
ANSWER_SAVED = "Answer saved"
ANSWER_KEPT_PAUSE = "Answer kept — the robot acts on it when the pause ends."
ANSWER_KEPT_PAUSE_RUN_OFF = "Answer kept — the robot acts on it when the pause ends and you switch RUN on."


def kept_said(b: dict, run_off: bool | None = None) -> str:
    from . import archive
    run_off = held_by_run_when_back(b) if run_off is None else run_off
    if b.get("status") == "archived":
        return archive.ANSWER_KEPT_RUN_OFF if run_off else archive.ANSWER_KEPT
    return ANSWER_KEPT_PAUSE_RUN_OFF if run_off else ANSWER_KEPT_PAUSE


def held_by_run_when_back(b: dict) -> bool:
    from . import archive, flags
    st, meta = b.get("status"), b.get("meta") or {}
    if st == "archived":
        a = archive.info(b)
        prev = archive._before_pause(b, a.get("from_status") or "running", "")[0]
        back = {**b, "status": "running" if prev == "archived" else prev,
                "started": a.get("started", b.get("started")), "run_on": a.get("run_on", b.get("run_on", 1))}
    elif st in ("budget", "resources"):
        back = {**b, "status": meta.get(f"status_before_{st}") or "running"}
    else:
        back = b
    if not back.get("started") or flags.run_on(back):
        return False
    if not flags.data_on(back):
        return True
    if back["status"] == "needs_user":
        return back.get("stage") in flags.RUN_STAGES or (meta.get("run_hold") or {}).get("stage") == back.get("stage")
    return bool(flags.holding(back))


def answer_said(bid: str | None, since: float, took: str = "") -> str:
    from . import flags
    b = db.business(bid) if bid else None
    if b and db.q1("SELECT 1 FROM runs WHERE business_id=? AND status IN ('queued','running') AND "
                   "COALESCE(started_at, created_at)>=? LIMIT 1", (bid, since)):
        return ANSWER_SENT
    if took == "hook":
        return ANSWER_SAVED
    later = ANSWER_NEXT_RUN if took == "" else ANSWER_SENT
    if not b:
        return ANSWER_SENT
    if not b.get("started") or flags.run_on(b):
        return later
    if not flags.data_on(b):
        return ANSWER_OFF if b.get("status") == "paused" else later
    return ANSWER_RUN_OFF if flags.holding(b) else later


def release_answers(bid: str) -> None:
    with db._write_lock:
        b = db.business(bid) or {}
        held = (b.get("meta") or {}).get("answers_held") or []
        if held:
            db.merge_meta(bid, answers_held=[])
    if held:
        _release_held(bid, held)
    replay_kept(bid)


def _release_held(bid: str, held: list) -> None:
    from . import answer_router
    from . import app as _app
    pending = []
    for tid in held:
        t = db.q1("SELECT * FROM tasks WHERE id=?", (tid,))
        if t and t["status"] == "answered":
            if answer_router.enabled() and answer_router._decision(t) == "pending":
                if not t["answer_seen"] and not _app.run_hooks(t, t["answer"] or "", answer_router.routes(t)):
                    pending.append(t["id"])
            else:
                _app.act_on_answer(t, t["answer"] or "")
    answer_router.release_background(bid, pending)


def act_on_answer(bid: str, title: str, answer: str, who: str = caller.MEMBER) -> dict | None:
    """The supervisor's default for the member's answer while the business needs them (app._answer_task, the state review): Pause → paused, Simplify/Rework → those actions, anything else → resume with it."""
    low = answer.strip().lower()
    check = prompts.instrument_check(db.business(bid))
    check = f"\n{check}" if check else ""
    if not low.startswith("pause") and caller.acts_for_member(who):
        restart_window(bid, f"{caller.third_person(who)} answered “{(title or '')[:80]}”")
    if low.startswith("pause"):
        pause(bid, who=who)
    elif low.startswith(("simplify", "rework")):
        r = run_action(bid, "simplify" if low.startswith("simplify") else "rework", None, who=who)
        if not (r or {}).get("ok"):
            why = str((r or {}).get("detail") or "it was refused")
            b = db.business(bid) or {}
            db.notify(bid, "warn", f"“{b.get('name') or bid}”: {why}")
            resume(bid, f"{prompts.answered(who, title)}: {answer} — {SIMPLIFY_WORDS['answer'].format(why=why)}"
                   + check, who=who)
            return {"ok": False, "detail": why}
    else:
        resume(bid, f"{prompts.answered(who, title)}: {answer}" + check, who=who)



NUDGE = ("You went silent for a long time. If a command hangs, stop it and use a timeout. Continue the task and end "
         "with `hcb done` or `hcb blocked`.")
STALLED = "The robot stalled repeatedly — retry, or change something?"
OUTAGE_ELSEWHERE_S = 30 * 60


def silent_run(run: dict) -> bool:
    from . import runtimes
    rt = runtimes.get(run.get("runtime") or "hyperc")
    if rt is None or rt.family != "codex":
        return False
    return not int(run.get("tokens_in") or 0) and not int(run.get("tokens_out") or 0)


def outage_elsewhere(run: dict, now: float | None = None) -> bool:
    now = now or time.time()
    rt = run.get("runtime") or "hyperc"
    for r in db.q("SELECT runtime, error, tokens_in, tokens_out FROM runs WHERE business_id!=? AND ended_at>? AND "
                  "status IN ('failed','stopped') AND COALESCE(NULLIF(runtime,''),'hyperc')=?",
                  (run.get("business_id") or "", now - OUTAGE_ELSEWHERE_S, rt)):
        err = r.get("error") or ""
        if llm.is_upstream_outage(0, err) or (err.startswith("stalled:") and silent_run(r)):
            return True
    return False


def _stall_as_outage(b: dict, run: dict, minutes: int) -> bool:
    why = ("it never got an answer from its model" if silent_run(run) else
           "robots of other businesses fail on the same model provider")
    if run["kind"] != "main" and not run.get("role"):
        return False
    events.emit("supervisor", f"run stalled ({minutes} min silent) — {why}: handled as a model provider outage, "
                              "not a nudge", business_id=b["id"], run_id=run["id"])
    b = db.business(b["id"]) or b
    if run["kind"] == "main":
        upstream_backoff(b, run)
    else:
        side_outage_backoff(b, run)
    return True


def check_stalls() -> None:
    from . import senior
    senior.prefit_watch()
    senior.sandbox_refresh()
    stall = float(db.get_setting("stall_minutes", 15)) * 60
    for r in db.q("SELECT * FROM runs WHERE status='running' AND kind IN ('main','subtask','publish')"):
        if not codex_runner.is_running(r["id"]):
            continue
        b = db.business(r["business_id"])
        if not b:
            continue
        quiet = time.time() - (r["last_event_at"] or r["started_at"] or time.time())
        meta = db.jload(r.get("meta"), {})
        if quiet > stall:
            if not codex_runner.stop_if_active(r["id"], f"stalled: no events for {int(quiet // 60)} min"):
                continue
            run = db.q1("SELECT * FROM runs WHERE id=?", (r["id"],)) or r
            fix = senior.fix_of(run)
            if fix.get("kind") == "review":
                senior.review_stalled(b, run, int(quiet // 60))
                continue
            if ends_here(run):
                events.emit("supervisor", f"the “{run['title']}” robot stalled ({int(quiet // 60)} min silent) — "
                                          f"ended: {not_resumed(run)}", business_id=b["id"], run_id=r["id"])
                continue
            if not fix and (silent_run(run) or outage_elsewhere(run)) and _stall_as_outage(b, run, int(quiet // 60)):
                continue
            if not _retry_budget(b["id"], "stall_retries"):
                db.merge_meta(b["id"], stall_retries=0)
                _stalled_repeatedly(b, run, fix, int(quiet // 60))
                continue
            if fix:
                _nudge_senior(b, run, fix)
                continue
            events.emit("supervisor", f"run stalled ({int(quiet // 60)} min silent) — resumed with a nudge",
                        business_id=b["id"], run_id=r["id"])
            codex_runner.new_run(b["id"], kind=r["kind"], role=r["role"], title=r["title"] + " · nudged",
                                 prompt=NUDGE, stage=b["stage"], thread_id=r["thread_id"])
        elif (meta or {}).get("senior") and _senior_overran(b, r):
            continue
        elif why := handoff_due(r):
            try:
                hand_off(b, r, why)
            except Exception:
                events.emit("error", "the hand-off to a fresh conversation failed:\n" + traceback.format_exc()[-1500:],
                            business_id=b["id"], run_id=r["id"])


def _senior_overran(b: dict, r: dict) -> bool:
    from . import senior
    try:
        over = senior.overrun(r)
        if over:
            senior.end_overrun(b, r, *over)
        return bool(over)
    except Exception:
        events.emit("error", "ending a senior run that overran failed:\n" + traceback.format_exc()[-1500:],
                    business_id=b["id"], run_id=r["id"])
        return False


HANDOFF_SIZE_SHARE = 1.25
HANDOFF_WINDOW_SHARE = 0.95
CODEX_REPORTED_SHARE = 0.95
CODEX_COMPACT_SHARE = 0.90
RUN_TOKEN_SOFT_LIMIT = 20_000_000
HANDOFF_ERROR = "conversation too long — continued in a fresh conversation"
HANDOFF_ERRORS = (HANDOFF_ERROR, "conversation too long — compacting")
HANDOFF_TITLE = " · continued"
HANDOFF_TITLES = (HANDOFF_TITLE, " · compacted")
HANDOFF_PROMPT = ("Read memory/MEMORY.md and research/HANDOFF.md (your previous conversation grew too long and was "
                  "handed over to this fresh one), then continue:\n\n")
HANDOFF_PROMPTS = (HANDOFF_PROMPT, "Read AGENTS.md, memory/MEMORY.md and research/HANDOFF.md (your previous "
                   "conversation grew too long and was handed over to this fresh one), then continue:\n\n",
                   "Read AGENTS.md, memory/MEMORY.md and research/HANDOFF.md (your previous "
                   "conversation was compacted), then continue:\n\n")
HANDOFF_NOTE_MESSAGES = 4
HANDOFF_NOTE_CHARS = 1500
HANDOFF_FILE = "research/HANDOFF.md"


def handoff_bounds(r: dict) -> tuple[int, int] | None:
    if (r.get("runtime") or "hyperc") == "hyperc":
        from . import robot_models
        model = r.get("model") or codex_runner.exec_model()
        window, compact = robot_models.window(model), robot_models.compact_limit(model)
    else:
        reported = int(r.get("context_window") or 0)
        if reported <= 0:
            return None
        window = round(reported / CODEX_REPORTED_SHARE)
        compact = round(window * CODEX_COMPACT_SHARE)
    return compact, min(round(compact * HANDOFF_SIZE_SHARE), round(window * HANDOFF_WINDOW_SHARE))


def handoff_limit(r: dict) -> int | None:
    """The conversation size past which `r` is handed to a fresh conversation (handoff_bounds), or None."""
    bounds = handoff_bounds(r)
    return bounds[1] if bounds else None


def handoff_due(r: dict) -> str | None:
    """Why the running `r` must continue in a fresh conversation (the words of its note), or None."""
    if (db.jload(r.get("meta"), {}) or {}).get("compacted"):
        return None
    size = int(r.get("context_tokens") or 0)
    bounds = handoff_bounds(r) if size > 0 else None
    if bounds:
        compact, limit = bounds
        if size <= limit:
            return None
        return (f"Its conversation reached {size:,} tokens, past the {limit:,} the supervisor allows "
                f"(Codex compacts at {compact:,} tokens; it did not)")
    soft = int(db.get_setting("run_token_soft_limit", RUN_TOKEN_SOFT_LIMIT) or RUN_TOKEN_SOFT_LIMIT)
    billed = int(r.get("tokens_in") or 0)
    if billed <= soft:
        return None
    return (f"Its conversation's size is not known, and its model calls were billed {billed:,} input tokens in all "
            f"(cached included), past the run_token_soft_limit of {soft:,}")


def _without_handoff_prompt(prompt: str) -> str:
    """A prompt without the hand-off's own head (a continuation's task, handed off again later: never nested)."""
    while head := next((h for h in HANDOFF_PROMPTS if prompt.startswith(h)), None):
        prompt = prompt[len(head):]
    return prompt


RUN_BLOCK_START = re.compile(
    r"\n\n(?:## (?:The HyperC team's answers|Fit attempts you remember|Your current menu: |"
    + re.escape(prompts.REGULATED_BLOCK_HEADER.removeprefix("## ").strip()) + r"|"
    + re.escape(prompts.NOTES_HEADER.removeprefix("## ")) + r"|Machine memory \(RAM\) now\n"
    + r"|Data storage and plan allowances now\n"
    + r"|The member answered — act on it now, then continue:)"
    r"|\(The HyperC team's \d+ answers? to this business's escalations"
    r"|No longer current — these answers were archived"
    r"|\(The \d+ fit attempts? you remember)")


def without_run_blocks(prompt: str) -> str:
    """A run's stored prompt as it was queued: the per-run blocks the attach loop appended (they all follow the task) are cut."""
    m = RUN_BLOCK_START.search(prompt or "")
    return (prompt or "")[:m.start()] if m else (prompt or "")


def handoff_task(run: dict) -> tuple[str, str]:
    """(the task `run`'s conversation works on, the last message `run` was given when that is something else)."""
    title, origin = run.get("title") or "", run
    if run.get("thread_id") and run.get("business_id"):
        for r in db.q("SELECT title, prompt FROM runs WHERE business_id=? AND thread_id=? AND created_at<=? "
                      "ORDER BY created_at DESC LIMIT 200",
                      (run["business_id"], run["thread_id"], run.get("created_at") or time.time())):
            t = r["title"] or ""
            if t and len(t) < len(origin.get("title") or "") and title.startswith(t + " · "):
                origin = r
    task = without_run_blocks(_without_handoff_prompt(origin.get("prompt") or ""))
    last = without_run_blocks(_without_handoff_prompt(run.get("prompt") or ""))
    return task, ("" if last in (task, NUDGE) else last)


def handoff_words(run: dict, why: str) -> dict:
    task, last = handoff_task(run)
    return {
        "error": HANDOFF_ERROR,
        "event": "the robot's conversation grew too long — it continues in a fresh conversation that starts from "
                 "research/HANDOFF.md",
        "title": run["title"] + HANDOFF_TITLE,
        "prompt": HANDOFF_PROMPT + task[:6000] + (
            f"\n\nThe last message you were given in the previous conversation:\n\n{last[:2000]}" if last else ""),
        "note": f"# Hand-off from run {run['id']}\n\n{why}, so the supervisor handed the task to a fresh "
                f"conversation. Its last messages:\n\n",
    }


def hand_off(b: dict, run: dict, why: str = "", *, stop: bool = True) -> str | None:
    if ends_here(run):
        if stop and codex_runner.stop_if_active(run["id"], f"conversation too long — {not_resumed(run)}"):
            events.emit("supervisor", f"the “{run['title']}” robot's conversation grew too long — ended: "
                                      f"{not_resumed(run)}", business_id=b["id"], run_id=run["id"])
        return None
    words = handoff_words(run, why or "The conversation grew too long")
    if stop and not codex_runner.stop_if_active(run["id"], words["error"]):
        return None
    msgs = db.q("SELECT text FROM events WHERE run_id=? AND kind='message' ORDER BY id DESC LIMIT ?",
                (run["id"], HANDOFF_NOTE_MESSAGES))
    note = "\n---\n".join(m["text"][:HANDOFF_NOTE_CHARS] for m in reversed(msgs))
    try:
        path = pathlib.Path(b["folder"], HANDOFF_FILE)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(words["note"] + note + "\n")
    except OSError as e:
        events.emit("error", f"{HANDOFF_FILE} could not be written ({e}) — the fresh conversation starts from "
                             "its task alone", business_id=b["id"], run_id=run["id"])
    with db._write_lock:
        if run["kind"] == "main" and main_active(b["id"]):
            return None
        from . import risk_step
        side = risk_step.retry_kw(run, b) if run["kind"] == "main" else {}
        rid = codex_runner.new_run(b["id"], kind=run["kind"], role=run["role"], title=words["title"],
                                   prompt=words["prompt"], stage=b["stage"],
                                   meta={"compacted": True, **(side.get("meta") or {})},
                                   **({"runtime": side["runtime"]} if side.get("runtime") else {}))
    events.emit("supervisor", words["event"], business_id=b["id"], run_id=run["id"])
    return rid


def _stalled_repeatedly(b: dict, run: dict, fix: dict, minutes: int) -> None:
    """The bounded stall retries are spent: the member decides (a question, never a silent park)."""
    from . import senior
    if fix:
        senior.fallback(b, run, "stalled repeatedly")
        return
    why = "the robot stalled repeatedly"
    body = (f"Its run “{run['title']}” went silent for {minutes} minutes again (no output, no progress), after "
            f"{int(safety.setting('max_auto_retries'))} automatic nudges. Retry it, simplify the approach, or pause "
            "the business.")
    options = ["Retry", "Simplify the approach", "Pause"]
    if run["kind"] == "main":
        stuck(b, run, why, STALLED, body, options)
        return
    set_status(b["id"], "needs_user", why)
    ask(b["id"], STALLED, body=body, options=options)


def _nudge_senior(b: dict, run: dict, fix: dict) -> None:
    """A stalled senior fix is nudged on its OWN runtime, within what is left of its cap (it is not the regular robot's conversation to continue); once its cap is spent it ends and the member decides."""
    from . import senior
    spent = float(fix.get("spent_before") or 0) + float(run.get("cost_usd") or 0)
    if fix.get("cap") and spent >= float(fix["cap"]) * 0.95:
        senior.fallback(b, run, "stalled with its budget used up")
        return
    member = {"member": True} if (db.jload(run.get("meta"), {}) or {}).get("member") else {}
    events.emit("supervisor", "the senior fix stalled — nudged on its own model, within what is left of its cap",
                business_id=b["id"], run_id=run["id"])
    codex_runner.new_run(b["id"], kind=run["kind"], role=run["role"], title=run["title"] + " · nudged", prompt=NUDGE,
                         stage=b["stage"], thread_id=run["thread_id"], runtime=run.get("runtime") or "",
                         meta={"senior": {**fix, "spent_before": round(spent, 6)}, "compacted": True, **member})


def _run_collector(b: dict, c: dict) -> None:
    code, out = scheduler_scripts.run_script(b, "collectors", c)
    if code in (0, -2, -3):
        return
    row = db.q1("SELECT failures FROM collectors WHERE id=?", (c["id"],)) or {}
    if int(row.get("failures") or 0) >= 3:
        db.update("collectors", "id", c["id"], {"failures": 0})
        if safety.allow("run", db.business(b["id"]))[0]:
            queue_subtask(b, "data_monitor", f"Repair collector {c['name']}", prompts.action_prompt(
                "refresh_status", None, f"Collector `{c['name']}` (`{c['command']}`) failed 3 times in a row. Last "
                f"output:\n{out[-2500:]}\nRepair it, run it once, and update the status."))


_measuring: set[str] = set()
_measuring_lock = threading.Lock()


def measure_business(bid: str, folder: str) -> None:
    with _measuring_lock:
        if bid in _measuring:
            return
        _measuring.add(bid)
    try:
        prev = db.jload((db.q1("SELECT measured FROM data_status WHERE business_id=?", (bid,)) or {}).get("measured"), {})
        from . import fit_window
        fit_window.follow({**(db.q1("SELECT id, fit_data FROM businesses WHERE id=?", (bid,)) or {"id": bid}),
                           "folder": folder})
        m = p34.measure(folder, window=fit_window.of(bid), bid=bid)
        db.x("INSERT INTO data_status(business_id, measured, measured_at) VALUES(?,?,?) ON CONFLICT(business_id) "
             "DO UPDATE SET measured=excluded.measured, measured_at=excluded.measured_at", (bid, db.jdump(m), time.time()))
        now_m = json.loads(db.jdump(m))
        from . import datastream
        datastream.on_measured({"id": bid, "folder": folder}, now_m)
        from . import profile
        profile.maybe_start(bid, folder)
        from . import goods_check
        goods_check.follow(bid)
        from . import p34_columns
        p34_columns.follow(bid)
        if {k: v for k, v in (prev or {}).items() if k != "measured_at"} != \
                {k: v for k, v in now_m.items() if k != "measured_at"}:
            events.state(bid, "data")
    except Exception as e:
        events.emit("error", f"measuring data failed: {e}", business_id=bid)
    finally:
        with _measuring_lock:
            _measuring.discard(bid)


_measure_turn = threading.Lock()
_measure_waiting: set[str] = set()
MEASURE_TURN_S = 900.0


@contextlib.contextmanager
def measure_turn():
    """One background reader of the businesses' tables at a time across the install: the tick's measurements (measure_in_turn) and the line items' own look (grouping_relax._evaluate, which measures too)."""
    global _measure_turn
    turn = _measure_turn
    while not turn.acquire(timeout=MEASURE_TURN_S):
        with _measuring_lock:
            if _measure_turn is turn:
                _measure_turn = threading.Lock()
            turn = _measure_turn
    try:
        yield
    finally:
        turn.release()


def measure_in_turn(bid: str, folder: str) -> None:
    """measure_business for the tick, in its turn."""
    with _measuring_lock:
        if bid in _measure_waiting:
            return
        _measure_waiting.add(bid)
    try:
        with measure_turn():
            measure_business(bid, folder)
    finally:
        with _measuring_lock:
            _measure_waiting.discard(bid)


def _schedule_tick(b: dict, away: str | None = None) -> None:
    from . import schedule
    try:
        schedule.tick(b, away=away)
    except (llm.BudgetExhausted, llm.Paced):
        raise
    except Exception:
        events.emit("error", "the schedule's clock failed:\n" + traceback.format_exc()[-1500:], business_id=b["id"])


def menu_retry_away(b: dict, now: float | None = None) -> str | None:
    meta = b.get("meta") or {}
    try:
        at = float(meta.get("menu_retry_at") or 0)
    except (TypeError, ValueError):
        return None
    if at <= (time.time() if now is None else now):
        return None
    return (f"menu #{meta.get('menu_retry_seq') or '?'} failed for a temporary reason — menus wait until "
            f"{time.strftime('%a %H:%M UTC', time.gmtime(at))}")


UPSTREAM_AWAY = "the model provider is unavailable — the robot waits to retry"
UPSTREAM_OPERATE = "Operating — the model provider is unavailable; the robot retries by itself"


SCHEME_BACKFILL_CHECK_S = 300


def scheme_backfill(b: dict, hours: float) -> str | None:
    bid = b["id"]
    if b["status"] == "limited" or main_active(bid):
        return None
    if any(r["role"] in ("scheme", "refresh_status") for r in active_runs(bid, ("subtask",))):
        return None
    from . import scheme
    try:
        due = scheme.backfill_due(b, (hours if hours > 0 else 24.0) * 3600)
    except Exception as e:
        events.emit("error", f"the scheme's back-fill could not be checked: {e}", business_id=bid)
        return None
    if not due:
        return None
    rid = queue_subtask(b, scheme.ACTION, scheme.RUN_TITLE, prompts.action_prompt(scheme.ACTION, None, due["line"]),
                        meta={"backfill": due["version"]})
    if rid:
        scheme.mark_asked(b, "backfill", run_id=rid, s=due["state"])
        events.emit("supervisor", f"{scheme.why_line(due['state'])} and no daily data-status run came to ask: one "
                                  f"“{scheme.RUN_TITLE}” robot is queued for this version", business_id=bid, run_id=rid)
    return rid


def _backfill_holds(b: dict, r: dict) -> bool:
    """start_queued: a back-fill robot — the scheme's (scheme_backfill), the instrument's (instrument_backfill) — never works beside its business's main run: it stays queued while one is queued or works."""
    rmeta = db.jload(r.get("meta"), {}) or {}
    if r.get("role") == "costs":
        from . import cost_structure
        return cost_structure.holds_side_run(b, r)
    if r.get("role") == INSTRUMENT_BACKFILL_ROLE and "correction" in rmeta:
        from . import instrument
        return bool(main_active(b["id"]) or instrument._regroup_on(b))
    if r.get("role") in ("exit", *PROCESS_ROLES) and not rmeta.get("member"):
        return bool(main_active(b["id"]))
    if r.get("role") not in ("scheme", INSTRUMENT_BACKFILL_ROLE) or "backfill" not in rmeta:
        return False
    if main_active(b["id"]):
        return True
    return r.get("role") == INSTRUMENT_BACKFILL_ROLE and any(x["role"] == "refresh_status"
                                                             for x in active_runs(b["id"], ("subtask",)))


def _backfill_moot(b: dict, r: dict) -> bool:
    rmeta = db.jload(r.get("meta"), {}) or {}
    if r.get("role") == "costs":
        from . import cost_structure
        return cost_structure.moot_side_run(b, r)
    if r.get("role") == INSTRUMENT_BACKFILL_ROLE and "correction" in rmeta:
        from . import instrument
        c = instrument.correction_of(b)
        mark = rmeta["correction"]
        if c and ((mark is True and c.get("auto")) or
                  (mark is not True and not c.get("auto") and mark == c.get("n"))):
            return False
        if codex_runner.stop_if_active(r["id"], "the instrument correction no longer applies"):
            events.emit("supervisor", f"the “{INSTRUMENT_CORRECTION_TITLE}” robot is not started because the "
                                      "correction no longer applies", business_id=b["id"], run_id=r["id"])
        return True
    if r.get("role") != INSTRUMENT_BACKFILL_ROLE or "backfill" not in rmeta:
        return False
    if prompts.instrument_refresh_line(b):
        return False
    if codex_runner.stop_if_active(r["id"], "an instrument was recorded meanwhile — nothing left to record"):
        events.emit("supervisor", f"the “{INSTRUMENT_BACKFILL_TITLE}” robot is not started: an instrument was "
                                  "recorded meanwhile", business_id=b["id"], run_id=r["id"])
    return True


COSTS_OWED_CHECK_S = 15.0
INSTRUMENT_BACKFILL_ROLE = "instrument"
INSTRUMENT_BACKFILL_TITLE = "Record the instrument"
INSTRUMENT_ASK_EVERY_S = 24 * 3600
INSTRUMENT_ASK_MAX = 3


def instrument_backfill(b: dict, hours: float = 24.0) -> str | None:
    try:
        bid = b["id"]
        meta = b.get("meta") or {}
        now = time.time()
        if b["status"] == "limited" or main_active(bid):
            return None
        if any(r["role"] in ("scheme", "refresh_status", INSTRUMENT_BACKFILL_ROLE)
               for r in active_runs(bid, ("subtask",))):
            return None
        if now - float(meta.get("instrument_asked_at") or 0) < INSTRUMENT_ASK_EVERY_S:
            return None
        if now - float(b.get("last_status_at") or 0) < (hours if hours > 0 else 24.0) * 3600:
            return None
        if not prompts.instrument_refresh_line(b):
            return None
        if db.q1("SELECT 1 FROM tasks t JOIN runs r ON r.id=t.run_id WHERE t.business_id=? AND t.list='question' AND "
                 "t.status='open' AND r.role=? LIMIT 1", (bid, INSTRUMENT_BACKFILL_ROLE)):
            return None
        if int(meta.get("instrument_asks") or 0) >= INSTRUMENT_ASK_MAX:
            if not meta.get("instrument_ask_told"):
                db.merge_meta(bid, instrument_ask_told=now)
                db.notify(bid, "warn", f"“{b['name']}”: no instrument is recorded yet and the robot was asked "
                                       f"{INSTRUMENT_ASK_MAX} times — tell the robot in the command bar to record the "
                                       "one the business runs (nothing is rebuilt), or commit one on the Instrument "
                                       "tab (that rebuilds the market for it).")
            return None
        from . import scheme
        if scheme.backfill_turn_taken(now):
            return None
        rid = queue_subtask(b, INSTRUMENT_BACKFILL_ROLE, INSTRUMENT_BACKFILL_TITLE,
                            prompts.action_prompt(prompts.RECORD_INSTRUMENT, None), meta={"backfill": "instrument"})
        if rid:
            db.merge_meta(bid, instrument_asked_at=now, instrument_asks=int(meta.get("instrument_asks") or 0) + 1)
            events.emit("supervisor", "no instrument is recorded for this business and no run of its own came to ask: "
                                      f"one “{INSTRUMENT_BACKFILL_TITLE}” robot is queued (recording changes nothing "
                                      "else)", business_id=bid, run_id=rid)
        return rid
    except Exception as e:
        events.emit("error", f"the instrument's back-fill could not be checked: {e}", business_id=b.get("id"))
        return None


INSTRUMENT_CORRECTION_TITLE = "Correct the instrument"


def _correction_prompt(bid: str, c: dict) -> str:
    from . import instrument
    return prompts.action_prompt(prompts.correct_instrument(
        c, since=instrument.finding_since(bid, c.get("found"))), None)


def instrument_correction(b: dict) -> str | None:
    try:
        from . import instrument
        bid = b["id"]
        c = instrument.correction_of(b)
        if not c or b["status"] in ("limited", "archived") or instrument._regroup_on(b):
            return None
        if any(r["role"] == INSTRUMENT_BACKFILL_ROLE for r in active_runs(bid, ("subtask",))):
            return None
        if db.q1("SELECT 1 FROM tasks t JOIN runs r ON r.id=t.run_id WHERE t.business_id=? AND t.list='question' AND "
                 "t.status='open' AND r.role=? LIMIT 1", (bid, INSTRUMENT_BACKFILL_ROLE)):
            return None
        if instrument.close_told_correction(b):
            return None
        if int(c.get("runs") or 0) >= INSTRUMENT_ASK_MAX:
            return None
        if time.time() - float(c.get("queued_at") or 0) < INSTRUMENT_ASK_EVERY_S:
            return None
        rid = queue_subtask(b, INSTRUMENT_BACKFILL_ROLE, INSTRUMENT_CORRECTION_TITLE,
                            _correction_prompt(bid, c),
                            meta={"correction": c.get("n") or True})
        if rid:
            db.merge_meta(bid, instrument_correction={**c, "runs": int(c.get("runs") or 0) + 1, "run_id": rid,
                                                      "queued_at": time.time()})
            events.emit("supervisor", "the member chose to change the instrument to match the business: one "
                                      f"“{INSTRUMENT_CORRECTION_TITLE}” robot is queued (nothing is rebuilt)",
                        business_id=bid, run_id=rid)
        return rid
    except Exception as e:
        events.emit("error", f"the instrument's correction could not be queued: {e}", business_id=b.get("id"))
        return None


def _risk_rebuild_owed(b: dict) -> bool:
    if not b.get("risk_brief") or b.get("stage") not in ("assemble", "fit"):
        return False
    try:
        from . import risk_step
        c = risk_step.change_of(b["id"])
        return bool(c and c.get("status") == "waiting" and risk_step.fit_hold(b))
    except Exception:
        return False


def refresh_asks(b: dict) -> tuple[str, str]:
    bid = b["id"]
    from . import scheme
    try:
        extra = scheme.refresh_line(b)
    except Exception as e:
        extra = ""
        events.emit("error", f"the scheme's line could not be made: {e}", business_id=bid)
    from . import descriptions
    try:
        summary_line = descriptions.refresh_line(b)
    except Exception as e:
        summary_line = ""
        events.emit("error", f"the market summary's line could not be made: {e}", business_id=bid)
    try:
        inst_line = "" if any(r["role"] == INSTRUMENT_BACKFILL_ROLE for r in active_runs(bid, ("subtask",))) \
            else prompts.instrument_refresh_line(b)
    except Exception:
        inst_line = ""
    try:
        from . import cost_structure
        costs_line = "" if any(r["role"] == "costs" for r in active_runs(bid, ("subtask",))) \
            else cost_structure.refresh_line(b)
    except Exception:
        costs_line = ""
    return "\n\n".join(x for x in (extra, summary_line, inst_line, costs_line) if x), summary_line


def business_tick(b: dict) -> None:
    if b["status"] == "escalated":
        why = escalation_moot(b)
        if why and release_escalation(b, why):
            b = db.business(b["id"]) or b
            if b["stage"] == "fit":
                _menu_gone_at_fit(b)
                b = db.business(b["id"]) or b
    if b["started"] and b["status"] not in ("running", "archived"):
        _schedule_tick(b)
    from . import ops
    if not ops.work_allowed():
        return
    bid = b["id"]
    if b["status"] in ("paused", "archived", "budget", "resources"):
        return
    if _every(f"prediction-notice:{bid}", 120):
        try:
            from . import predictions
            predictions.sync(b)
        except Exception:
            pass
    b = refresh_fit_submission_hold(b)
    if b.get("instrument") and _every(f"instrument-state:{bid}", INSTRUMENT_STATE_CHECK_S):
        from . import instrument
        instrument.tick(b)
        b = db.business(bid) or b
    if _every(f"competition:{bid}", COMPETITION_CHECK_S):
        from . import competition
        competition.tick(b)
        competition.calibration(b)
    if (b.get("cost_structure") or "") and _every(f"costs-owed:{bid}", COSTS_OWED_CHECK_S):
        from . import cost_structure
        if cost_structure.owed_tick(b):
            return
    if (b.get("risk_brief") or "") and _every(f"risk-owed:{bid}", COSTS_OWED_CHECK_S):
        from . import risk_step
        if risk_step.owed_tick(b):
            return
    from . import business_change
    if business_change.tick(b):
        return
    if b["status"] == "needs_user" and b["stage"] == "assemble":
        from . import regroup
        if regroup.resume_accepted(b):
            return
    from . import datastream
    collecting = not datastream.collecting_stopped(b)
    held = False
    if collecting and b["meta"].get("maint_hold"):
        from . import maintenance
        held = maintenance.holds_collectors(b)
    if collecting and not held:
        from . import data_quota
        held = bool(data_quota.collectors_held())
    for c in scheduler_scripts.due("collectors", bid) if collecting and not held else ():
        threading.Thread(target=_run_collector, args=(b, c), daemon=True).start()
    if _every(f"live-watch:{bid}", 300):
        from . import live_watch
        live_watch.tick(b)
    for m in scheduler_scripts.due("monitors", bid) if collecting else ():
        if m["script"]:
            threading.Thread(target=scheduler_scripts.run_script, args=(b, "monitors", m), daemon=True).start()
        elif m["prompt"]:
            db.update("monitors", "id", m["id"], {"last_at": db.now(), "next_at": db.now() + float(m["every_minutes"]) * 60})
            queue_subtask(b, f"monitor:{m['name']}", f"Monitor · {m['name']}", prompts.action_prompt(m["prompt"], None))
    side_retries_due(b)
    if _every(f"measure:{bid}", 120):
        threading.Thread(target=measure_in_turn, args=(bid, b["folder"]), daemon=True, name=f"measure-{bid}").start()
    from . import applicability
    if _every(f"kept-check:{bid}", applicability.KEPT_TICK_S) and applicability.kept_tick(b):
        return
    if _every(f"kit:{bid}", KIT_REFRESH_S):
        threading.Thread(target=refresh_kit, args=(b,), daemon=True, name=f"kit-{bid}").start()
    if not b["started"]:
        return
    if _every(f"exclusions:{bid}", EXCLUSIONS_EVERY_S):
        from . import menus
        menus.refresh_exclusions(b)
    if time.time() - float(b["meta"].get("telemetry_active_at") or 0) >= ACTIVE_TELEMETRY_EVERY_S:
        telemetry_active(b)
    stage_i = prompts.STAGES.index(b["stage"]) if b["stage"] in prompts.STAGES else 0
    if stage_i >= prompts.STAGES.index("collect"):
        hours = float(b["status_refresh_hours"] or db.get_setting("status_refresh_hours", 24))
        ds = db.q1("SELECT reported_at FROM data_status WHERE business_id=?", (bid,)) or {}
        last = max(ds.get("reported_at") or 0, b["last_status_at"] or 0)
        from . import refresh_check
        over = time.time() - last - hours * 3600
        if hours > 0 and over > 0 and not main_active(bid):
            early = refresh_check.too_early(b, over)
            extra, summary_line = refresh_asks(b) if not early or _every(f"refresh-early:{bid}", 600) else ("", "")
            if extra or not early:
                db.update_business(bid, last_status_at=time.time())
                found = refresh_check.quiet(db.business(bid) or b, asks=bool(extra))
                if found is not None and queue_subtask(
                        b, "refresh_status", "Data status refresh",
                        prompts.action_prompt("refresh_status", None, "\n\n".join(
                            x for x in (extra, refresh_check.told(found)) if x)),
                        meta={"offpeak": True, **({"asks": True} if extra else {}), **({"found": True} if found else {})}) \
                        and summary_line:
                    from . import descriptions
                    descriptions.mark_asked(bid)
        if _every(f"scheme-backfill:{bid}", SCHEME_BACKFILL_CHECK_S):
            scheme_backfill(db.business(bid) or b, hours)
        if _every(f"instrument-backfill:{bid}", SCHEME_BACKFILL_CHECK_S):
            instrument_backfill(db.business(bid) or b, hours)
            if (b.get("meta") or {}).get("instrument_correction"):
                instrument_correction(db.business(bid) or b)
            from . import cost_structure
            cost_structure.backfill(db.business(bid) or b, hours)
            if (b.get("meta") or {}).get("cost_structure_correction"):
                cost_structure.correction_tick(db.business(bid) or b)
    from . import flags
    if b["status"] == "waiting_data":
        if park_waiting(b):
            b = db.business(bid) or b
        if b["stage"] == "collect" and not main_active(bid) and not deciding(bid):
            from . import risk_step
            if risk_step.takes_blocked(b, (b.get("meta") or {}).get("waiting_reason") or "waiting_data"):
                set_status(bid, "running")
                if risk_step.take_blocked(db.business(bid) or b, status_reason_full(b) or b["status_reason"] or "",
                                          (b.get("meta") or {}).get("waiting_reason") or "waiting_data",
                                          waiting=True):
                    return
                set_status(bid, "waiting_data", status_reason_full(b) or b["status_reason"] or "")
        if flags.run_on(b) and not main_active(bid) and not deciding(bid) and \
                (time.time() > retry_due(b) or first_menu_grew(b)) and not _risk_rebuild_owed(b):
            now = time.time()
            if _review_still_pending(b, now):
                return
            from . import watch
            steered = waiting_instruction(b)
            over = INSTRUCTION_WAIT_OVER.format(at=time.strftime("%Y-%m-%d %H:%M UTC", time.gmtime(now)))
            if steered and _before_menus(b):
                db.merge_meta(bid, waiting_since=now, waiting_retry_at=None, waiting_retry_due=None, waiting_retry_how=None)
                set_status(bid, "running")
                if _instruction_goes_on(b, steered, over, waited=True):
                    return
            missed = _missed_first_investigation(b)
            db.merge_meta(bid, waiting_since=now, waiting_retry_at=now, waiting_retry_due=None, waiting_retry_how=None,
                          first_menu_wait=None, first_menu_review=None)
            set_status(bid, "running")
            if missed and _investigate(db.business(bid) or b, "P34 selected nothing in two completed first-menu fits",
                                       f=missed, first=True):
                return
            left = watch.steer_text(steered["prompt"]) if steered else None
            agent = (db.jload(steered["meta"], {}) or {}).get("by") if left and steered["title"] == AGENT_STEER_TITLE else None
            why = _cycle(db.business(bid) or b, INSTRUCTION_LEFT.format(text=left[1]) if left else None, trigger="retry",
                         label=RETRY_LABEL, by=caller.third_person(agent) if agent else None)
            if why:
                events.emit("supervisor", f"the retry with the data collected meanwhile waits — {why}", business_id=bid)
                set_status(bid, "waiting_data", status_reason_full(b) or b["status_reason"] or why)
        return
    if b["status"] == "limited":
        limited_tick(b)
        return
    if b["status"] != "running":
        return
    if _upstream_retry_due(b):
        _schedule_tick(b, away=UPSTREAM_AWAY)
        return
    if b["meta"].get("run_hold") and flags.run_on(b) and not main_active(bid) and not deciding(bid):
        flags.release(bid, who="RUN is on")
        return
    from . import schedule
    away = menu_retry_away(b)
    _schedule_tick(b, away=away)
    if b["stage"] in ("execute", "monitor") and b["cadence"] and not flags.run_on(b) \
            and schedule.effective(b)[1] != "schedule":
        per = scheduler_scripts.parse_every(b["cadence"])
        if per and time.time() >= (b["next_cycle_at"] or 0):
            db.update_business(bid, next_cycle_at=time.time() + per * 60)
    elif b["stage"] in ("execute", "monitor") and b["cadence"] and not away \
            and schedule.effective(b)[1] != "schedule":
        per = scheduler_scripts.parse_every(b["cadence"])
        if per and b["next_cycle_at"] is None:
            db.update_business(bid, next_cycle_at=time.time() + per * 60)
        elif per and time.time() >= (b["next_cycle_at"] or 0) and not main_active(bid):
            why = cycle_refusal(b)
            if why:
                if _every(f"cadence-wait:{bid}", 600):
                    events.emit("supervisor", f"cadence {b['cadence']}: the next menu waits — {why}", business_id=bid)
            else:
                db.update_business(bid, next_cycle_at=time.time() + per * 60)
                skip = assembly_skip(b)
                probe = None
                from . import menus as _menus
                if skip and skip.get("kind") != "no_data" and _menus.probe_due(db.business(bid) or b):
                    probe, skip = skip, None
                if skip:
                    skipped_assembly(db.business(bid) or b, skip, f"the cadence's menu (every {b['cadence']})")
                    events.emit("supervisor", f"cadence {b['cadence']}: the next menu is skipped, no robot run — "
                                              f"{skip['why']}", business_id=bid)
                else:
                    events.emit("supervisor", f"cadence {b['cadence']}: starting the next cycle (RUN is on)"
                                + (f" — {_menus.PROBE_WORDS}" if probe else ""), business_id=bid)
                    start_cycle(b, trigger="cadence", label=f"Every {b['cadence']}",
                                **({"probe": probe["why"]} if probe else {}))
    if main_active(bid):
        return
    last = last_main(bid)
    from . import p34_context
    if p34_context.model_wait(b):
        model_wait_tick(b)
        b = db.business(bid) or b
    if b["stage"] == "fit":
        if flags.run_on(b) and not _menu_gone_at_fit(b) and fit_due(b):
            submit_fit_background(b)
        elif flags.run_on(b) and not main_active(bid) and not deciding(bid) \
                and not any(r.get("role") == "diagnosis" for r in active_runs(bid, ("subtask",))) \
                and _every(f"costs-fit:{bid}", COSTS_HOLD_RECHECK_S):
            _costs_step_back(b) or _risk_step_back(b)
    elif last is None:
        start_stage(b)
    elif b["stage"] == "execute":
        if _committed_this_cycle(b):
            set_stage(bid, "monitor", "trade committed")
            idle(db.business(bid) or b, "trade committed")
    n = int(b["meta"].get("main_runs", 0))
    every = int(db.get_setting("memory_every_runs", 8))
    if n and n % every == 0 and b["meta"].get("memory_at_runs") != n:
        db.merge_meta(bid, memory_at_runs=n)
        queue_subtask(b, "memory", "Memory & skills", prompts.action_prompt("memory", None),
                      meta={"offpeak": True})


def _committed_this_cycle(b: dict) -> bool:
    from . import menus, test_trades
    m = _cycle_menu(b)
    marks = ",".join("?" for _ in menus.PLACED)
    return bool(db.q1(f"SELECT 1 FROM trades WHERE business_id=? AND status IN ({marks}) AND (COALESCE(committed_at, "
                      f"created_at)>=? OR (menu_id IS NOT NULL AND menu_id=?)) AND {test_trades.not_test_sql()} LIMIT 1",
                      (b["id"], *menus.PLACED, stage_entered_at(b), (m or {}).get("id"))))


def start_cycle(b: dict, steer: str | None = None, *, trigger: str = "cycle", label: str = "",
                by: str | None = None, probe: str | None = None) -> str | None:
    """A new cycle: a new opportunity menu is assembled."""
    b = db.business(b["id"]) or b
    why = cycle_refusal(b)
    if why:
        return why
    return _cycle(b, steer, trigger=trigger, label=label, by=by, probe=probe)


def _cycle(b: dict, steer: str | None, *, trigger: str, label: str, by: str | None = None,
           probe: str | None = None) -> str | None:
    from . import flags, menus
    bid = b["id"]
    off = flags.run_refusal(db.business(bid) or b)
    if off:
        return off
    lock = _fit_lock(bid)
    if not lock.acquire(blocking=False):
        return "a P34 fit is being submitted — the new menu waits for it"
    try:
        m = menus.open(b, trigger, label)
    except menus.MenuRefused as e:
        return str(e)
    finally:
        lock.release()
    if probe:
        menus.mark_probe(b, m, probe)
        rec = b["meta"].get("assembly_skip") if isinstance(b["meta"].get("assembly_skip"), dict) else None
        if rec:
            db.merge_meta(bid, assembly_skip={**rec, "probe_menu": m["id"]})
    elif b["meta"].get("assembly_skip"):
        db.merge_meta(bid, assembly_skip=None)
    set_stage(bid, "assemble", label or "new cycle")
    b = db.business(bid) or b
    thread, ctx = None, {}
    if menus.operating(b):
        prompt = _cycle_prompt(b) + prompts._steer(steer, by)
        thread = _cycle_thread(b)
        title = f"Menu #{m['seq']}"
    else:
        ctx = stage_context(b, steer, by)
        prompt, title = prompts.stage_prompt("assemble", b, ctx), f"Menu #{m['seq']} · first menu"
    if trigger == "retry":
        prompt += prompts.retry_reason_note(b["meta"].get("waiting_first"), b["meta"].get("waiting_reason"))
    rid, created = _queue_main(b, prompt, title=title, thread=thread)
    if not created:
        menus.move(m["id"], ("assembling",), "superseded", note="a robot run was already active")
        return "a robot run was already active"
    if ctx.get("kit_changed"):
        db.merge_meta(bid, kit_changed=None)
    events.emit("supervisor", f"menu #{m['seq']}: the robot assembles it"
                + (" (continuing its last assembly conversation)" if thread else ""), business_id=bid, run_id=rid)
    return None


def _cycle_prompt(b: dict) -> str:
    from . import menus
    make = getattr(prompts, "cycle_prompt", None)
    if callable(make):
        try:
            from . import applicability, label_issues
            try:
                issues = label_issues.cycle_line(b)
            except Exception as e:
                events.emit("error", f"the open labelling items could not be added to the menu's prompt: {e}",
                            business_id=b["id"])
                issues = ""
            return make(menus.stage_context(b)) + applicability.cycle_line(b) + issues
        except Exception as e:
            events.emit("error", f"the new menu's prompt could not be made: {e}", business_id=b["id"])
    return getattr(prompts, "CYCLE_PROMPT", None) or (
        "A new menu: rebuild `data/current_menu.*` from fresh data (`hcb menu show` for the menu, its folder and "
        "instructions), `hcb p34 validate` until ok, `hcb menu ready`, then `hcb done --summary \"…\"`.")


def _cycle_thread(b: dict) -> str | None:
    from . import runtimes
    prev = db.q1("SELECT * FROM runs WHERE business_id=? AND kind='main' AND stage='assemble' AND thread_id IS NOT NULL "
                 "ORDER BY created_at DESC LIMIT 1", (b["id"],))
    if not prev or prev["status"] != "done" or not prev["ended_at"]:
        return None
    if time.time() - float(prev["ended_at"]) > CYCLE_THREAD_HOURS * 3600:
        return None
    size = int(prev.get("context_tokens") or 0)
    if size > 0:
        if size >= codex_runner.compact_tokens() * CYCLE_THREAD_CONTEXT_SHARE:
            return None
    else:
        soft = int(db.get_setting("run_token_soft_limit", RUN_TOKEN_SOFT_LIMIT) or RUN_TOKEN_SOFT_LIMIT)
        if int(prev["tokens_in"] or 0) >= soft * CYCLE_THREAD_TOKEN_SHARE:
            return None
    meta = db.jload(prev.get("meta"), {}) or {}
    if meta.get("compacted") or meta.get("senior") or meta.get("risk_step"):
        return None
    marks = " OR ".join("title LIKE ?" for _ in ("nudged", *HANDOFF_TITLES))
    if db.q1(f"SELECT 1 FROM runs WHERE thread_id=? AND ({marks}) LIMIT 1",
             (prev["thread_id"], "% · nudged", *(f"%{t}" for t in HANDOFF_TITLES))):
        return None
    from . import cost_structure
    if (b.get("meta") or {}).get("costs_fresh_thread") == prev["thread_id"] or \
            cost_structure.stale_thread(b, prev["thread_id"]):
        return None
    if b.get("risk_brief"):
        from . import risk_step
        if (b.get("meta") or {}).get("risk_fresh_thread") == prev["thread_id"] or \
                risk_step.stale_thread(b, prev["thread_id"]):
            return None
    owner = runtimes.thread_owner(prev["thread_id"]) or prev.get("runtime") or "hyperc"
    return prev["thread_id"] if owner == runtimes.effective(b) else None


_STATUS_REFUSALS = {"paused": "the business is paused — resume it first", "archived": "the business is archived",
                    "budget": "every robot waits for the token budget", "resources": "the machine is out of resources",
                    "needs_user": "the business waits for your answer to its question",
                    "waiting_data": "the business waits for usable data", "limited": "the business is at its daily limit",
                    "escalated": "the business waits for the HyperC team"}


def status_refusal(b: dict) -> str:
    st = b.get("status") or ""
    held = safety.fit_cap_held(b.get("status_reason")) if st == "limited" else ""
    return f"the business waits for {held}" if held else _STATUS_REFUSALS.get(st, f"the business is {st}")


DECIDING_REFUSAL = "the supervisor is deciding what follows the robot's last run"
JUST_ENDED_REFUSAL = "the robot's last run just ended — the supervisor decides what follows first"


class FitRefusal(str):
    fit_id: str = ""

    def __new__(cls, text: str, fit_id: str) -> "FitRefusal":
        s = super().__new__(cls, text)
        s.fit_id = fit_id
        return s


class RunRefusal(str):
    run_id: str = ""
    title: str = ""

    def __new__(cls, text: str, run_id: str, title: str) -> "RunRefusal":
        s = super().__new__(cls, text)
        s.run_id, s.title = run_id, title
        return s


def cycle_refusal(b: dict) -> str | None:
    from . import menus
    from . import flags
    b = db.business(b["id"]) or b
    bid = b["id"]
    if b["status"] != "archived":
        off = flags.run_refusal(b)
        if off:
            return off
    if not b.get("started"):
        return "the business has not been started"
    if b["status"] != "running":
        return status_refusal(b)
    if b["stage"] in menus.SETUP_STAGES:
        return (f"the business is at “{prompts.STAGE_TITLES.get(b['stage'], b['stage'])}” — the first menu is "
                "assembled once data collection is done")
    if deciding(bid):
        return DECIDING_REFUSAL
    active = main_active(bid)
    if active:
        text = f"a robot run is active (“{active['title']}”)"
        if b["stage"] == "monitor" and active.get("stage") == "monitor":
            return RunRefusal(text, active["id"], active.get("title") or "")
        if b["stage"] == "execute" and active.get("stage") == "execute":
            return RunRefusal(text, active["id"], active.get("title") or "")
        return text
    if _fit_lock(bid).locked():
        return "a P34 fit is being submitted — the new menu waits for it"
    last = last_main(bid)
    if last and last.get("ended_at") and time.time() - float(last["ended_at"]) < CYCLE_JUST_ENDED_S:
        return JUST_ENDED_REFUSAL
    f = latest_fit(bid, with_result=False)
    if holds_business(f):
        return FitRefusal(menus.kept_refusal(b, f) or f"a P34 fit is still running (fit {f['id']})", f["id"])
    if b["stage"] in ("assemble", "fit"):
        m = menus.current(bid)
        what = f"menu #{m['seq']}" if m else "the current menu"
        return f"{what} is still being assembled" if b["stage"] == "assemble" else f"{what} waits for its P34 fit"
    return None


def cycle_waits(b: dict) -> bool:
    """cycle_refusal's reason clears within seconds: the supervisor is deciding on the last run, or that run ended moments ago (CYCLE_JUST_ENDED_S) and no other robot run holds the business."""
    bid = b["id"]
    if deciding(bid):
        return True
    if main_active(bid):
        return False
    last = last_main(bid)
    return bool(last and last.get("ended_at") and time.time() - float(last["ended_at"]) < CYCLE_JUST_ENDED_S)


def cycle_retry_s(b: dict, refusal: str | None) -> int | None:
    if refusal == DECIDING_REFUSAL:
        return CYCLE_DECIDING_RETRY_S
    if refusal == JUST_ENDED_REFUSAL:
        last = last_main(b["id"])
        left = CYCLE_JUST_ENDED_S - (time.time() - float((last or {}).get("ended_at") or 0))
        return max(1, int(left) + 1)
    return None


def idle(b: dict, why: str) -> None:
    from . import menus, schedule
    bid = b["id"]
    db.merge_meta(bid, idle_since=time.time())
    b = db.business(bid) or b
    try:
        nxt = schedule.next_label(b)
    except Exception:
        nxt = None
    from . import flags
    off = flags.run_refusal(b)
    events.emit("supervisor", ("Operating — RUN is off: no new menus until it is switched on" if off else
                               f"Operating — waiting for the next menu ({(nxt or {}).get('label') or 'nothing scheduled'})")
                + (f" — {why[:200]}" if why else ""), business_id=bid)
    events.state(bid, "business")
    if nxt is None and menus.operating(b) and not off:
        try:
            schedule.ask_next_cycle(b)
        except Exception as e:
            events.emit("error", f"asking when the next menu runs failed: {e}", business_id=bid)



def maybe_housekeep() -> dict | None:
    now = time.time()
    last = float(db.get_setting("housekeeping_at", 0) or 0)
    if cleanup_clock.waiting("housekeeping_clock", now):
        return None
    if not cleanup_clock.retry_due("housekeeping_clock", now) and now - last < HOUSEKEEPING_EVERY_S:
        return None
    if _housekeep_lock.locked():
        return None
    cleanup_clock.start("housekeeping_clock", now)
    try:
        from . import statelog
        statelog.prune()
    except Exception:
        pass
    try:
        out = housekeeping()
    except Exception as e:
        cleanup_clock.finish("housekeeping_clock", f"{type(e).__name__}: {e}")
        events.emit("error", "housekeeping failed:\n" + traceback.format_exc()[-1500:])
        return None
    stuck = out.get("trash_stuck") or []
    from . import maintenance
    cleanup_clock.finish("housekeeping_clock", maintenance.stuck_error(stuck) if stuck else "")
    if not stuck:
        db.set_setting("housekeeping_at", time.time())
    counts = {k: v for k, v in out.items() if k not in ("bytes", "trash_stuck")}
    if any(counts.values()):
        events.emit("system", "housekeeping: " + ", ".join(f"{k} {v}" for k, v in counts.items() if v)
                    + (f" — {out['bytes'] / 1e6:.1f} MB freed" if out.get("bytes") else ""))
    return out


def _inside(path: pathlib.Path, root: pathlib.Path) -> bool:
    try:
        return path.resolve().is_relative_to(root.resolve())
    except OSError:
        return False


def _remove(path: pathlib.Path) -> bool:
    try:
        if path.is_symlink() or not path.is_dir():
            path.unlink(missing_ok=True)
        else:
            shutil.rmtree(path)
        return True
    except OSError:
        return False


def _resumable_threads() -> set[str]:
    rows = db.q("SELECT thread_id FROM runs WHERE thread_id IS NOT NULL AND status IN ('queued','running')")
    rows += db.q("SELECT r.thread_id FROM runs r WHERE r.kind='main' AND r.thread_id IS NOT NULL AND r.created_at="
                 "(SELECT MAX(created_at) FROM runs WHERE business_id=r.business_id AND kind='main')")
    rows += db.q("SELECT r.thread_id FROM runs r WHERE r.kind='main' AND r.stage='assemble' AND r.thread_id IS NOT NULL "
                 "AND r.created_at=(SELECT MAX(created_at) FROM runs WHERE business_id=r.business_id AND kind='main' "
                 "AND stage='assemble' AND thread_id IS NOT NULL)")
    return {r["thread_id"] for r in rows if r["thread_id"]}


def _du(path: pathlib.Path, cap: int = 500_000) -> int:
    """Bytes under `path` (symlinks are not followed; counting stops after `cap` entries)."""
    total, n, stack = 0, 0, [path]
    while stack and n < cap:
        p = stack.pop()
        n += 1
        try:
            if p.is_symlink() or not p.is_dir():
                total += p.lstat().st_size
            else:
                stack.extend(p.iterdir())
        except OSError:
            pass
    return total


_housekeep_lock = threading.Lock()


def housekeeping(now: float | None = None, *, dry: bool = False, sizes: dict | None = None) -> dict:
    """Bound what the app keeps on disk and in the DB."""
    with _housekeep_lock:
        return _housekeeping(now or time.time(), dry, {} if sizes is None else sizes)


def _housekeeping(now: float, dry: bool, sizes: dict) -> dict:
    day = 86400
    out = {"events": 0, "screenshots": 0, "rollouts": 0, "trash": 0, "usage": 0,
           "runs_closed": 0, "logs": 0, "notifications": 0, "browser_profiles": 0, "scratch": 0, "p34_requests": 0}
    touched: set[str] = set()

    def gone(kind: str, nbytes: int = 0, bid: str | None = None) -> None:
        out[kind] += 1
        sizes[kind] = sizes.get(kind, 0) + nbytes
        if bid:
            touched.add(bid)

    def size(p: pathlib.Path) -> int:
        try:
            return p.stat().st_size
        except OSError:
            return 0

    from . import disk_space
    trash_dev = disk_space._dev(config.TRASH_DIR)
    freed = 0

    def held(p: pathlib.Path) -> int:
        try:
            st = p.lstat()
        except OSError:
            return 0
        return (getattr(st, "st_blocks", 0) * 512 or st.st_size) if st.st_dev == trash_dev else 0

    cut = now - EVENTS_KEEP_DAYS * day
    keep = ",".join("?" for _ in EVENTS_KEEP_KINDS)
    old = f"SELECT id FROM events WHERE ts<? AND kind NOT IN ({keep})"
    if dry:
        out["events"] = db.connect().execute(f"SELECT COUNT(*) FROM ({old})", (cut, *EVENTS_KEEP_KINDS)).fetchone()[0]
    while not dry:
        n = db.connect().execute(f"SELECT COUNT(*) FROM ({old} LIMIT 5000)", (cut, *EVENTS_KEEP_KINDS)).fetchone()[0]
        if not n:
            break
        db.x(f"DELETE FROM events WHERE id IN ({old} LIMIT 5000)", (cut, *EVENTS_KEEP_KINDS))
        out["events"] += n

    cut = now - SCREENSHOTS_KEEP_DAYS * day
    counted: set[str] = set()
    proof = set()
    for x in db.q("SELECT json_extract(meta, '$.paid.shot') s FROM trades WHERE json_valid(meta) AND "
                  "json_extract(meta, '$.paid.shot') IS NOT NULL"):
        try:
            proof.add(int(x["s"]))
        except (TypeError, ValueError):
            pass
    for r in db.q("SELECT id, path, business_id FROM screenshots WHERE ts<?", (cut,)):
        p = pathlib.Path(r["path"] or "")
        if int(r["id"]) in proof:
            if r["path"]:
                counted.add(str(p.resolve()))
            continue
        n = 0
        if r["path"] and _inside(p, config.SHOTS_DIR):
            n, key = size(p), str(p.resolve())
            h = 0 if key in counted else held(p)
            counted.add(key)
            if not dry:
                p.unlink(missing_ok=True)
            freed += h
        if not dry:
            db.x("DELETE FROM screenshots WHERE id=?", (r["id"],))
        gone("screenshots", n, r["business_id"] if n else None)
    if config.SHOTS_DIR.is_dir():
        for p in config.SHOTS_DIR.iterdir():
            try:
                if p.is_file() and p.stat().st_mtime < cut and str(p.resolve()) not in counted:
                    n, h = size(p), held(p)
                    if not dry:
                        p.unlink(missing_ok=True)
                    freed += h
                    gone("screenshots", n, p.name.rsplit("-", 1)[0])
            except OSError:
                pass

    cut = now - ROLLOUTS_KEEP_DAYS * day
    roots = [(config.CODEX_HOME / "sessions", "rollout-*.jsonl")]
    agents_dir = config.HOME / "agents"
    if agents_dir.is_dir():
        roots += [(d / "sessions", "rollout-*.jsonl") for d in sorted(agents_dir.iterdir()) if (d / "sessions").is_dir()]
        roots += [(d, "*.jsonl") for d in sorted(agents_dir.glob("*/config/projects")) if d.is_dir()]
    dsh_root = agents_dir / "dsh"
    live = _resumable_threads() if dsh_root.is_dir() or any(r.is_dir() for r, _ in roots) else set()
    if dsh_root.is_dir():
        from . import dsh_runner
        for p in dsh_runner.expired_files(dsh_root, cut, live):
            try:
                n, h = size(p), held(p)
                if not dry:
                    p.unlink(missing_ok=True)
                freed += h
                gone("rollouts", n)
            except OSError:
                pass
    for sessions, pattern in roots:
        if not sessions.is_dir():
            continue
        for p in sessions.rglob(pattern):
            try:
                if p.is_file() and p.stat().st_mtime < cut and not any(p.name.endswith(f"{t}.jsonl") for t in live):
                    n, h = size(p), held(p)
                    if not dry:
                        p.unlink(missing_ok=True)
                    freed += h
                    gone("rollouts", n)
            except OSError:
                pass
        for d in sorted((d for d in sessions.rglob("*") if d.is_dir()), key=lambda d: len(d.parts), reverse=True):
            try:
                if not dry and d.stat().st_mtime < now - 3600:
                    d.rmdir()
            except OSError:
                pass
    from . import llm_journal
    llm_journal.prune(now, dry, gone)

    from . import p34_request
    try:
        pruned = p34_request.prune(now, dry, gone)
        if trash_dev is not None and disk_space._dev(p34_request.root()) == trash_dev:
            freed += int(pruned.get("bytes") or 0)
    except Exception as e:
        events.emit("error", f"housekeeping could not prune the kept P34 requests: {type(e).__name__}: {e}")

    from . import maintenance
    trash_before = sizes.get("trash", 0)
    stuck = maintenance.purge_trash(now, dry, gone)
    if not dry:
        freed += sizes.get("trash", 0) - trash_before
    stuck += maintenance.purge_trash_space(now, dry, gone, already_freed=freed)

    out["usage"] = db.connect().execute("SELECT COUNT(*) FROM usage WHERE ts<?", (now - USAGE_KEEP_DAYS * day,)).fetchone()[0]
    if out["usage"] and not dry:
        db.x("DELETE FROM usage WHERE ts<?", (now - USAGE_KEEP_DAYS * day,))

    where = ("closed=0 AND kind!='scheduler' AND status NOT IN ('queued','running') "
             "AND COALESCE(ended_at, started_at, created_at)<?")
    cut = now - RUNS_CLOSE_AFTER_HOURS * 3600
    out["runs_closed"] = db.q1(f"SELECT COUNT(*) n FROM runs WHERE {where}", (cut,))["n"]
    if out["runs_closed"] and not dry:
        db.x(f"UPDATE runs SET closed=1 WHERE {where}", (cut,))
        events.state(None, "runs")

    cut = now - LOGS_KEEP_DAYS * day
    if config.LOG_DIR.is_dir():
        running = {r["id"] for r in db.q("SELECT id FROM runs WHERE status IN ('queued','running')")}
        logged: list[str] = []
        for p in config.LOG_DIR.glob("*.stderr.log"):
            try:
                st = p.lstat()
                if st.st_mtime < cut and p.name[: -len(".stderr.log")] not in running:
                    if not dry:
                        p.unlink(missing_ok=True)
                    gone("logs", st.st_size)
                    logged.append(p.name[: -len(".stderr.log")])
            except OSError:
                pass
        for i in range(0, len(logged), 500):
            part = logged[i:i + 500]
            touched.update(r["business_id"] for r in db.q(
                f"SELECT DISTINCT business_id FROM runs WHERE id IN ({','.join('?' * len(part))})", part)
                if r["business_id"])

    where = "ts<? AND (read=1 OR ts<?)"
    args = (now - NOTIFICATIONS_KEEP_DAYS * day, now - NOTIFICATIONS_UNREAD_KEEP_DAYS * day)
    out["notifications"] = db.q1(f"SELECT COUNT(*) n FROM notifications WHERE {where}", args)["n"]
    if out["notifications"] and not dry:
        db.x(f"DELETE FROM notifications WHERE {where}", args)

    profiles = config.HOME / "browser"
    if profiles.is_dir() and not profiles.is_symlink():
        known = {b["id"] for b in db.q("SELECT id FROM businesses")} | {"_global"}
        folders = [pathlib.Path(b["folder"]) for b in db.q("SELECT folder FROM businesses")]
        for p in profiles.iterdir():
            try:
                st = p.lstat()
            except OSError:
                continue
            if p.name in known or st.st_mtime > now - BROWSER_ORPHAN_GRACE_S \
                    or (not p.is_symlink() and any(_inside(f, p) for f in folders)):
                continue
            n = _du(p)
            if not dry and not p.is_symlink() and p.is_dir():
                from . import cloud_browser
                try:
                    cloud_browser.forget(p.name)
                except Exception as e:
                    print(f"[housekeeping] cloud browser of {p.name} not forgotten: {type(e).__name__}", flush=True)
            if dry or _remove(p):
                gone("browser_profiles", n)

    _prune_scratch(now, dry, gone)

    if touched and not dry:
        from . import footprint
        try:
            footprint.refresh_archived(touched)
        except Exception as e:
            events.emit("error", f"re-measuring the archived businesses after housekeeping failed: {e}")

    out["bytes"] = int(sum(sizes.get(k, 0) for k in out))
    if stuck:
        out["trash_stuck"] = stuck
    return out


def _prune_scratch(now: float, dry: bool, gone) -> None:
    from . import ram
    cut = now - ram.SCRATCH_KEEP_DAYS * 86400
    root = pathlib.Path(ram.scratch_root())
    if root.is_symlink() or not root.is_dir():
        return
    known = {r["id"] for r in db.q("SELECT id FROM businesses")}
    for d in sorted(root.iterdir()):
        try:
            if d.is_symlink() or not d.is_dir():
                continue
        except OSError:
            continue
        orphan = d.name not in known
        emptied: set[str] = set()
        for here, dirs, files in os.walk(d, topdown=False, followlinks=False):
            for name in files + [x for x in dirs if os.path.islink(os.path.join(here, x))]:
                f = os.path.join(here, name)
                try:
                    st = os.lstat(f)
                    if orphan or ram.changed_at(st) < cut:
                        if not dry:
                            os.unlink(f)
                            emptied.add(here)
                        gone("scratch", getattr(st, "st_blocks", 0) * 512 or st.st_size, None if orphan else d.name)
                except OSError:
                    pass
            for name in dirs:
                sub = os.path.join(here, name)
                try:
                    if not dry and not os.path.islink(sub) and (orphan or sub in emptied
                                                                or ram.changed_at(os.lstat(sub)) < cut):
                        os.rmdir(sub)
                        emptied.add(here)
                except OSError:
                    pass
        if orphan and not dry:
            try:
                d.rmdir()
            except OSError:
                pass


def ram_repair(r: dict) -> bool:
    return r.get("role") == "data_monitor" and (bool((db.jload(r.get("meta"), {}) or {}).get("ram_repair"))
                                               or str(r.get("title") or "").startswith("Make collector "))


def queue_rank(r: dict, aged: bool = False) -> int:
    if (r.get("role") or "") == "estimator":
        return 4
    if ui_slot.reason(r):
        return -2
    if trade_step(r):
        return -1
    if r["kind"] == "main" or aged or business_repair.due(r):
        return 0
    if r.get("role") in ("diagnosis", "senior_review") and not _auto_outcome_review(r):
        return 1
    return 3 if ram_repair(r) else 2


WAS_WORKING = "was_working"


PAUSED_AT_WORK = "paused_at_work"


def kept_place(r: dict) -> dict:
    """The meta with which the resume of run `r`, stopped by a pause, goes on before the line (queue_first): `r` was at work, or a second pause met it while it still waited with that mark."""
    meta = r.get("meta") if isinstance(r.get("meta"), dict) else db.jload(r.get("meta"), {}) or {}
    if not r.get("started_at"):
        return {k: meta[k] for k in (WAS_WORKING, PAUSED_AT_WORK) if k in meta}
    n = int(meta.get(PAUSED_AT_WORK) or 0) + 1
    return {PAUSED_AT_WORK: n, **({WAS_WORKING: True} if n <= APP_STOP_FREE_RESUMES else {})}


def queue_first(r: dict) -> bool:
    """Whether queued run `r` goes on with work the app's own stop cut short (WAS_WORKING)."""
    meta = r.get("meta") if isinstance(r.get("meta"), dict) else db.jload(r.get("meta"), {})
    return bool(isinstance(meta, dict) and meta.get(WAS_WORKING))


QUEUE_AGE_KEY = "queue_age_s"
QUEUE_AGE_S_DEFAULT = 30 * 60
QUEUE_AGED_KEEP = 1


def queue_age_s() -> float:
    row = db.q1("SELECT value FROM settings WHERE key=?", (QUEUE_AGE_KEY,))
    if row is not None:
        try:
            return max(0.0, float(db.jload(row["value"], None)))
        except (TypeError, ValueError):
            pass
    return float(QUEUE_AGE_S_DEFAULT)


def queue_aged(r: dict, now: float, age_s: float, rank: int | None = None) -> bool:
    if age_s <= 0 or r.get("kind") == "main" or (r.get("role") or "") == "estimator":
        return False
    if (queue_rank(r) if rank is None else rank) <= 0:
        return False
    try:
        if not queue_first(r) and (not r.get("created_at") or now - float(r["created_at"]) < age_s):
            return False
    except (TypeError, ValueError):
        return False
    if r.get("business_id") and not db.q1("SELECT 1 FROM businesses WHERE id=?", (r["business_id"],)):
        return False
    from . import maintenance
    if r.get("role") == maintenance.ROLE_JOB and r.get("business_id") and db.q1(
            "SELECT 1 FROM runs WHERE business_id=? AND kind='main' AND status='queued' LIMIT 1", (r["business_id"],)):
        return False
    return True


def _auto_outcome_review(r: dict) -> bool:
    from . import senior
    try:
        return senior.auto_outcome_review(r)
    except Exception:
        return False


SIDE_ESTIMATES = ("projection", "estimator")
SIDE_ESTIMATES = (*SIDE_ESTIMATES, "label_revision")


def _side(r: dict) -> bool:
    return (r.get("role") or "") in SIDE_ESTIMATES or _auto_outcome_review(r)


def _review_short(r: dict) -> bool:
    if not _auto_outcome_review(r):
        return False
    from . import senior
    try:
        why = senior.held_review({**r, "status": "queued"})
    except Exception:
        return False
    if why:
        _say_held(r, why)
    return bool(why)


def _say_held(r: dict, why: str) -> None:
    """One console line a held review (the first time start_queued keeps it queued for the senior limit): why it waits, and that it holds nothing — the member's own review replaces it (senior.held_review)."""
    try:
        if codex_runner.claim("UPDATE runs SET meta=json_set(CASE WHEN json_valid(meta) THEN meta ELSE '{}' END, "
                              "'$.held_said', ?) WHERE id=? AND status='queued' AND "
                              "json_extract(CASE WHEN json_valid(meta) THEN meta ELSE '{}' END, '$.held_said') IS NULL",
                              (time.time(), r["id"])):
            events.emit("supervisor", f"the automatic senior review of the outcomes waits: {why}. It holds nothing "
                                      "meanwhile — a senior review you start replaces it", business_id=r["business_id"],
                        run_id=r["id"])
    except Exception:
        pass


def _side_running() -> bool:
    if db.q1(f"SELECT 1 FROM runs WHERE status='running' AND role IN ({','.join('?' * len(SIDE_ESTIMATES))}) LIMIT 1",
             SIDE_ESTIMATES):
        return True
    return any(_auto_outcome_review(r) for r in db.q("SELECT role, meta FROM runs WHERE status='running' AND "
                                                       "kind='subtask' AND role='senior_review'"))


def _run_words(r: dict | None) -> str:
    if not r:
        return "another one"
    b = db.business(r["business_id"]) if r.get("business_id") else None
    return f"“{str(r.get('title') or r.get('role') or 'a robot')[:80]}”" + (f" ({b['name'][:60]})" if b else "")


def queue_waits(r: dict, b: dict | None) -> str:
    from . import review_queue
    if why := business_repair.wait(r) or review_queue.wait(r):
        return why
    if ram_repair(r):
        rep = next((x for x in db.q("SELECT * FROM runs WHERE status='running' AND kind='subtask' AND id!=?",
                                    (r["id"],)) if ram_repair(x)), None)
        if rep:
            return f"one collector is made lighter at a time — {_run_words(rep)} works"
    if _side(r):
        other = db.q1(f"SELECT * FROM runs WHERE status='running' AND id!=? AND role IN "
                      f"({','.join('?' * len(SIDE_ESTIMATES))}) ORDER BY started_at LIMIT 1",
                      (r["id"], *SIDE_ESTIMATES))
        if other is None:
            other = next((x for x in db.q("SELECT * FROM runs WHERE status='running' AND kind='subtask' AND "
                                          "role='senior_review' AND id!=?", (r["id"],)) if _auto_outcome_review(x)),
                         None)
        if other is not None:
            return ("the side estimates (projection, estimator, outcome revision, automatic outcome review) take one "
                    f"turn at a time on this machine — {_run_words(other)} works")
        if _auto_outcome_review(r):
            from . import senior
            try:
                why = senior.held_review({**r, "status": "queued"})
            except Exception:
                why = None
            if why:
                return f"the automatic senior review of the outcomes waits: {why}"
    if r["kind"] == "main" and r.get("business_id"):
        main = db.q1("SELECT * FROM runs WHERE business_id=? AND kind='main' AND status='running' AND id!=? LIMIT 1",
                     (r["business_id"], r["id"]))
        if main:
            return f"one main run per business — {_run_words(main)} works"
    if b:
        try:
            if _backfill_holds(b, r):
                if r.get("role") == INSTRUMENT_BACKFILL_ROLE and "correction" in db.jload(r.get("meta"), {}):
                    from . import instrument
                    if instrument._regroup_on(b):
                        return "the instrument correction waits for the grouping rebuild to finish"
                return "it never works beside its business's main run or data-status robot — it starts after them"
        except Exception:
            pass
    return ""


def _maint_holds(b: dict, r: dict) -> bool:
    if r["kind"] == "main" and not (b.get("meta") or {}).get("maint_hold"):
        return False
    from . import maintenance
    if r["kind"] == "main":
        return maintenance.holds_collectors(b)
    if r.get("role") == maintenance.ROLE_JOB:
        return bool(maintenance.job_wait(b, run_id=r["id"], queued_main=False))
    return False


def _merge_holds(b: dict, r: dict) -> bool:
    if r["kind"] != "main" and r.get("role") != "market_merge":
        return False
    from . import market_updates
    return market_updates.holds(b, r)


QUEUE_HOLD = "robot_queue_hold"
QUEUE_SAY_S = 120
QUEUE_END_S = 60
QUEUE_KIND_S = 60
QUEUE_WORDS_S = 600
QUEUE_MEMORY = ("host_hold", "short", "stall", "legacy", "unready", "pressure", "room")
QUEUE_AUTO = (*QUEUE_MEMORY, "slots", "offpeak")
QUEUE_WORDS = {
    "said": "robot runs wait to start: {why}",
    "ends": "the memory hold on robot runs is over after {dur} — queued runs start in turn",
    "slots": "all {n} robot slots are busy — it starts when one frees",
    "slots_kept": ("all {n} robot slots are busy — it starts when one frees (one more is kept for the trade's own "
                   "steps: Execute, Operate, carts and payments)"),
    "budget": "the install's robot budget is paused — queued runs start when it resumes",
    "resources": "this machine's resources are exhausted — no new robot run starts until they recover",
    "held": "another job works on this business first (maintenance, a market merge or the scheme's back-fill)",
    "next": "nothing visible holds it — it should start at the supervisor's next pass",
}


def queue_hold() -> dict | None:
    h = db.get_setting(QUEUE_HOLD, None)
    return h if isinstance(h, dict) and h.get("kind") and not h.get("open_since") else None


def note_queue_hold(kind: str, why: str, now: float | None = None, *, quiet: bool = False) -> None:
    try:
        now = time.time() if now is None else float(now)
        raw = db.get_setting(QUEUE_HOLD, None)
        cur = raw if isinstance(raw, dict) and raw.get("kind") else None
        if quiet:
            if cur:
                db.set_setting(QUEUE_HOLD, None)
            return
        waiting = [r["b"] for r in db.q("SELECT DISTINCT business_id b FROM runs WHERE status='queued' AND "
                                        "business_id IS NOT NULL")] if kind else []
        if not kind or not waiting:
            if not cur:
                return
            if kind and not waiting:
                db.set_setting(QUEUE_HOLD, None)
                return
            if not cur.get("open_since"):
                db.set_setting(QUEUE_HOLD, {**cur, "open_since": now})
                return
            if now - float(cur["open_since"]) < QUEUE_END_S:
                return
            db.set_setting(QUEUE_HOLD, None)
            from . import ram
            for bid in cur.get("said") or []:
                events.emit("supervisor", QUEUE_WORDS["ends"].format(dur=ram._dur(float(cur["open_since"])
                                                                                  - float(cur["since"]))),
                            business_id=bid)
            return
        if not cur:
            cur = {"kind": kind, "why": why, "since": now, "why_at": now, "said": []}
        elif cur.get("open_since"):
            cur = {k: v for k, v in cur.items() if k != "open_since"}
            if cur.get("kind") != kind:
                cur.update(kind=kind, why=why, why_at=now)
        elif (cur.get("kind") != kind and now - float(cur.get("why_at") or 0) >= QUEUE_KIND_S) or \
                (cur.get("kind") == kind and why != cur.get("why")
                 and now - float(cur.get("why_at") or 0) >= QUEUE_WORDS_S):
            cur = {**cur, "kind": kind, "why": why, "why_at": now}
        elif now - float(cur["since"]) < QUEUE_SAY_S or not set(waiting) - set(cur.get("said") or []):
            return
        if now - float(cur["since"]) >= QUEUE_SAY_S:
            told = set(cur.get("said") or [])
            for bid in waiting:
                if bid not in told:
                    events.emit("supervisor", QUEUE_WORDS["said"].format(why=cur["why"]), business_id=bid)
            cur["said"] = sorted(told | set(waiting))
        db.set_setting(QUEUE_HOLD, cur)
    except Exception:
        traceback.print_exc()


def robot_wait(bid: str, active: list | None = None) -> dict | None:
    """Why this business's robot run waits to start — {why, since, kind} when its active runs are all queued (none running), else None."""
    runs = active_runs(bid) if active is None else active
    if not runs or any(r["status"] == "running" for r in runs):
        return None
    since = min(float(r.get("created_at") or time.time()) for r in runs)

    def out(kind: str, why: str) -> dict:
        return {"why": why, "since": since, "kind": kind}
    h = queue_hold()
    if h:
        return out(h["kind"], h["why"])
    from . import ops, pacing
    if (db.get_setting("budget_state", {}) or {}).get("paused"):
        return out("budget", QUEUE_WORDS["budget"])
    if not ops.work_allowed():
        return out("resources", QUEUE_WORDS["resources"])
    slots = SlotUse()
    if not any(slots.free_for(x) for x in runs):
        return out("slots", slots.words(runs))
    b = db.business(bid)
    r = min(runs, key=lambda x: float(x.get("created_at") or 0))
    from . import offpeak
    if offpeak.waits(r):
        return out("offpeak", offpeak.words())
    if b:
        try:
            if _maint_holds(b, r) or _merge_holds(b, r) or _backfill_holds(b, r):
                return out("held", QUEUE_WORDS["held"])
        except Exception:
            pass
        probe = {**b, "started": 1} if db.jload(r.get("meta"), {}).get("member") and not b["started"] else b
        ok, why = safety.allow("run", probe, senior=bool(db.jload(r.get("meta"), {}).get("senior")),
                               member=pacing.is_member_run(r), release=safety.held_at_cap(probe))
        if not ok:
            return out("refused", why)
    return out("next", QUEUE_WORDS["next"])


def _default_slots() -> int:
    try:
        from . import tier
        return 1 if tier.bot_plan() else 2
    except Exception:
        return 2


def bb_running() -> list[str]:
    alive = codex_runner.running()
    if not alive:
        return alive
    roles = codex_runner.PRIVATE_ROLES
    bot = {r["id"] for r in db.q(f"SELECT id FROM runs WHERE role IN ({','.join('?' * len(roles))}) AND status IN "
                                  "('queued','running')", roles)}
    return [rid for rid in alive if rid not in bot]


def robot_slots() -> int:
    row = db.q1("SELECT value FROM settings WHERE key='max_concurrent_runs'")
    if row is not None:
        try:
            return int(db.jload(row["value"], None))
        except (TypeError, ValueError):
            pass
    return _default_slots()


TRADE_SLOTS_KEY = "trade_slots"
TRADE_SLOTS_DEFAULT = 1
TRADE_ROLES = ("cart_resize", "cart_pay")
TRADE_STAGES = ("execute", "monitor")


def trade_step(r: dict | None) -> bool:
    r = r or {}
    if r.get("kind") == "subtask":
        head, _, portfolio = str(r.get("role") or "").partition(":")
        return head in TRADE_ROLES and bool(portfolio)
    if r.get("kind") != "main" or r.get("stage") not in TRADE_STAGES:
        return False
    title, own = str(r.get("title") or ""), prompts.STAGE_TITLES[r["stage"]]
    return title == own or title.startswith(own + " · ")


def trade_slots() -> int:
    row = db.q1("SELECT value FROM settings WHERE key=?", (TRADE_SLOTS_KEY,))
    if row is not None:
        try:
            return max(0, int(db.jload(row["value"], None)))
        except (TypeError, ValueError):
            pass
    return TRADE_SLOTS_DEFAULT


class SlotUse:

    def __init__(self, running: list[str] | None = None) -> None:
        self.regular = robot_slots()
        self.trade = trade_slots() if self.regular > 0 else 0
        self.ui = ui_slot.slots() if self.regular > 0 else 0
        self.regular_used = self.trade_used = self.ui_used = 0
        self.side_used = 0
        ids = list(bb_running() if running is None else running)
        rows = {}
        for i in range(0, len(ids), 500):
            part = ids[i:i + 500]
            rows.update((r["id"], r) for r in db.q("SELECT id, business_id, kind, role, stage, title, status, "
                                                   "created_at, meta FROM runs WHERE id IN "
                                                   f"({','.join('?' for _ in part)})", tuple(part)))
        for rid in sorted(ids, key=lambda i: ui_slot.only_start(rows.get(i))):
            self.take(rows.get(rid))

    def free_for(self, r: dict | None) -> bool:
        """A slot is free for run `r`: a regular one, the trade slot for a trade step, the UI slot for a UI run."""
        return self.regular_used < self.regular or (self.trade_used < self.trade and trade_step(r)) or \
            (self.ui_used < self.ui and bool(ui_slot.reason(r)))

    def take(self, r: dict | None) -> None:
        if self.ui_used < self.ui and ui_slot.reason(r) and not (self.regular_used < self.regular and
                                                                 ui_slot.only_start(r)):
            self.ui_used += 1
        elif self.trade_used < self.trade and trade_step(r):
            self.trade_used += 1
        else:
            self.regular_used += 1
            if r is not None and r.get("kind") != "main":
                self.side_used += 1

    def full(self) -> bool:
        return self.regular_used >= self.regular and self.trade_used >= self.trade and self.ui_used >= self.ui

    def regular_free(self) -> int:
        """Regular slots free now: what side work (a regroup's preview, the risk back-fill) may start in."""
        return max(0, self.regular - self.regular_used)

    def side_room(self) -> int:
        return max(0, max(1, self.regular - QUEUE_AGED_KEEP) - self.side_used)

    def words(self, runs: list[dict]) -> str:
        if self.ui and any(ui_slot.reason(r) for r in runs):
            return ui_slot.WORDS["slots"]
        if any(trade_step(r) for r in runs) or not self.trade:
            return QUEUE_WORDS["slots"].format(n=self.regular + self.trade)
        return QUEUE_WORDS["slots_kept"].format(n=self.regular)


def _lacks_only_memory(r: dict, slots: SlotUse) -> bool:
    from . import offpeak, pacing, ram
    if not slots.free_for(r):
        return False
    if ui_slot.reason(r):
        return bool(ram.ui_start_hold()[0])
    if offpeak.waits(r):
        return False
    b = db.business(r["business_id"]) if r["business_id"] else None
    try:
        if (b and (_maint_holds(b, r) or _merge_holds(b, r))) or queue_waits(r, b):
            return False
        meta = db.jload(r.get("meta"), {}) or {}
        probe = {**b, "started": 1} if b and meta.get("member") else b
        return safety.allow("run", probe, senior=bool(meta.get("senior")), member=pacing.is_member_run(r),
                            release=safety.held_at_cap(probe))[0]
    except Exception:
        return True


def _note_memory(held: tuple[str, str], queued: list[dict], slots: SlotUse) -> None:
    """The memory gate's answer as the reason queued runs wait (note_queue_hold) — only when one of them lacks nothing but memory."""
    if held[0] and not any(_lacks_only_memory(r, slots) for r in queued):
        note_queue_hold("", "", quiet=True)
    else:
        note_queue_hold(*held)


def start_queued() -> None:
    from . import item_investigations, offpeak, ops, ram, review_queue
    try:
        codex_runner.stop_orphans()
    except Exception:
        events.emit("error", "stopping the queued runs of deleted businesses failed:\n" + traceback.format_exc()[-1500:])
    if (db.get_setting("budget_state", {}) or {}).get("paused") or not ops.work_allowed():
        note_queue_hold("", "", quiet=True)
        return
    held = ram.robot_start_hold()
    pending = [r for r in db.q("SELECT * FROM runs WHERE status='queued' ORDER BY created_at")
               if r.get("role") not in codex_runner.PRIVATE_ROLES]
    pending.sort(key=lambda r: not queue_first(r))
    now, age_s = time.time(), queue_age_s()
    rank = {r["id"]: queue_rank(r) for r in pending}
    lifted = {r["id"] for r in pending if queue_aged(r, now, age_s, rank[r["id"]])}
    queued = sorted(pending, key=lambda x: 0 if x["id"] in lifted else rank[x["id"]])
    slots = SlotUse()
    _note_memory(held, queued, slots)
    if held[0] and not (queued and ui_slot.reason(queued[0])):
        return
    if slots.full():
        return
    repairing = any(ram_repair(r) for r in db.q("SELECT role, title, meta FROM runs WHERE status='running' AND "
                                                "kind='subtask'"))
    estimating = _side_running()
    behind: set[str] = set()
    i = 0
    while i < len(queued):
        r = queued[i]
        i += 1
        if slots.full():
            break
        if not slots.free_for(r):
            continue
        if r["id"] in lifted and not slots.side_room():
            lifted.clear()
            queued[i - 1:] = sorted(queued[i - 1:], key=lambda x: rank[x["id"]])
            i -= 1
            continue
        if r["id"] not in behind and business_repair.due(r) and not slots.side_room() and business_repair.at_work():
            behind.add(r["id"])
            last = max((k for k in range(i, len(queued)) if rank[queued[k]["id"]] <= 0), default=None)
            if last is not None:
                queued.insert(last, queued.pop(i - 1))
                i -= 1
                continue
        ui = ui_slot.reason(r)
        if ui:
            if ram.ui_start_hold()[0]:
                continue
        else:
            held = ram.robot_start_hold()
            if held[0]:
                _note_memory(held, queued[i - 1:], slots)
                break
        if not ui and offpeak.waits(r):
            offpeak.note(r)
            continue
        side = _side(r)
        if business_repair.wait(r) or (side and review_queue.wait(r)):
            continue
        if ram_repair(r):
            if repairing:
                continue
            repairing = True
        if side and estimating:
            continue
        if side and _review_short(r):
            continue
        if r["kind"] == "main" and r["business_id"] and db.q1(
                "SELECT id FROM runs WHERE business_id=? AND kind='main' AND status='running' AND id!=?",
                (r["business_id"], r["id"])):
            continue
        b = db.business(r["business_id"]) if r["business_id"] else None
        if b and _maint_holds(b, r):
            continue
        if b and _merge_holds(b, r):
            continue
        if b and _backfill_moot(b, r):
            continue
        if b and _backfill_holds(b, r):
            continue
        if b and db.jload(r.get("meta"), {}).get("member") and not b["started"]:
            b = {**b, "started": 1}
        item_report = item_investigations.is_run(r)
        if b and item_report:
            b = item_investigations.run_business(b)
        from . import pacing
        ok, why = safety.allow("run", b, senior=bool(db.jload(r.get("meta"), {}).get("senior")),
                               member=pacing.is_member_run(r) or bool(ui),
                               release=safety.held_at_cap(b))
        if not ok:
            if item_report:
                continue
            if b and b["status"] == "running" and pacing.is_reason(why):
                pacing.hold(b["id"], why)
            elif b and b["status"] == "running" and "limit" in why:
                from . import robot_limits
                robot_limits.hold_business(b["id"], why)
                db.notify(b["id"], "warn", f"“{b['name']}”: {why}. {LIMIT_WAIT_WORDS}")
            continue
        if side:
            estimating = True
        if b and r.get("role") == INSTRUMENT_BACKFILL_ROLE and "correction" in db.jload(r.get("meta"), {}):
            from . import instrument
            fresh = db.business(b["id"])
            if not fresh or _backfill_holds(fresh, r) or _backfill_moot(fresh, r):
                continue
            correction = instrument.correction_of(fresh)
            if correction and correction.get("run_id") == r["id"]:
                db.x("UPDATE runs SET prompt=? WHERE id=? AND status='queued'",
                     (_correction_prompt(fresh["id"], correction), r["id"]))
        only = bool(ui) and ui_slot.only_start(r)
        slots.take(r)
        codex_runner.start(r["id"])
        if ui:
            ui_slot.started(r, ui, start=only)


_hooks_ready = False


def tick() -> None:
    global _hooks_ready
    if codex_runner.SHUTTING_DOWN.is_set():
        return
    if not _tick_lock.acquire(blocking=False):
        return
    try:
        if not _hooks_ready:
            _hooks_ready = True
            try:
                register_hooks()
            except Exception:
                events.emit("error", "registering the answer hooks failed:\n" + traceback.format_exc()[-1500:])
        try:
            from . import ops
            ops.tick()
        except Exception:
            events.emit("error", "ops tick failed:\n" + traceback.format_exc()[-1500:])
        maybe_housekeep()
        if _every("dead-sorts", 600):
            try:
                from . import ram
                threading.Thread(target=ram.clear_dead_sorts, daemon=True, name="dead-sorts").start()
            except Exception:
                events.emit("error", "clearing unfinished sorts failed:\n" + traceback.format_exc()[-1500:])
        from . import cleanup; cleanup.tick()
        check_budget_recovery()
        if _every("fits", float(db.get_setting("fit_poll_seconds", 20))):
            poll_fits()
        from . import portfolio_review
        if _every("portfolio-review", portfolio_review.SWEEP_S):
            portfolio_review.sweep()
        if _every("p34-contexts", float(db.get_setting("fit_poll_seconds", 20))):
            from . import p34_context
            p34_context.tick()
        if _every("stalls", 30):
            check_stalls()
        if _every("outage_recovered", 60):
            try:
                check_outage_recovered()
            except Exception:
                events.emit("error", "checking for the provider's recovery failed:\n" + traceback.format_exc()[-1500:])
        if _every("p34_recovered", 60):
            try:
                check_p34_recovered()
            except Exception:
                events.emit("error", "checking whether P34 works again failed:\n" + traceback.format_exc()[-1500:])
        if _every("escalations", ESCALATION_SYNC_S):
            threading.Thread(target=sync_escalations, daemon=True, name="escalation-sync").start()
        for b in db.businesses():
            try:
                business_tick(b)
            except llm.BudgetExhausted as e:
                enter_budget_pause(str(e))
            except llm.Paced:
                from . import pacing
                pacing.hold(b["id"])
            except Exception:
                events.emit("error", "scheduler error:\n" + traceback.format_exc()[-1500:], business_id=b["id"])
        if business_repair.enabled() and _every("business-repair", 30):
            threading.Thread(target=business_repair.tick, daemon=True, name="business-repair").start()
        start_queued()
    finally:
        _tick_lock.release()


class Loop(threading.Thread):
    def __init__(self, interval: float = 3.0):
        super().__init__(daemon=True, name="orchestrator")
        self.interval = interval
        self.stop_event = threading.Event()

    def run(self) -> None:
        codex_runner.on_finish(on_run_finished)
        try:
            register_hooks()
        except Exception:
            events.emit("error", "registering the answer hooks failed:\n" + traceback.format_exc()[-1500:])
        try:
            db.journal_record("app", config.app_version(), None, "started", why=f"pid {os.getpid()}")
        except Exception:
            pass
        try:
            from .bot import codex as _bot_codex
        except Exception:
            pass
        recount_once()
        codex_runner.recover_after_restart()
        try:
            from . import business_repair
            business_repair.go_on()
        except Exception:
            events.emit("error", "going on with the repairs failed:\n" + traceback.format_exc()[-1500:])
        try:
            from . import review_queue
            review_queue.upgrade_queued()
        except Exception:
            events.emit("error", "upgrading queued senior reviews failed:\n" + traceback.format_exc()[-1500:])
        from . import ram
        ram.ensure_watchdog()
        while not self.stop_event.wait(self.interval):
            try:
                tick()
            except Exception:
                events.emit("error", "orchestrator tick failed:\n" + traceback.format_exc()[-1500:])



def start_robot(bid: str, steer: str | None = None, who: str = caller.MEMBER) -> None:
    """Explicit consent: nothing automatic happens for a business before this."""
    given = bool(steer and steer.strip())
    before = db.business(bid) or {}
    db.update_business(bid, started=1, status="running", status_reason="")
    b = db.business(bid)
    telemetry_active(b)
    events.emit("supervisor", f"{who} started the robot", business_id=bid)
    if not main_active(bid):
        start_stage(b, setup_steer(before, steer), by=caller.third_person(who) if given else None)


def setup_steer(b: dict, steer: str | None) -> str | None:
    meta = b.get("meta") or {}
    if b.get("started"):
        return steer
    parts: list[str] = []
    setup = meta.get("setup")
    if isinstance(setup, dict) and setup.get("steer") and not setup.get("steer_used"):
        parts.append(str(setup["steer"]).strip())
        db.merge_meta(b["id"], setup={**setup, "steer_used": time.time()})
    claim = meta.get("claim_steer")
    if isinstance(claim, dict) and claim.get("text") and not claim.get("used_at"):
        parts.append(str(claim["text"]).strip())
        db.merge_meta(b["id"], claim_steer={**claim, "used_at": time.time()})
    if not parts:
        return steer
    given = (steer or "").strip()
    out: list[str] = []
    for x in (*parts, given):
        if x and x not in out:
            out.append(x)
    return "\n\n".join(out)


def pause(bid: str, who: str = caller.MEMBER) -> None:
    """DATA off (flags): every robot stops and nothing runs — business_tick skips the business — but the exit service, which goes on selling the positions held (execution.should_run)."""
    codex_runner.stop_business(bid, f"paused by {who}")
    from . import execution, ram
    ram.stop_business(bid, f"DATA was switched off by {who}", keep=(execution.lease_name(bid),))
    db.update_business(bid, run_on=0, auto_cadence=0)
    db.merge_meta(bid, **OUTAGE_OVER)
    set_status(bid, "paused", f"switched off by {who}")
    markets.telemetry(db.business(bid)["market_id"], "paused", bid, background=True)


def resume(bid: str, steer: str | None = None, *, refit: bool = False, who: str = caller.MEMBER) -> None:
    """The business runs again (Resume, DATA/RUN on, an answer acted on)."""
    b = db.business(bid)
    if b and b["status"] == "escalated":
        resume_escalated(bid, steer, refit=refit, who=who)
        return
    db.update_business(bid, started=1)
    set_status(bid, "running")
    db.merge_meta(bid, **OUTAGE_OVER)
    st = ((b or {}).get("meta") or {}).get("instrument_stop")
    if isinstance(st, dict) and st.get("stopped"):
        db.merge_meta(bid, instrument_stop={**st, "stopped": False, "resumed_at": time.time()})
    telemetry_active(db.business(bid))
    by = caller.third_person(who)
    continue_business(bid, steer, who=f"{prompts._who(by)} resumed this business{prompts._behalf(by)}", by=by)


def continue_business(bid: str, steer: str | None = None, *, who: str = "The member resumed this business",
                      by: str | None = None) -> str:
    replay_kept(bid)
    if steer is None and run_pending_decision(bid):
        return "made the decision the pause held back"
    from . import flags, portfolio_review
    b = db.business(bid)
    if steer and b["stage"] == "assemble":
        steer = portfolio_review.first_menu_steer(b, steer)
    hold = b["meta"].get("run_hold") or {}
    if hold and hold.get("stage") != b["stage"]:
        db.merge_meta(bid, run_hold=None)
        hold = {}
    if not flags.run_on(b) and (b["stage"] in flags.RUN_STAGES or hold):
        if b["stage"] in flags.RUN_STAGES:
            flags.hold(b, f"“{prompts.STAGE_TITLES.get(b['stage'], b['stage'])}”")
        return "waits for RUN — the menu's work goes on once RUN is switched on"
    if hold and b["status"] == "running" and (hold.get("next") or (hold.get("run") or {}).get("prompt")):
        return flags.release(bid, who=who)
    if hold:
        db.merge_meta(bid, run_hold=None)
    if steer is None and b["stage"] == "assemble":
        steer = portfolio_review.first_menu_steer(b, None)
    if b["stage"] == "fit":
        f = latest_fit(bid)
        if holds_business(f):
            return "waits for the running P34 fit"
        f = unhandled_fit(b)
        if f:
            hand_off_fit(b, f)
            return "handed the finished P34 fit to the supervisor"
        if portfolio_review.hand_on(b):
            return portfolio_review.WORDS["handing_on"]
        if portfolio_review.holds(b) and portfolio_review.on_continue(b, steer, who):
            return portfolio_review.WORDS["continue"]
        if not main_active(bid) and _costs_step_back(b):
            return "the cost structure changed: the menu is re-assembled with it before the fit"
        if not main_active(bid) and _risk_step_back(b):
            return "the risk strategy changed: the outcomes are rebuilt with it before the fit"
        if not main_active(bid) and _menu_gone_at_fit(b):
            return "the menu ended — nothing left to fit"
        if not main_active(bid):
            went = _diagnosis_continues(b, steer, who, by)
            if went:
                return went
        due = diagnosis_due(b)
        if due and not main_active(bid):
            if due["id"] in (b["meta"].get("rediagnosed") or {}):
                return "the failed fit's diagnosis was lost twice — it needs your decision (instruct the robot, or rework)"
            if rediagnose(b, due, who):
                return "the failed fit's diagnosis starts again"
    if b["stage"] == "assemble" and steer is None:
        from . import investigation, senior
        went = senior.continue_prefit(b)
        if went:
            return went
        went = investigation.continue_words(b)
        if went:
            return went
    last = last_main(bid)
    if portfolio_review.stale_fix(b, last):
        last = None
    from . import risk_step
    if last and last["status"] in ("stopped", "interrupted", "failed") and last["thread_id"] \
            and not risk_step.dead_side(last, b):
        queue_main(b, f"{who}; continue where you left off." + prompts._steer(steer, by),
                   title=f"{prompts.STAGE_TITLES[b['stage']]} · resumed", resume=True, **risk_step.retry_kw(last, b))
        return "resumed the robot where it stopped"
    if not main_active(bid):
        if b["stage"] == "assemble" and steer is None and (b["meta"].get("risk_assess") or {}).get("queued_at"):
            from . import risk_step
            went = risk_step.continue_words(b)
            if went:
                return went
        if _instruction_goes_on(b, last, steer or who):
            return "the instruction that waited for the member goes on"
        start_stage(b, steer, by)
        return "started the stage again"
    return "the robot is already working"


def last_instruction(bid: str) -> dict | None:
    """The business's last main run that carried out an instruction (a steer), whatever stage runs of the app came after it."""
    return db.q1("SELECT * FROM runs WHERE business_id=? AND kind='main' AND json_extract(meta, '$.steer') ORDER BY created_at DESC LIMIT 1",
                 (bid,))


def instruction_chain(last: dict | None) -> list[str]:
    """The runs of the instruction that `last`, the business's last main run, carried out: its own, then those it went on from (_instruction_goes_on)."""
    out: list[str] = []
    while last and last["id"] not in out and len(out) < 50 and (meta := db.jload(last.get("meta"), {}) or {}).get("steer"):
        out.append(last["id"])
        last = db.q1("SELECT id, meta FROM runs WHERE id=?", (meta["again"],)) if meta.get("again") else None
    return out


def _instruction_goes_on(b: dict, last: dict | None, said: str, *, done: bool = False, waited: bool = False) -> bool:
    from . import watch
    meta = db.jload((last or {}).get("meta"), {}) or {}
    if not last or last["status"] != "done" or not meta.get("steer") or not (
            last.get("signal") == "blocked" and last["stage"] == b["stage"] or done and last.get("signal") in ("done", "blocked")):
        return False
    asked, first = watch.steer_text(last.get("prompt")), last
    for rid in instruction_chain(last)[1:] if not asked else ():
        first = db.q1("SELECT * FROM runs WHERE id=?", (rid,)) or {}
        if asked := watch.steer_text(first.get("prompt")):
            break
    if not asked or asked[0] != "steer":
        return False
    own = db.jload(first.get("meta"), {}) or {}
    who = own.get("by") if first["title"] == AGENT_STEER_TITLE else None
    queue_main(b, f"{said}\n\n{prompts.instruction(asked[1], who and caller.third_person(who), again=True)}",
               title=first["title"], resume=True, member=bool(own.get("member")), initiated_by=own.get("initiated_by"),
               meta={**STEER_META, "again": last["id"], **({"by": own["by"]} if own.get("by") else {}),
                     **({"waited": int(meta.get("waited") or 0) + 1} if waited else {})})
    return True


STEER_TITLE, AGENT_STEER_TITLE = "Member instruction", "Agent instruction"
STEER_META = {"steer": True}
ACTION_TITLES = {"add_data_sources": "More data sources", "add_deal_sources": "More deal sources",
                 "prefilter_deals": "Pre-filter deals", "add_features": "More features",
                 "improve_description": "Improve description", "refresh_status": "Data status refresh",
                 "research_execution": "Research execution", "memory": "Memory & skills",
                 "scheme": "Update the scheme"}


JOB_ROLES = ("refresh_status", "research_execution", "memory", "scheme")


def job_role(action: str) -> str:
    if action in ("add_features", "add_data_sources") and business_repair.enabled():
        return business_repair.IMPROVE
    return action if action in JOB_ROLES else "improve"


SIMPLIFY_WORDS = {
    "change": ("business change #{seq} rebuilds the market from {entry} and is at {stage} — Simplify jumps to First menu "
               "and would skip what the change rebuilds before it: Simplify once the change reaches First menu, or "
               "cancel the change first"),
    "waiting": ("business change #{seq} waits to rebuild the market from {entry} — it would start right after a "
                "Simplify and take the business back there: Simplify once the change reaches First menu, or cancel "
                "the change first"),
    "violation": ("business change #{seq} carries the robot's instrument {short}, which HyperC does not support yet, "
                  "and waits for the member's answer to the instrument question (Tasks): either answer rebuilds the "
                  "market from Discover, which would undo this — answer it first"),
    "answer": ("the app could not jump to First menu now ({why}) — continue this stage, as simply as the member's "
               "goals allow"),
}


def violation_refusal(b: dict, c: dict | None = None) -> str | None:
    try:
        from . import business_change, instrument
        c = c or business_change.active(b["id"])
        if not c or c.get("status") != "waiting" or not instrument.violation_wait(c):
            return None
        v = db.q1("SELECT shortname FROM instrument_versions WHERE business_id=? AND change_id=? ORDER BY id DESC "
                  "LIMIT 1", (b["id"], c["id"])) or {}
        return SIMPLIFY_WORDS["violation"].format(seq=c["seq"], short=v.get("shortname") or "?")
    except Exception:
        return None


def simplify_refusal(b: dict) -> str | None:
    try:
        from . import business_change, menus
        c = business_change.active(b["id"])
        if not c:
            return None
        first = business_change._stage_i("assemble")
        if business_change._stage_i(c.get("entry_stage")) >= first:
            return None
        words = dict(seq=c["seq"], entry=prompts.STAGE_TITLES.get(c.get("entry_stage"), c.get("entry_stage")),
                     stage=prompts.STAGE_TITLES.get(b.get("stage"), b.get("stage")))
        if c["status"] == "running":
            return None if business_change._stage_i(b.get("stage")) >= first else SIMPLIFY_WORDS["change"].format(**words)
        if menus.operating(b):
            return None
        return violation_refusal(b, c) or SIMPLIFY_WORDS["waiting"].format(**words)
    except Exception:
        return None


def run_action(bid: str, action: str, steer: str | None = None, who: str = caller.MEMBER,
               review: str | None = None) -> dict:
    b = db.business(bid)
    if not b:
        raise KeyError(bid)
    mine, by = caller.is_member(who), caller.third_person(who)
    agent = None if mine else "agent"
    if action == "label_revision":
        from . import labels
        return labels.revise_now(b, steer, who)
    if action == "applicability":
        from . import applicability
        return applicability.assess_now(b, steer, who)
    if action in ACTION_TITLES:
        role = job_role(action)
        extra, looked = "", {}
        if action == "prefilter_deals":
            from . import applicability
            extra = applicability.rerecord_line(b)
        elif action == "refresh_status":
            from . import refresh_check
            looked = refresh_check.for_asked(b)
            extra = refresh_check.told(looked.get("findings") or [])
        elif action == "add_features":
            from . import p34_columns
            extra = p34_columns.with_report(b, extra, role)
        rid = queue_subtask(b, role, ACTION_TITLES[action], prompts.action_prompt(action, steer, extra, by=by),
                            member=mine, meta={**(_who_meta(False, agent) or {}), **({"found": True} if looked and extra
                                                                                     else {})} or None)
        if rid is None:
            return {"ok": False, "detail": f"a “{ACTION_TITLES[action]}” robot is already running"}
        if looked:
            refresh_check.keep(bid, looked)
        if action == "scheme":
            from . import scheme
            scheme.mark_asked(b, "member" if mine else "agent", run_id=rid)
        return {"ok": True, "run_id": rid}
    from . import flags
    off = flags.run_refusal(b) if b["status"] != "archived" else None
    if off and (action in ("simplify", "fit_now")
                or (action in ("steer", "senior_fix") and b["stage"] in flags.RUN_STAGES)):
        return {"ok": False, "detail": off}
    if action == "simplify":
        why = simplify_refusal(b)
        if why:
            return {"ok": False, "detail": why}
    if action == "rework":
        why = violation_refusal(b)
        if why:
            return {"ok": False, "detail": why}
    if action in ("rework", "simplify"):
        at = time.time()
        if caller.acts_for_member(who):
            restart_window(bid, f"{by} asked for a {action}")
        codex_runner.stop_business(bid, action)
        db.update_business(bid, started=1)
        set_status(bid, "running")
        if action == "rework":
            business_repair.changed(bid)
            db.merge_meta(bid, reworked_at=time.time(), no_selection_streak=0, no_selection_menu=None,
                          thin_streak=0, thin_menu=None)
        if action == "rework":
            from . import instrument
            instrument.drop_for_rework(db.business(bid) or b, who)
        if action == "rework":
            from . import cost_structure
            cost_structure.on_rework(bid)
            from . import risk_step
            risk_step.on_rework(bid)
        elif b.get("risk_brief"):
            from . import risk_step
            risk_step.on_moved_back(db.business(bid) or b, "assemble", "the business is simplified: the question "
                                                                       "was about the menu it left")
        set_stage(bid, "discover" if action == "rework" else "assemble", action)
        from . import business_change
        business_change.join_rework(bid)
        answer_way_on(bid, action, "discover" if action == "rework" else "assemble", who, at)
        from . import applicability
        extra = applicability.rerecord_line(db.business(bid) or b) if action == "simplify" else ""
        rid = replace_main(bid, prompts.action_prompt(action, steer, extra, by=by), title=action.capitalize(),
                           reason=action, resume=False, member=False)
        return {"ok": True, "run_id": rid}
    if action == "recompute":
        why = start_cycle(b, steer, trigger="member", label="Assembled on request", by=by)
        if why:
            return {"ok": False, "detail": why}
        return {"ok": True, "run_id": (main_active(bid) or {}).get("id")}
    if action == "fit_now":
        from . import menus
        menu = menus.current(bid)
        res = submit_fit(b, manual=True, confidence_correction=fit_selectivity(b))
        if res and res.get("session_id") and (db.business(bid) or b)["stage"] != "fit":
            set_stage(bid, "fit", "the member asked for a fit", fit_id=res["session_id"])
        from . import fit_burst
        unsent = None if res else (menus.unsent_words(menu) or fit_burst.unsent_words(db.business(bid)) or
                                   (menus.result_waits_words(db.business(bid) or b, menu)
                                    if menus.result_waits(menus.get(menu["id"]) if menu else None) else None))
        return {"ok": bool(res), "result": res, **({"detail": unsent} if unsent else {})}
    if action == "publish_market":
        from . import publishing
        intent = publishing.fresh_intent(b)
        if not intent:
            return {"ok": False, "detail": publishing.WORDS["dialog_first"]}
        rid = queue_subtask(b, "publish", "Publish market", prompts.action_prompt(
            "publish_market", steer, publishing.prompt_words(intent), by=by), kind="publish", member=mine,
            meta=_who_meta(False, agent))
        return {"ok": rid is not None, "run_id": rid, **({} if rid else {"detail": publishing.WORDS["busy"]})}
    if action == "steer":
        if not steer:
            return {"ok": False, "detail": "empty comment"}
        if caller.acts_for_member(who):
            restart_window(bid, f"an instruction from {by}")
        rid = replace_main(bid, prompts.instruction(steer, by), title=STEER_TITLE if mine else AGENT_STEER_TITLE,
                           reason="member instruction" if mine else "the member's agent's instruction", resume=True,
                           member=mine, initiated_by=agent, meta=dict(STEER_META))
        return {"ok": True, "run_id": rid}
    if action == "senior_fix":
        from . import senior
        try:
            return {"ok": True, "run_id": senior.start_fix(bid, steer=steer,
                                                           review=review if isinstance(review, str) else None)}
        except senior.Refused as e:
            return {"ok": False, "detail": str(e)}
    if action == "senior_review":
        from . import senior
        try:
            rev = senior.start_review(bid, trigger="member", steer=steer)
            return {"ok": True, "run_id": (senior.review_row(rev) or {}).get("run_id"), "review_id": rev}
        except senior.Refused as e:
            return {"ok": False, "detail": str(e)}
    raise ValueError(f"unknown action {action}")



def agent_not_ready(bid: str, runtime: str, reason: str) -> None:
    from . import runtimes
    b = db.business(bid)
    if not b or b["status"] in ("paused", "archived", "budget"):
        return
    set_status(bid, "needs_user", reason)
    if db.q1("SELECT id FROM tasks WHERE business_id=? AND list='question' AND status='open' AND category='agent_runtime'",
             (bid,)):
        return
    rt = runtimes.get(runtime)
    name = rt.name if rt else runtime
    link = {"title": "Open Settings", "url": "#/settings"} if runtime == "hyperc" else \
        {"title": "Open Settings → Agents", "url": "#/settings?s=agents"}
    options = ["I fixed it — continue"] + ([] if runtime == "hyperc" else ["Use the HyperC robot instead"]) + ["Pause"]
    qid = db.insert("tasks", {"business_id": bid, "list": "question", "category": "agent_runtime",
                              "title": f"The robots' agent ({name}) cannot run", "owner": "user", "status": "open",
                              "body": f"{reason}\n\nNothing runs on another agent in the meantime. Fix it, then answer "
                                      "“I fixed it — continue”" + ("" if runtime == "hyperc" else
                                                                  ", or switch this business to the HyperC robot "
                                                                  "(charged in P34 credits)") + ".",
                              "options": db.jdump(options), "links": db.jdump([link]), "created_by": "supervisor",
                              "created_at": db.now(), "updated_at": db.now()})
    db.notify(bid, "warn", f"“{b['name']}”: {reason}", task_id=qid)
    events.state(bid, "tasks")


SWITCH_PROMPT = ("The member switched this business to another AI agent ({name}) in the middle of the stage. You start "
                 "a fresh conversation: read memory/MEMORY.md and research/ (your notes) first, check what "
                 "is already done in the folder, then continue the current stage exactly where the previous agent "
                 "left off. End with `hcb done --summary \"…\"` or `hcb blocked …`.")


def switch_runtime_now(bid: str) -> str | None:
    """'Apply now': stop the business's running main run when it is on another agent than the one now chosen, and resume the stage on the new one (a fresh conversation that re-reads memory and research)."""
    from . import runtimes
    b = db.business(bid)
    active = main_active(bid)
    if not b or not active or active["status"] != "running" or b["status"] != "running":
        return None
    new = runtimes.effective(b)
    if (active.get("runtime") or "hyperc") == new:
        return None
    rt = runtimes.get(new)
    name = rt.name if rt else new
    if not codex_runner.stop_if_active(active["id"], f"switched to {name}"):
        return None
    events.emit("supervisor", f"agent switched to {name} — the stage continues on it", business_id=bid)
    from . import portfolio_review
    prompt, meta = SWITCH_PROMPT.format(name=name), None
    fix = portfolio_review.switch_fix(db.business(bid) or b, active)
    if fix:
        prompt, meta = prompt + "\n\n" + fix[0], fix[1]
    return queue_main(db.business(bid), prompt,
                      title=f"{prompts.STAGE_TITLES.get(b['stage'], b['stage'])} · on {name}", resume=True, member=True,
                      meta=meta)



def stuck(b: dict, run: dict, why: str, title: str, body: str, options: list[str]) -> None:
    """The robot is stuck (it failed repeatedly, did not converge, or cannot continue on its own)."""
    from . import portfolio_review, senior
    if portfolio_review.released_fix(run):
        return
    if senior.auto_fix(b, {"why": why, "title": title, "body": body, "options": options, "run": run.get("id")}):
        return
    set_status(b["id"], "needs_user", why)
    senior.register_hooks()
    opt = senior.option(db.business(b["id"]))
    tid = ask(b["id"], title, body=body, options=([opt] if opt else []) + options)
    if opt:
        db.update("tasks", "id", tid, {"category": senior.CATEGORY})



MACHINE_WAIT_KINDS = {"ugs_health": "service_down"}
WAIT_WORDS["service_down"] = "Your service is failing its health check"
WAIT_BLOCKING = (*WAIT_BLOCKING, "service_down")
MACHINE_WAIT_KINDS["token_budget"] = "token_budget"
WAIT_WORDS["token_budget"] = "Every robot is stopped until the balance is topped up"
WAIT_BLOCKING = (*WAIT_BLOCKING, "token_budget")
