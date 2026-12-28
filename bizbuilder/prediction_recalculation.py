"""An optional, member-only recalculation offer for a superseded prediction."""
from __future__ import annotations

import hashlib
import os
import threading
import time
from typing import Any

from . import caller, db, events

CATEGORY = "prediction_recalculation"
YES = "Recalculate with a fresh menu"
NO = "Keep this prediction"
OPTIONS = (YES, NO)
_locks: dict[str, threading.RLock] = {}
_locks_guard = threading.Lock()
_offer_errors: dict[str, float] = {}


def enabled() -> bool:
    return all(os.environ.get(k, "on").strip().lower() not in ("off", "0", "false", "no")
               for k in ("HCB_PREDICTIONS", "HCB_PREDICTION_RECALCULATION"))


def _lock(bid: str) -> threading.RLock:
    with _locks_guard:
        return _locks.setdefault(bid, threading.RLock())


def _ref(fid: str, notice: dict) -> str | None:
    revision = notice.get("revision")
    if not isinstance(revision, str) or not revision or notice.get("status") != "superseded":
        return None
    return f"{CATEGORY}:{fid}:{hashlib.sha256(revision.encode()).hexdigest()[:24]}"


def _notice(fid: str) -> dict | None:
    from . import predictions
    return predictions.notice_for_fit(fid)


def _eligible(b: dict, f: dict, now: float) -> str | None:
    """The same guards the ordinary fresh-menu action uses, plus this particular offer's binding."""
    from . import menus, orchestrator
    if not enabled():
        return "prediction recalculation is switched off"
    if not b or b.get("status") != "running" or not b.get("started"):
        return "the business is not running"
    if not f or f.get("business_id") != b.get("id") or f.get("status") != "done":
        return "this prediction is no longer available for recalculation"
    m, why = _binding(b, f, now)
    if why:
        return why
    if m.get("status") not in ("ready", "fitted", "proposed"):
        return "the menu has moved on"
    if menus._business_live_fit(b["id"]):
        return "a P34 fit is still running"
    return orchestrator.cycle_refusal(b)


def _binding(b: dict, f: dict, now: float) -> tuple[dict, str | None]:
    """Permanent changes to an offer's binding, independent of RUN/status or temporary work."""
    from . import menus
    if not f or f.get("business_id") != b.get("id"):
        return {}, "this prediction is no longer available"
    m = menus.current(b["id"])
    if not m or m.get("fit_id") != f.get("id") or (f.get("menu_id") and m["id"] != f["menu_id"]):
        return {}, "this is no longer the current menu's prediction"
    if m.get("expires_at") and float(m["expires_at"]) <= now:
        return m, "the menu has expired"
    marks = ",".join("?" for _ in menus.PLACED)
    placed = db.q1(f"SELECT id FROM trades WHERE business_id=? AND (menu_id=? OR fit_id=?) AND "
                   f"(status IN ({marks}) OR committed_at IS NOT NULL) LIMIT 1",
                   (b["id"], m["id"], f["id"], *menus.PLACED))
    if placed:
        return m, "a portfolio from this prediction was already placed"
    return m, None


def binding_current(b: dict, f: dict) -> bool:
    """Cheap read-only link check; a missing/broken binding offers no action."""
    try:
        return _binding(b, f, time.time())[1] is None
    except Exception:
        return False


def _say(bid: str | None, text: str, *, error: bool = False, tid: Any = None, notify: bool = True) -> None:
    """Even a broken notification/event store must not interrupt the caller."""
    try:
        events.emit("error" if error else "supervisor", text, business_id=bid)
    except Exception:
        pass
    if error and notify and bid:
        try:
            db.notify(bid, "warn", text, **({"task_id": tid} if tid else {}))
        except Exception:
            pass
    try:
        events.state(bid, "tasks")
    except Exception:
        pass


def _offer_failure(bid: str | None, error: Exception) -> None:
    """Automatic advisory work is quiet for the member and logs at most once an hour per business."""
    try:
        key, now = str(bid or ""), time.time()
        with _locks_guard:
            if now - _offer_errors.get(key, 0) < 3600:
                return
            if len(_offer_errors) >= 256:
                _offer_errors.clear()
            _offer_errors[key] = now
        _say(bid, f"the optional prediction recalculation offer could not be updated ({type(error).__name__}); "
                  "the normal business flow continues", error=True, notify=False)
    except Exception:
        pass


