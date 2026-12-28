"""What the app says and does when a robot's model gives no answer (DESIGN.md section 6).

The app knows one provider behind its own robot, HyperC's: it waits minutes, then longer, and asks the member after four
hours. Here the model can be one of the member's own. Then that provider is named, never HyperC, and what only time or
the member can change (the daily limit, a refused key, an empty account) is waited for without a new try every few
minutes. `wake` ends such a wait, and `model_here` the one of a business that had no model to run on."""
from __future__ import annotations

import contextvars
import time
from typing import Any, Callable

LASTING = ("limit", "refused", "quota")               # the member or midnight ends these; the others end by themselves
LOOK_AGAIN_S = 3600.0                                 # a lasting one without a time of its own
WAIT = "own_wait"                                     # meta: {kind, model, chosen, first}: what a business waits for
# what the router says when this computer has no way to HyperC (models/router.py)
OFFLINE = "cannot be reached from this computer"
HYPERC = {"provider": "HyperC", "kind": "unreachable", "resume_at": None,
          "words": "HyperC cannot be reached. Check your internet connection. The robot tries again by itself."}

NO_MODEL = "No LLM credential"                        # how the app's reason begins when there is no model at all
FIXED = "I fixed it — continue"                       # its own question's first answer
MODEL_HERE_BY = "the HyperC supervisor (there is a model now)"

_run: contextvars.ContextVar[dict | None] = contextvars.ContextVar("hcb_community_run", default=None)


def _own_agent(rid: str | None) -> bool:
    """Codex, Claude Code or Grok on the member's own account: the app has the right words for those."""
    from bizbuilder import runtimes
    rt = runtimes.get(rid or "hyperc")
    return bool(rt and rt.own_account and not rt.usage)


def trouble(run: dict | None) -> dict | None:
    """{provider, kind, words, resume_at} of what keeps this run from its model, None when it is HyperC's provider."""
    run = run or {}
    model = str(run.get("model") or "")
    if _own_agent(run.get("runtime")):
        return None
    if not model.startswith("own/"):
        return HYPERC if OFFLINE in str(run.get("error") or "") else None
    from . import models
    from .models import registry
    said = models.trouble(model)
    if said:
        return said
    t = registry.find(model)
    name = t.name if t else "The model's provider"
    return {"provider": name, "kind": "unreachable", "resume_at": None,
            "words": f"{name} did not answer. The robot tries again by itself."}


# ---- the app's words

def words(app: Callable) -> Callable:
    def outage_words(rid: str | None) -> dict:
        t = None if _own_agent(rid) else trouble(_run.get())
        if t is None:
            return app(rid)
        return {"provider": t["provider"], "Provider": t["provider"], "costs": "this uses no retry allowance"}
    return outage_words


def error(app: Callable) -> Callable:
    def outage_error(rid: str) -> str:
        t = None if _own_agent(rid) else trouble(_run.get())
        return app(rid) if t is None else t["words"]
    return outage_error


def finish(app: Callable) -> Callable:
    def _finish(run_id: str, bid: str | None, code: int | None, st: dict, log_path: Any) -> None:
        from bizbuilder import db
        row = db.q1("SELECT runtime, model FROM runs WHERE id=?", (run_id,)) or {}
        told = _run.set({**row, "error": "\n".join(st.get("errors") or ())})
        try:
            app(run_id, bid, code, st, log_path)
        finally:
            _run.reset(told)
    return _finish


# ---- the waits

def _next(t: dict, n: int, now: float) -> float:
    from bizbuilder import orchestrator
    if t["kind"] in LASTING:
        at = float(t.get("resume_at") or 0)
        return at if at > now else now + LOOK_AGAIN_S
    steps = orchestrator.UPSTREAM_BACKOFF_MINUTES
    return now + steps[min(n, len(steps)) - 1] * 60


def _chosen(b: dict) -> str:
    from bizbuilder import robot_models
    return str(robot_models.resolve(b)["model"])


def main_run(app: Callable) -> Callable:
    def upstream_backoff(b: dict, run: dict | None = None) -> None:
        from bizbuilder import db
        told = _run.set(run)
        try:
            t = trouble(run)
            if t is not None:
                return _wait(b, run or {}, t)
            if b["meta"].get(WAIT):
                db.merge_meta(b["id"], **{WAIT: None})
            return app(b, run)
        finally:
            _run.reset(told)
    return upstream_backoff


def _wait(b: dict, run: dict, t: dict) -> None:
    """The app's upstream_backoff with this provider's words and times."""
    from bizbuilder import db, events, orchestrator
    m, now = b["meta"], time.time()
    n, since = orchestrator._outage_streak(int(m.get("upstream_failures") or 0), m.get("upstream_since"),
                                           m.get("upstream_last_at"), now)
    was = m.get(WAIT) if n > 1 and isinstance(m.get(WAIT), dict) else {}
    if was and (was.get("kind") in LASTING) != (t["kind"] in LASTING):
        n, since = 1, now                             # (hours at a limit are no hours without an answer)
    if t["kind"] not in LASTING and n > 1 and now - since >= orchestrator.UPSTREAM_GIVE_UP_S:
        return orchestrator._outage_lasted(b, run, n, since)
    at = _next(t, n, now)
    first = now + 60 * orchestrator.UPSTREAM_BACKOFF_MINUTES[min(n, len(orchestrator.UPSTREAM_BACKOFF_MINUTES)) - 1]
    db.merge_meta(b["id"], upstream_failures=n, upstream_retry_at=at, upstream_since=since, upstream_last_at=now,
                  **{WAIT: {"kind": t["kind"], "model": run.get("model"), "chosen": _chosen(b), "first": first}})
    events.emit("supervisor", t["words"], business_id=b["id"], run_id=run.get("id"))
    if b["status"] == "running":
        orchestrator.set_status(b["id"], "running", t["words"])
    if was.get("kind") != t["kind"]:                  # (once, not at every try)
        db.notify(b["id"], "warn", f"“{b['name']}”: {t['words']}")


