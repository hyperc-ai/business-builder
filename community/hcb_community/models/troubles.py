"""What is wrong at a provider of the member's now, so that the app can name it (models.trouble): the newest failure that
outlasts its call, until a call succeeds or the member changes something. Kept in memory: after a restart the next call
finds out. The daily limit is looked up each time, since the member and midnight move it. (A limit without an end is a
plan's own.)"""
from __future__ import annotations

import sqlite3
import threading
import time
from typing import Any

from . import ledger

_lock = threading.Lock()
_now: dict[str, dict] = {}                      # provider id -> {provider, kind, words, resume_at}


def note(t: Any, e: Any) -> None:
    """A call to `t` (registry.Target) failed with `e` (wires.ProviderError)."""
    if e.kind:
        with _lock:
            _now[t.pid] = {"provider": t.name, "kind": e.kind, "words": e.words, "resume_at": e.resume_at}


def over(pid: str) -> None:
    if pid in _now:
        with _lock:
            _now.pop(pid, None)


def limit(t: Any) -> dict | None:
    """Today's limit is used up."""
    most = t.provider.get("daily_usd_limit")
    if not ledger.full(t.pid, most):
        return None
    return {"provider": t.name, "kind": "limit", "resume_at": ledger.next_midnight(),
            "words": f"Your daily limit for {t.name} (${most:g}) is used up. The robot goes on after midnight, or when "
                     "you raise the limit in Models."}


def of(t: Any) -> dict | None:
    try:
        spent = limit(t)
    except (sqlite3.Error, OSError):
        spent = None
    if spent:
        return spent
    e = _now.get(t.pid)
    if not e or e["kind"] == "limit" and e["resume_at"] or e["kind"] == "quota" and e["resume_at"] and e["resume_at"] <= time.time():
        return None
    return dict(e)