def retire_stale(b: dict) -> None:
    """Put away obsolete still-open questions only; temporary busy/RUN-off states never dismiss consent."""
    bid = (b or {}).get("id")
    try:
        if not bid:
            return
        with _lock(bid):
            qs = db.q("SELECT id,ref FROM tasks WHERE business_id=? AND category=? AND status='open'", (bid, CATEGORY))
            for task in qs:
                parts = str(task.get("ref") or "").split(":")
                fid = parts[1] if len(parts) == 3 and parts[0] == CATEGORY else None
                f = db.q1("SELECT id,business_id,menu_id FROM fits WHERE id=? AND business_id=?", (fid, bid)) if fid else None
                why = _binding(b, f or {}, time.time())[1]
                if why:
                    db.x("UPDATE tasks SET status='dismissed',answer=?,updated_at=? WHERE id=? AND business_id=? "
                         "AND category=? AND status='open'",
                         (f"Recalculation offer closed: {why}. No work was started.", time.time(), task["id"], bid, CATEGORY))
                    _say(bid, f"recalculation question #{task['id']} is closed: {why}")
    except Exception as e:
        _offer_failure(bid, e)


def offer(b: dict, f: dict, notice: dict) -> int | None:
    """One non-blocking question per fit/input revision; a declined or dismissed offer stays declined."""
    bid = (b or {}).get("id")
    try:
        if not bid or not isinstance(f, dict) or not isinstance(notice, dict):
            return None
        fid = f.get("id")
        ref = _ref(fid, notice) if isinstance(fid, str) else None
        if not ref:
            return None
        with _lock(bid):
            b = db.business(bid) or b
            f = db.q1("SELECT * FROM fits WHERE id=? AND business_id=?", (fid, bid)) or {}
            if _eligible(b, f, time.time()):
                return None
            prior = db.q1("SELECT id,status FROM tasks WHERE business_id=? AND category=? AND ref=? ORDER BY id "
                          "DESC LIMIT 1", (bid, CATEGORY, ref))
            if prior:
                return prior["id"] if prior["status"] == "open" else None
            now = time.time()
            db.x("UPDATE tasks SET status='dismissed',answer=?,updated_at=? WHERE business_id=? AND category=? "
                 "AND status='open' AND ref<>?", ("Replaced by a recalculation offer for the current prediction.",
                                                now, bid, CATEGORY, ref))
            links = [{"title": "View prediction", "url": f"#/b/{bid}/menus"}]
            body = (f"This prediction uses an earlier version of the history. {str(notice.get('text') or '')[:1200]}\n\n"
                    f"“{YES}” starts the normal menu-assembly flow with the current history and a fresh P34 "
                    "calculation. Robot work and the P34 calculation can be charged to your wallet under your "
                    "existing plan and limits. It creates a new menu; the earlier fit and proposal remain in "
                    "history. This request grants no new permission to place, pay for or cancel a trade. "
                    "Existing trade and autopilot settings still apply.\n\n"
                    f"“{NO}” leaves the prediction and its warning as they are. Nothing waits for this answer: "
                    "normal menus, fits and trades continue. This offer applies only to this prediction and this "
                    "input revision; if the menu has moved on, no recalculation starts from this answer.")
            tid = db.insert("tasks", {"business_id": bid, "list": "question", "title": "Recalculate the prediction "
                                      "with the updated history?", "body": body, "options": db.jdump(list(OPTIONS)),
                                      "links": db.jdump(links), "owner": "user", "status": "open",
                                      "created_by": "supervisor", "category": CATEGORY, "ref": ref,
                                      "holds": "nothing", "created_at": now, "updated_at": now})
        _say(bid, f"question #{tid}: the member may recalculate prediction {fid} with a fresh menu")
        return tid
    except Exception as e:
        _offer_failure(bid, e)
        return None


def answer_refusal(task: dict, answer: str) -> str | None:
    if task.get("category") == CATEGORY and answer.strip() not in OPTIONS:
        return f"Choose “{YES}” or “{NO}”. Nothing has been started."
    return None


def _record(task: dict, state: str, said: str, **extra: Any) -> None:
    """Persist before starting paid work."""
    payload = {"decision": "hook", "by": "rules", "at": time.time(), "said": said,
               "prediction_recalculation": {"state": state, **extra}}
    from . import codex_runner
    condition = (" AND NOT EXISTS(SELECT 1 FROM json_each(CASE WHEN json_valid(routed) THEN routed ELSE '{}' "
                 "END) WHERE key='prediction_recalculation')" if state == "starting" else "")
    won = codex_runner.claim("UPDATE tasks SET answer_seen=1,routed=? WHERE id=? AND business_id=? AND category=? "
                             "AND status='answered'" + condition,
                             (db.jdump(payload), task.get("id"), task.get("business_id"), CATEGORY))
    if not won:
        raise ValueError("the recalculation answer is no longer available")


