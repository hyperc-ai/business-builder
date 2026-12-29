"""How far the cart robot is, on the portfolio's card."""
from __future__ import annotations

import math
import re
import time
from typing import Any

from . import db, events, secretscan

STEPS = ("access", "items", "availability")
STEP_LABELS = {"access": "Checking access to the market", "items": "Adding items",
               "availability": "Checking what can be bought", "ready": "Cart ready"}
WORDS = {"waiting": "Waiting for the robot to start", "starting": "The robot is starting",
         "working": "The robot is preparing the cart", "asked": "Asked", "started": "Started"}
FIELDS = ("step", "done", "of")
ONLY_CART = ("step, done, of: only a cart robot (a run of role cart_resize:<portfolio id>) reports them — leave out "
             "--step, --done and --of")
OF_MAX = 100_000
MESSAGE_MAX = 200
WRITE_S = 1.0


def portfolio_of(run_id: Any, bid: Any) -> int | None:
    """The portfolio whose cart run `run_id` of business `bid` prepares (its role `cart_resize:<id>`), else None."""
    from .sizing import CART_ROLE
    if not run_id or not bid:
        return None
    r = db.q1("SELECT role FROM runs WHERE id=? AND business_id=?", (run_id, bid))
    m = re.match(rf"^{CART_ROLE}:(\d+)$", (r or {}).get("role") or "")
    return int(m.group(1)) if m else None


def given(body: dict) -> list[str]:
    """Which of a cart robot's own fields `body` holds."""
    return [k for k in FIELDS if body.get(k) is not None]


def _checked(body: dict) -> tuple[dict, list[str]]:
    """The report in `body`, and every problem of it at once (the robot fixes them in one retry)."""
    from . import sizing
    errs: list[str] = []
    raw = body.get("pct")
    try:
        pct = math.nan if isinstance(raw, bool) else float(raw)
    except (TypeError, ValueError):
        pct = math.nan
    if not 0 <= pct <= 100:
        errs.append("pct: a number 0..100")
    step = body.get("step")
    if step is not None and step not in STEPS:
        errs.append(f"step: one of {', '.join(STEPS)}")
    done, of = body.get("done"), body.get("of")
    if (done is None) != (of is None):
        errs.append("done, of: give both or neither (--done 37 --of 110)")
    elif done is not None:
        if any(isinstance(v, bool) or not isinstance(v, int) for v in (done, of)):
            errs.append("done, of: whole numbers")
        elif not 0 <= done <= of <= OF_MAX:
            errs.append(f"done, of: 0 <= done <= of, and of at most {OF_MAX}")
    msg = body.get("message")
    if msg is not None and not isinstance(msg, str):
        errs.append("message: a text")
        msg = None
    msg = " ".join((msg or "").split())
    if len(msg) > MESSAGE_MAX:
        errs.append(f"message: at most {MESSAGE_MAX} characters")
    elif refused := secretscan.refusal(msg, "message"):
        errs.append(refused)
    return {"step": step, "done": done, "of": of, "pct": pct, "message": sizing.mask_cart_links(msg)}, errs


def report(b: dict, run_id: str, tid: int, body: dict) -> dict:
    """A cart robot's `hcb progress` for portfolio `tid`: checked, then `record`ed."""
    rec, errs = _checked(body)
    if errs:
        from .agent_api import Bad
        raise Bad(errs)
    record(b, run_id, tid, **rec)
    return {"ok": True}