def due(app: Callable) -> Callable:
    def _upstream_retry_due(b: dict) -> bool:
        """A wait also ends when the member chose another model for the business, or when what it waits for is over
        (looked at no sooner than the app's own first try would be)."""
        w, at = b["meta"].get(WAIT), float(b["meta"].get("upstream_retry_at") or 0)
        if at > time.time() and isinstance(w, dict) and _over(b, w):
            b["meta"]["upstream_retry_at"] = time.time()
        return app(b)
    return _upstream_retry_due


def _over(b: dict, w: dict) -> bool:
    from . import models
    if _chosen(b) != w.get("chosen"):
        return True
    return w.get("kind") in LASTING and time.time() >= float(w.get("first") or 0) and models.trouble(w["model"]) is None


def side_run(app: Callable) -> Callable:
    def side_outage_backoff(b: dict, run: dict) -> bool:
        from bizbuilder import db, orchestrator
        told = _run.set(run)
        try:
            waits, t = app(b, run), trouble(run)
        finally:
            _run.reset(told)
        if not waits or t is None or t["kind"] not in LASTING:
            return waits
        with db._write_lock:
            side = dict((db.business(b["id"]) or b)["meta"].get(orchestrator.UPSTREAM_SIDE) or {})
            e = next((e for e in side.values() if isinstance(e, dict) and e.get("run") == run["id"]), None)
            if e:
                again = int(e.get("n") or 0) > 1
                e["at"] = _next(t, 1, time.time())
                db.merge_meta(b["id"], **{orchestrator.UPSTREAM_SIDE: side})
        if e and not again:
            db.notify(b["id"], "warn", f"“{b['name']}”: {t['words']}")
        return waits
    return side_outage_backoff


def _of(run: dict | None, pid: str) -> bool:
    return str((run or {}).get("model") or "").startswith(f"own/{pid}/") and not _own_agent((run or {}).get("runtime"))


def wake(pid: str) -> None:
    """The member raised or removed the provider's limit, changed its key or address, or a test of it succeeded: what
    waits for it is tried at the supervisor's next look (every few seconds)."""
    from bizbuilder import db, orchestrator
    now = time.time()
    for b in db.businesses():
        if b["meta"].get("upstream_retry_at") and _of(orchestrator.last_main(b["id"]), pid):
            db.merge_meta(b["id"], upstream_retry_at=now)
        with db._write_lock:
            side = dict((db.business(b["id"]) or b)["meta"].get(orchestrator.UPSTREAM_SIDE) or {})
            late = [e for e in side.values() if isinstance(e, dict) and e.get("at")
                    and _of(db.q1("SELECT runtime, model FROM runs WHERE id=?", (e.get("run") or "",)), pid)]
            for e in late:
                e["at"] = now
            if late:
                db.merge_meta(b["id"], **{orchestrator.UPSTREAM_SIDE: side})
        _answer(b["id"], pid)


def _answer(bid: str, pid: str) -> None:
    """The question of a wait that ended after hours: its "Retry" is what the member just asked for."""
    from bizbuilder import codex_runner, db, events, orchestrator
    q, b = orchestrator.waited_question(bid), db.business(bid)
    if not q or q["title"] != orchestrator.UPSTREAM_GAVE_UP or not b or b["status"] != "needs_user" \
            or not _of(orchestrator._outage_question_run(q), pid):
        return
    by = orchestrator.OUTAGE_RECOVERED_BY
    if codex_runner.claim("UPDATE tasks SET status='answered', answer='Retry', answered_by=?, answer_seen=0, updated_at=? "
                          "WHERE id=? AND status='open'", (by, time.time(), q["id"])):
        orchestrator.act_on_answer(bid, q["title"], "Retry", who=by)
        events.state(bid, "tasks")


def model_here() -> None:
    """The member signed in, or added or chose a model of their own: the businesses that stopped for want of one go on.
    The app would let each of them wait until the member answers that it is fixed."""
    from bizbuilder import codex_runner, db, events, orchestrator, robot_models, runtimes

    from . import seams
    if not runtimes._ready_hyperc()[0]:
        return
    wanted = (NO_MODEL, seams.NONE_FITS, seams.UNFIT, seams.SIGNED_OUT.partition("}")[2])
    for q in db.q("SELECT id, business_id, title, body, category FROM tasks WHERE status='open' "
                  "AND category IN ('agent_runtime', 'robot_model')"):
        b = db.business(q["business_id"])
        if not b or not any(w in (q["body"] or "") for w in wanted) or robot_models.resolve(b)["state"] == "refused":
            continue
        said = FIXED if q["category"] == "agent_runtime" else robot_models.WORDS["plan_continue"]
        if not codex_runner.claim("UPDATE tasks SET status='answered', answer=?, answered_by=?, answer_seen=0, "
                                  "updated_at=? WHERE id=? AND status='open'", (said, MODEL_HERE_BY, time.time(), q["id"])):
            continue
        if b["status"] == "needs_user" and any(w in (b["status_reason"] or "") for w in wanted):
            orchestrator.act_on_answer(b["id"], q["title"], said, who=MODEL_HERE_BY)
        events.state(b["id"], "tasks")
