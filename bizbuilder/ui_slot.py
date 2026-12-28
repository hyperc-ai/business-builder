"""The member's own robot slot: robot work the member waits for on the page never queues behind background work."""
from __future__ import annotations

import json
import time
from collections.abc import Callable

from . import db, events

KEY = "ui_slots"
DEFAULT = 1
META = "ui_request"
RUN_META = "ui"
REQUEST_S = 3600
HOLD_START_S = 120
HOLD_S = 900
SIDE_KINDS = ("subtask", "publish")

WORDS = {
    "started": "the member waits on the page: “{title}” starts at once in the robot slot kept for the member ({why})",
    "asked": "the member asked for it: “{title}” starts ahead of the queue ({why})",
    "slots": "the robot slot kept for the member's own requests is busy with another one, and every other slot is "
             "busy too — it starts when one frees",
}


def only_start(r: dict | None) -> bool:
    """Run `r` is a UI run that was only to start (start_robot): a free regular slot does for it."""
    if not r:
        return False
    u = _meta(r).get(RUN_META)
    if isinstance(u, dict):
        return bool(u.get("start"))
    req = pending(r.get("business_id")) if r.get("status") == "queued" else None
    return bool(req and req.get("start") and _matches(req, r))


def slots() -> int:
    row = db.q1("SELECT value FROM settings WHERE key=?", (KEY,))
    if row is not None:
        try:
            return max(0, int(db.jload(row["value"], None)))
        except (TypeError, ValueError):
            pass
    return DEFAULT


def _meta(r: dict | None) -> dict:
    m = (r or {}).get("meta")
    if isinstance(m, dict):
        return m
    out = db.jload(m, {}) if m else {}
    return out if isinstance(out, dict) else {}


def request(bid: str, why: str, *, kind: str = "main", role: str = "", task: int | None = None,
            start: bool = False) -> dict:
    req = {"why": str(why), "at": time.time(), "kind": "main" if kind not in SIDE_KINDS else kind,
           "role": "" if kind not in SIDE_KINDS else str(role or ""), **({"task": int(task)} if task else {}),
           **({"start": True} if start else {})}
    db.merge_meta(bid, **{META: req})
    return req


def start_robot(bid: str, why: str, role: str, queue: Callable[[], str | None]) -> str | None:
    """The member's click that starts side robot `role`: `queue` queues it and gives its run id (None: not now; what it raises goes on)."""
    old = pending(bid)
    if old and (not old.get("start") or waiting(bid)):
        return queue()
    ours = request(bid, why, kind="subtask", role=role, start=True)
    rid = None
    try:
        rid = queue()
    finally:
        with db._write_lock:
            req = pending(bid)
            if not req or req.get("start") and not req.get("run"):
                if rid and db.q1("SELECT 1 FROM runs WHERE id=? AND status='queued'", (rid,)):
                    db.merge_meta(bid, **{META: {**ours, "run": rid}})
                elif req:
                    db.merge_meta(bid, **{META: None})
    return rid


def request_for_run(bid: str, why: str, run_id: str | None, *, task: int | None = None) -> dict:
    run = db.q1("SELECT kind, role FROM runs WHERE id=?", (run_id,)) if run_id else None
    kind = (run or {}).get("kind") or "main"
    return request(bid, why, kind=kind, role=(run or {}).get("role") or "", task=task)


def pending(bid: str | None, now: float | None = None) -> dict | None:
    """The business's request no run took yet, while it lasts (REQUEST_S), else None."""
    if not bid:
        return None
    row = db.q1(f"SELECT json_extract(meta, '$.{META}') u FROM businesses WHERE id=? AND json_valid(meta)", (bid,))
    req = db.jload((row or {}).get("u"), None) if row and row.get("u") else None
    if not isinstance(req, dict):
        return None
    try:
        at = float(req.get("at") or 0)
    except (TypeError, ValueError):
        return None
    return req if (time.time() if now is None else now) - at <= REQUEST_S else None


