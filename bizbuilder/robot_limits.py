"""Stop agent processes at reported spending limits, independently of slow fit polling."""
from __future__ import annotations

import threading

from . import codex_runner, db, events, pacing, prompts, safety

_lock = threading.Lock()
_wake = threading.Event()


def changed() -> None:
    _wake.set()


def hold_business(bid: str | None, reason: str) -> None:
    if not bid:
        return
    with db._write_lock:
        b = db.business(bid)
        if not b or b["status"] != "running":
            return
        senior = any(db.jload(r["meta"], {}).get("senior") for r in db.q(
            "SELECT meta FROM runs WHERE business_id=? AND kind='main' AND status='running'", (bid,)))
        if senior and safety.setting("robots_enabled"):
            return
        db.update_business(bid, status="limited", status_reason=reason)
        db.merge_meta(bid, robot_limit=True, robot_limit_caps=safety.caps_now())
    try:
        events.emit("supervisor", f"status → limited: {reason}", business_id=bid)
        events.state(bid, "business")
    except Exception:
        pass


def enforce() -> None:
    """Stop running agents; queued work stays queued until the controls permit it."""
    if not _lock.acquire(blocking=False):
        return
    try:
        for run in db.q("SELECT * FROM runs WHERE status='running' AND kind!='scheduler'"):
            cap = safety.run_cap(run)
            if cap:
                if codex_runner.stop_if_active(run["id"], cap):
                    events.emit("supervisor", cap, business_id=run["business_id"], run_id=run["id"])
                continue
            reason = safety.run_limit(run)
            paced = pacing.is_reason(reason)
            if not reason or not codex_runner.stop_for_limit(run["id"], reason, paced=paced):
                continue
            if paced:
                pacing.hold(run["business_id"], reason)
            else:
                hold_business(run["business_id"], reason)
            events.emit("supervisor", reason + " — robot stopped; unfinished work waits for the limit to clear",
                        business_id=run["business_id"], run_id=run["id"])
            events.state(run["business_id"], "business")
    finally:
        _lock.release()


def resumed_title(title: str) -> str:
    title = title or ""
    return title if title.endswith(" · resumed") else title + " · resumed"


def resume_stopped() -> None:
    """Queue interrupted work once, after its reader has recorded all final usage."""
    from . import orchestrator
    if not safety.setting("robots_enabled"):
        return
    with _lock:
        tracked = codex_runner.tracked()
        for run in db.q("SELECT * FROM runs WHERE status='stopped' AND meta LIKE '%\"limit_resume\": true%'"):
            if run["id"] in tracked or safety.run_limit(run, release=True):
                continue
            meta = db.jload(run["meta"], {})
            with db._write_lock:
                b = db.business(run["business_id"]) if run["business_id"] else None
                if b and b["status"] in orchestrator.HELD:
                    continue
                newer = orchestrator.last_main(b["id"]) if b and run["kind"] == "main" else None
                superseded = b and (b["stage"] != run["stage"] or (newer and newer["id"] != run["id"]))
                existing = any(db.jload(r["meta"], {}).get("limit_resume_of") == run["id"]
                               for r in db.q("SELECT meta FROM runs WHERE parent_run=?", (run["id"],)))
                review = (meta.get("senior") or {}).get("kind") == "review"
                held = not orchestrator.resumable(run)
                if not superseded and not existing and not review and not held:
                    keep = {k: meta[k] for k in ("member", "initiated_by", "compacted", "senior", "backfill", "correction",
                                                 "model_pin", "risk_step", "cap_credits",
                                                 "steer",
                                                 "portfolio_fix")
                            if k in meta}
                    keep["limit_resume_of"] = run["id"]
                    if keep.get("senior"):
                        from . import senior
                        fix = dict(keep["senior"])
                        fix["spent_before"] = float(fix.get("spent_before") or 0) + float(run["cost_usd"] or 0)
                        if fix.get("cap") and fix["spent_before"] >= float(fix["cap"]):
                            db.update("runs", "id", run["id"], {"meta": db.jdump({**meta, "limit_resume": False})})
                            if b:
                                senior.fallback(b, run, "its budget was used up before robots were switched off")
                            continue
                        if fix.get("cap") and senior.spent_today() >= senior.daily_cap():
                            continue
                        keep["senior"] = fix
                    head = pacing.WORDS["resumed_prompt"] if meta.get("paced_error") else \
                        "The robot limit cleared; continue the interrupted task."
                    prompt = head + "\n\n" + prompts.without_notes_block(run["prompt"])
                    codex_runner.new_run(run["business_id"], kind=run["kind"], role=run["role"],
                                         title=resumed_title(run["title"]), prompt=prompt, stage=run["stage"],
                                         thread_id=run["thread_id"], runtime=run["runtime"],
                                         parent_run=run["id"], meta=keep)
                db.update("runs", "id", run["id"], {"meta": db.jdump({**meta, "limit_resume": False})})
            if review:
                from . import senior
                threading.Thread(target=senior.after_review, args=(run, senior.LIMITED), daemon=True,
                                 name=f"review-end-{run['id']}").start()


class Monitor(threading.Thread):
    def __init__(self):
        super().__init__(daemon=True, name="robot-limits")
        self.stopping = threading.Event()

    def run(self):
        while not self.stopping.is_set():
            try:
                enforce()
                resume_stopped()
            except Exception as exc:
                events.emit("error", f"robot limit check failed: {type(exc).__name__}: {exc}")
            _wake.wait(1)
            _wake.clear()

    def close(self):
        self.stopping.set()
        changed()
        self.join(timeout=10)