def record(b: dict, run_id: str, tid: int, *, pct: float, message: str = "", step: str | None = None,
           done: int | None = None, of: int | None = None) -> bool:
    """Keep a (checked) report and tell the open pages."""
    from . import portfolio, sizing
    now = time.time()
    with db._write_lock:
        t = portfolio._row(tid)
        if not t or t["business_id"] != b["id"] or t["status"] not in portfolio.READY:
            return False
        old = t["meta"].get("cart_progress")
        old = old if isinstance(old, dict) and old.get("run_id") == run_id else None
        if old and step in (None, old.get("step")):
            step = old.get("step")
            if of is None:
                done, of = old.get("done"), old.get("of")
        rec = {"run_id": run_id, "step": step, "done": done, "of": of, "pct": pct, "message": message}
        if old and 0 <= now - float(old.get("at") or 0) < WRITE_S:
            complete = bool(of) and done == of and (old.get("done"), old.get("of")) != (done, of)
            if step == old.get("step") and not complete:
                return False
        t["meta"]["cart_progress"] = rec = {**rec, "at": now}
        db.x(f"UPDATE trades SET meta=json_set({sizing._meta_json()}, '$.cart_progress', json(?)) WHERE id=?",
             (db.jdump(rec), tid))
        db.x("UPDATE runs SET last_event_at=? WHERE id=?", (now, run_id))
    events.state(b["id"], "cart_progress", portfolio=tid, progress=card(t, b, sizing.cart_state(t, b)))
    return True


def _run(bid: str, tid: int) -> dict | None:
    from .sizing import CART_ROLE
    return db.q1("SELECT id, status, created_at, started_at FROM runs WHERE business_id=? AND role=? AND status IN "
                 "('queued','running') ORDER BY status='running' DESC, created_at DESC LIMIT 1",
                 (bid, f"{CART_ROLE}:{tid}"))


def _waits_since(t: dict, cs: dict) -> float | None:
    from . import sizing
    if cs["state"] not in ("none", "stale", "unknown") or cs.get("wait") == "blocked" or cs.get("simulated"):
        return None
    sc = t["meta"].get("size_cart")
    if not isinstance(sc, dict) or not sc.get("asked_at") or sc.get("for") != cs.get("sel"):
        return None
    if sizing.robot_refused(t):
        return None
    if cs["state"] == "unknown":
        b = db.business(t["business_id"])
        if not b or not sizing._may_run(b)[0]:
            return None
    return float(sc["asked_at"])


def view(t: dict, b: dict, cs: dict | None) -> dict | None:
    from . import portfolio, sizing
    if not cs or t["status"] not in portfolio.READY:
        return None
    t = portfolio._parse(t)
    run = rec = None
    if cs["state"] == "rebuilding":
        run = None if cs.get("exempt") else _run(b["id"], t["id"])
        if not run:
            return None
        running = run["status"] == "running"
        since = float((run["started_at"] if running else None) or run["created_at"])
        rec = t["meta"].get("cart_progress") if running else None
        rec = rec if isinstance(rec, dict) and rec.get("run_id") == run["id"] else None
        label, verb = WORDS["starting" if running else "waiting"], WORDS["started" if running else "asked"]
    else:
        since = _waits_since(t, cs)
        if since is None:
            return None
        label, verb = WORDS["waiting"], WORDS["asked"]
    rec = rec or {}
    step, done, of = rec.get("step"), rec.get("done"), rec.get("of")
    if rec:
        label = STEP_LABELS.get(step) or WORDS["working"]
    at = STEPS.index(step) if step in STEPS else -1
    steps = [{"key": k, "label": lb, "state": "done" if i < at else "now" if i == at else "next"}
             for i, (k, lb) in enumerate(STEP_LABELS.items())]
    frac = done / of if of else (float(rec["pct"]) / 100 if of is None and not step and rec.get("pct") else None)
    return {"label": label, "steps": steps, "done": done, "of": of, "frac": frac,
            "right": f"{done:,} of {of:,}" if of else "", "message": rec.get("message") or "",
            "sub": f"{verb} {sizing._ago(since)}", "run_id": run["id"] if run else None, "since": since,
            "since_label": verb}


def card(t: dict, b: dict, cs: dict | None) -> dict | None:
    """`view`, for the card and the signal: a failure gives None (and a line in the log), never a broken card."""
    try:
        return view(t, b, cs)
    except Exception as e:
        events.emit("error", f"portfolio #{t.get('id')}: the cart robot's progress could not be shown "
                             f"({type(e).__name__}: {str(e)[:200]})", business_id=b.get("id"))
        return None
