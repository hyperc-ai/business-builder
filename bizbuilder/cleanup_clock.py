"""Persist cleanup attempts separately from success, with bounded retries after failure or interruption."""
from __future__ import annotations

import time

from . import db

RETRY_SECONDS = (15 * 60, 30 * 60, 60 * 60, 2 * 3600)


def state(key: str) -> dict:
    saved = db.get_setting(key, {})
    return saved if isinstance(saved, dict) else {}


def retry_due(key: str, now: float) -> bool:
    at = state(key).get("next_retry_at")
    return bool(at and now >= float(at))


def waiting(key: str, now: float) -> bool:
    at = state(key).get("next_retry_at")
    return bool(at and now < float(at))


def start(key: str, now: float | None = None) -> None:
    now = time.time() if now is None else now
    db.set_setting(key, {**state(key), "last_attempt_at": now, "next_retry_at": now + RETRY_SECONDS[0]})


def finish(key: str, error: str = "", now: float | None = None) -> None:
    now = time.time() if now is None else now
    old = state(key)
    if error:
        failures = int(old.get("failures") or 0) + 1
        db.set_setting(key, {**old, "failures": failures, "last_error": error[:500],
                             "next_retry_at": now + RETRY_SECONDS[min(failures - 1, len(RETRY_SECONDS) - 1)]})
    else:
        db.set_setting(key, {**old, "last_success_at": now, "next_retry_at": None,
                             "failures": 0, "last_error": ""})
