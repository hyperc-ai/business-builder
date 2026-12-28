"""Which robot runs may wait for a cheaper provider tier (the hub's X-HCB-Queue: allow)."""
from __future__ import annotations

import time

from . import db

HEADER, ALLOW = "X-HCB-Queue", "allow"
IDLE_TIMEOUT_MS = 780_000
STALL_MIN_MINUTES = 14
BACKGROUND_ROLES = ("scheme", "memory", "refresh_status", "costs",
                    "process")
REASONS = ("member", "fast_business", "main", "event", "slots", "stall_guard", "unknown", "background")


def _meta(run: dict | None) -> dict:
    m = (run or {}).get("meta")
    m = db.jload(m, {}) if isinstance(m, str) else m
    return m if isinstance(m, dict) else {}


def decide(run: dict | None, b: dict | None, now: float | None = None) -> tuple[bool, str]:
    """(this run's LLM calls may wait in a provider's queue, why — one of REASONS)."""
    try:
        return _decide(run or {}, b, time.time() if now is None else now)
    except Exception:
        return False, "unknown"


def waiting_now(but: str | None = None) -> int:
    """Running runs launched in waiting mode (runs.meta.queue.waits), `but` this one."""
    row = db.q1("SELECT COUNT(*) n FROM runs WHERE status='running' AND json_valid(meta) AND "
                "json_extract(meta, '$.queue.waits')=1 AND id!=?", (but or "",))
    return int((row or {}).get("n") or 0)


def _decide(run: dict, b: dict | None, now: float) -> tuple[bool, str]:
    from . import calc_budget, orchestrator, pacing
    if pacing.is_member_run(run):
        return False, "member"
    if not b:
        return False, "unknown"
    if calc_budget.high_frequency(b):
        return False, "fast_business"
    if run.get("kind") == "main":
        return False, "main"
    meta = _meta(run)
    listed = str(run.get("role") or "").split(":", 1)[0] in BACKGROUND_ROLES
    if run.get("kind") != "subtask" or not (listed or meta.get("backfill") or meta.get("correction")):
        return False, "event"
    try:
        stall = float(db.get_setting("stall_minutes", 15) or 0)
    except (TypeError, ValueError):
        stall = 0.0
    if stall < STALL_MIN_MINUTES:
        return False, "stall_guard"
    if orchestrator.robot_slots() < 2 or waiting_now(run.get("id")) >= 1:
        return False, "slots"
    return True, "background"