def _handled(task: dict) -> bool:
    row = db.q1("SELECT routed FROM tasks WHERE id=?", (task.get("id"),)) or {}
    payload = db.jload(row.get("routed"), {}) or {}
    return isinstance(payload, dict) and isinstance(payload.get("prediction_recalculation"), dict)


def _answer(task: dict, answer: str) -> bool:
    if task.get("category") != CATEGORY:
        return False
    bid = task.get("business_id")
    try:
        if not bid:
            return True
        with _lock(bid):
            stored = db.q1("SELECT * FROM tasks WHERE id=? AND business_id=? AND category=?",
                           (task.get("id"), bid, CATEGORY))
            if not stored or stored.get("status") != "answered":
                return True
            task = {**task, **stored}
            answer = str(task.get("answer") or "")
            if _handled(task):
                return True
            who = task.get("answered_by") or caller.MEMBER
            if task.get("created_by") != "supervisor" or not caller.is_member(who):
                said = "Only the member can approve a paid recalculation; nothing was started."
                _record(task, "refused", said)
                _say(bid, said, error=True, tid=task.get("id"))
                return True
            if answer.strip() == NO:
                said = "The earlier prediction is kept with its warning. No recalculation was started."
                _record(task, "kept", said)
                _say(bid, said)
                return True
            if answer.strip() != YES:
                said = "No recalculation was started: the answer did not choose either offered option."
                _record(task, "refused", said)
                _say(bid, said, error=True, tid=task.get("id"))
                return True
            parts = str(task.get("ref") or "").split(":")
            fid = parts[1] if len(parts) == 3 and parts[0] == CATEGORY else None
            f = db.q1("SELECT * FROM fits WHERE id=? AND business_id=?", (fid, bid)) if fid else None
            b = db.business(bid)
            notice = _notice(fid) if fid else None
            why = (_eligible(b or {}, f or {}, time.time()) if b and f else "this prediction is unavailable")
            if not why and (not isinstance(notice, dict) or _ref(fid, notice) != task.get("ref")):
                why = "the prediction's input revision changed or its warning is no longer current"
            if why:
                said = f"Recalculation was not started: {why}. The normal business flow continues."
                _record(task, "refused", said)
                _say(bid, said, error=True, tid=task.get("id"))
                return True
            _record(task, "starting", "The member requested recalculation with a fresh menu.", fit_id=fid)
            from . import orchestrator, p34_context
            if p34_context.uses_v3(b) and p34_context.mode(b) != "fresh":
                refreshed = p34_context.refresh(b, why="The member chose to recalculate a superseded prediction "
                                                "using the updated history.", by=who)
                if not isinstance(refreshed, dict) or not refreshed.get("ok"):
                    why = ((refreshed or {}).get("error") if isinstance(refreshed, dict) else None) or \
                        "a fresh P34 context could not be requested"
                    raise ValueError(why)
            b = db.business(bid) or {}
            why = _eligible(b, f, time.time())
            if why:
                raise ValueError(why)
            res = orchestrator.run_action(bid, "recompute", who=who, steer=(
                "The member chose recalculation because the prior prediction's history was superseded. "
                "Assemble the new menu using the corrected current history. Preserve the earlier prediction "
                "and proposal as history. This request grants no new trading permission; follow the member's "
                "existing trade and autopilot settings."))
            if not isinstance(res, dict) or not res.get("ok"):
                raise ValueError((res or {}).get("detail") if isinstance(res, dict) else "the new menu did not start")
            said = ("Recalculation started with a fresh menu; the earlier prediction remains in history. "
                    "Existing trade and autopilot settings still apply.")
            _record(task, "started", said, fit_id=fid, run_id=res.get("run_id"))
            _say(bid, said)
    except Exception as e:
        said = ("The recalculation request could not be completed. Check the current menu before trying again; "
                "the normal business flow continues.")
        try:
            _record(task, "failed", said, error=type(e).__name__)
        except Exception:
            pass
        _say(bid, said, error=True, tid=task.get("id"))
    return True


def _answer_hook(task: dict, answer: str) -> bool | dict:
    if task.get("category") != CATEGORY:
        return False
    _answer(task, answer)
    try:
        row = db.q1("SELECT routed FROM tasks WHERE id=?", (task.get("id"),)) or {}
        routed = db.jload(row.get("routed"), {}) or {}
        if isinstance(routed, dict) and routed.get("said"):
            return {"said": str(routed["said"])}
    except Exception:
        pass
    return {"said": "The recalculation request was handled; check the current menu before trying again."}


def register_hooks(hooks: list | None = None) -> None:
    if hooks is None:
        from . import app
        hooks = app.ANSWER_HOOKS
    if _answer_hook not in hooks:
        hooks.append(_answer_hook)
