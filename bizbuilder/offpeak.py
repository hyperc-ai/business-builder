"""Background robot work waits for DeepSeek's off-peak hours, at half price."""
from __future__ import annotations

import os
import time

from . import db, events, llm

SETTING = "offpeak_background"
MAX_WAIT_S = 6 * 3600
_told: set[str] = set()


def _meta(r: dict | None) -> dict:
    m = (r or {}).get("meta")
    m = db.jload(m, {}) if isinstance(m, str) else m
    return m if isinstance(m, dict) else {}


def enabled() -> bool:
    """The setting `offpeak_background` (default on); HCB_OFFPEAK=off switches it off for the process (the tests: the real clock would make every start_queued test depend on the hour)."""
    if os.environ.get("HCB_OFFPEAK", "on") == "off":
        return False
    v = db.get_setting(SETTING, True)
    return v not in (False, 0, "0", "off", "false", "False")


def background(r: dict | None) -> bool:
    """Work nothing and nobody waits for: marked background (meta.offpeak) or a back-fill (meta.backfill), and not started by a person."""
    m = _meta(r)
    if not (m.get("offpeak") or m.get("backfill")):
        return False
    from . import pacing
    return not pacing.is_member_run({**(r or {}), "meta": m})


def _deepseek_priced(r: dict) -> bool:
    """The run's robot model is billed on DeepSeek's peak schedule (its runtime is the HyperC robot)."""
    from . import robot_models, runtimes
    b = db.business(r["business_id"]) if r.get("business_id") else None
    runtime = r.get("runtime") or (runtimes.effective(b) if b else "hyperc")
    if runtime != "hyperc":
        return False
    model = runtimes.hyperc_model(r, b)[0]
    e = robot_models.entry(model)
    peak = e.get("peak") if e else robot_models.BUILTIN.get(model, {}).get("peak")
    return peak == "deepseek"


def waits(r: dict | None, now: float | None = None) -> bool:
    try:
        now = time.time() if now is None else now
        if not r or r.get("status") not in (None, "queued") or not background(r):
            return False
        if not llm.is_peak(now) or now - float(r.get("created_at") or now) >= MAX_WAIT_S or not enabled():
            return False
        return _deepseek_priced(r)
    except Exception:
        return False


def until(now: float | None = None) -> float | None:
    """When the peak hours around `now` end (None off-peak)."""
    return llm.peak_end(now)


def words(now: float | None = None) -> str:
    end = until(now)
    at = time.strftime("%H:%M UTC", time.gmtime(end)) if end else "the peak hours end"
    return f"background work waits for DeepSeek's off-peak hours (half price) — it starts after {at}"


def note(r: dict, now: float | None = None) -> None:
    """One console line for a run start_queued keeps waiting (once per run and app process)."""
    if r["id"] in _told:
        return
    _told.add(r["id"])
    events.emit("supervisor", f"“{r.get('title') or r.get('role') or 'robot'}” {words(now)}",
                business_id=r.get("business_id"), run_id=r["id"])