def _matches(req: dict, r: dict) -> bool:
    if req.get("run"):
        return r.get("id") == req["run"]
    if float(r.get("created_at") or 0) < float(req.get("at") or 0) - 1:
        return False
    if (req.get("kind") or "main") == "main":
        return r.get("kind") == "main"
    return r.get("kind") in SIDE_KINDS and (r.get("role") or "") == (req.get("role") or "")


def reason(r: dict | None, now: float | None = None) -> str:
    if not r or slots() <= 0:
        return ""
    now = time.time() if now is None else now
    st = r.get("status")
    u = _meta(r).get(RUN_META)
    if isinstance(u, dict):
        if u.get("done") or st not in ("queued", "running"):
            return ""
        try:
            since = float(u.get("started") or 0)
        except (TypeError, ValueError):
            since = 0.0
        if st == "running" and now - since > (HOLD_START_S if u.get("start") else HOLD_S):
            return ""
        return str(u.get("why") or "the member's request")
    if st != "queued":
        return ""
    req = pending(r.get("business_id"), now)
    return str(req.get("why") or "the member's request") if req and _matches(req, r) else ""


def waiting(bid: str) -> bool:
    """A run of the business's pending request is queued now (the robot that answers it has not started yet)."""
    req = pending(bid)
    if not req:
        return False
    return any(_matches(req, r) for r in db.q("SELECT id, kind, role, created_at FROM runs WHERE business_id=? AND "
                                              "status='queued'", (bid,)))


def started_at(bid: str, since: float) -> float | None:
    """When the UI run of business `bid` queued at or after `since` started (`started`), else None."""
    row = db.q1(f"SELECT MIN(json_extract(meta, '$.{RUN_META}.started')) s FROM runs WHERE business_id=? AND "
                f"created_at>=? AND json_valid(meta) AND json_extract(meta, '$.{RUN_META}.start') IS NULL",
                (bid, float(since) - 1))
    try:
        return float(row["s"]) if row and row.get("s") is not None else None
    except (TypeError, ValueError):
        return None


def started(r: dict, why: str, *, start: bool = False) -> None:
    """orchestrator.start_queued started UI run `r`: it keeps the UI slot (RUN_META) and its business's request is taken (a later run of it is no UI run)."""
    try:
        now = time.time()
        db.x(f"UPDATE runs SET meta=json_set(CASE WHEN json_valid(meta) THEN meta ELSE '{{}}' END, '$.{RUN_META}', "
             "json(?)) WHERE id=?", (json.dumps({"why": why, "started": now, **({"start": True} if start else {})}), r["id"]))
        bid = r.get("business_id")
        if bid:
            with db._write_lock:
                req = pending(bid, now)
                if req and _matches(req, r):
                    db.merge_meta(bid, **{META: None})
            events.emit("supervisor", WORDS["asked" if start else "started"].format(
                title=r.get("title") or "the robot", why=why), business_id=bid, run_id=r["id"])
    except Exception:
        pass


def done(bid: str) -> None:
    """The member has what they waited for (the page handed over): the business's UI runs count as regular runs from now on and its pending request is put away — the UI slot is free for the next request."""
    try:
        if pending(bid):
            db.merge_meta(bid, **{META: None})
        db.x(f"UPDATE runs SET meta=json_set(meta, '$.{RUN_META}.done', ?) WHERE business_id=? AND "
             f"status IN ('queued','running') AND json_valid(meta) AND json_type(meta, '$.{RUN_META}')='object'",
             (time.time(), bid))
    except Exception:
        pass


def cancel(bid: str) -> None:
    """Put away the business's pending request (nothing was answered after all)."""
    try:
        if pending(bid):
            db.merge_meta(bid, **{META: None})
    except Exception:
        pass


def settle(bid: str) -> None:
    try:
        req = pending(bid)
        if not req or waiting(bid):
            return
        working = db.q("SELECT id, kind, role FROM runs WHERE business_id=? AND status='running'", (bid,))
        if any(_matches({**req, "at": 0}, r) for r in working):
            db.merge_meta(bid, **{META: None})
    except Exception:
        pass
