from __future__ import annotations

import datetime as dt
import json
import math
import pathlib
import re
import statistics
import time
import zoneinfo
from typing import Any

from fastapi import APIRouter, Body, HTTPException, Request

from . import db, events, llm, safety, scheduler_scripts, schemas
from . import workflow_schema

router = APIRouter()

DAYS = ("mon", "tue", "wed", "thu", "fri", "sat", "sun")
SHORTHANDS = {"daily": DAYS, "weekdays": DAYS[:5], "weekends": DAYS[5:]}
KINDS = ("open", "close", "cutoff", "settlement", "catalog_update", "auction", "delivery", "closed", "custom")
KIND_LABELS = {"open": "Market opens", "close": "Market close", "cutoff": "Order cut-off",
               "settlement": "Settlement", "catalog_update": "Catalogue update", "auction": "Auction",
               "delivery": "Delivery", "closed": "Market closed (holiday)", "custom": "Other event"}
PHASES = ("fetch", "match", "assemble", "validate", "fit", "execute")
ORDER = ("queue",) + PHASES
ROBOT_PHASES = ("queue", "fetch", "match", "assemble", "validate")
PHASE_LABELS = {"queue": "Waiting for a robot", "fetch": "Fetch the offers", "match": "Match",
                "assemble": "Assemble the menu", "validate": "Validate", "fit": "P34 fit",
                "execute": "Prepare the portfolio", "place": "You place it", "build": "Build the menu"}
SOURCE_WORDS = {"measured": "measured", "schedule": "your estimate", "default": "a first guess",
                "actual": "what happened"}
TOP_KEYS = ("timezone", "runs", "events", "estimates", "place_minutes", "menu_valid_minutes", "notes")
RUN_KEYS = ("id", "name", "days", "at", "every", "anchor", "anchor_date", "deadline_event", "expires_event", "enabled",
            "notes")
EVENT_KEYS = ("id", "name", "kind", "days", "date", "at", "duration_minutes", "notes")
ID_RE = re.compile(r"[a-z0-9_-]{1,40}")
HM_RE = re.compile(r"([01]?\d|2[0-3]):([0-5]\d)")
DATE_RE = re.compile(r"\d{4}-\d{2}-\d{2}")
MAX_RUNS, MAX_EVENTS = 24, 60
KEYS_ECHOED = 10
NAME_MAX, NOTES_MAX, NOTE_MAX, TEXT_MAX = 80, 2000, 500, 2000
EVERY_MIN, EVERY_MAX = 15.0, 1440.0
DURATION_MAX = 10080
ESTIMATE_MAX = 86400
PLACE_MAX = 1440
VALID_MIN, VALID_MAX = 5, 10080
OCCURRENCES_MAX = 2000
HOURS_MIN, HOURS_MAX = 1, 168
START_MIN, START_MAX = 946684800, 4102444800

DEFAULT_ESTIMATES = {"queue": 60, "fetch": 600, "match": 300, "assemble": 600, "validate": 180, "fit": 1800,
                     "execute": 900}
DEFAULT_PLACE_MINUTES = 15
MEASURED_MIN_N, P90_MIN_N = 3, 5
STAMP_MIN_S = 1.0
SOURCE_RANK = {"default": 0, "schedule": 1, "measured": 2}

MISSED_AFTER_S = 3600
FIT_HANDOFF_WAIT_S = 600
LATE_RULE = "unless the next scheduled menu is due, or nearer than a menu takes to assemble, by then"
LATE_RULE_NOW = "unless the next scheduled menu is nearer than a menu takes to assemble"
SHORT_PAUSES = ("resources",)
STARTED_AT = time.time()
CADENCE_STAGES = ("execute", "monitor")
LOG_KEEP = 30
ACTION_LABELS = {"fired": "Started", "notified": "Notified you", "skipped": "Skipped", "missed": "Missed",
                 "failed": "Could not start"}
BY_LABELS = {"member": "by you", "chat": "by you (from the chat)", "robot": "by the robot",
             "variant": "copied for this variant", "restore": "restored by you"}
MEMBER_MADE = ("member", "chat", "restore")

CATEGORY = "schedule"
QUESTION_ANSWERED = "schedule_question_answered"
QUESTION_TITLE = "When should the next menu be assembled?"
OPT_DAILY, OPT_10H, OPT_TAB = "Every day", "Every 10 hours", "I'll set it on the Schedule tab"
QUESTION_OPTIONS = [OPT_DAILY, OPT_10H, OPT_TAB]
QUESTION_BODY = ("The business is operating, but nothing schedules its next menu: no schedule and no cadence. "
                 "Pick a rhythm below (menus then start by themselves), or set exact times, market events and "
                 "deadlines on the Schedule tab.")
COPY_NOTE = "copied — enable the runs you want"

EXAMPLE = {
    "timezone": "America/New_York",
    "runs": [{"id": "preclose", "name": "Pre-close menu", "days": ["mon", "tue", "wed", "thu", "fri"], "at": "14:30",
              "deadline_event": "close", "expires_event": "close", "enabled": True,
              "notes": "catalogue updates at 13:00"},
             {"id": "every10h", "name": "Every 10 hours", "every": "10h", "anchor": "06:00",
              "anchor_date": "2026-10-05", "enabled": True,
              "notes": "10-hour sessions: one grid from Mon 5 Oct 06:00, not restarting each day"}],
    "events": [{"id": "close", "name": "Market close", "kind": "close", "days": ["mon", "tue", "wed", "thu", "fri"],
                "at": "16:00"},
               {"id": "holiday", "name": "Exchange holiday", "kind": "closed", "date": "2026-11-26", "at": "00:00",
                "duration_minutes": 1440}],
    "estimates": {"fetch": 600, "fit": 1800},
    "place_minutes": 15,
    "menu_valid_minutes": 120,
    "notes": "why this schedule",
}
RULES = ("timezone: an IANA name (America/New_York). runs (at most 24): id [a-z0-9_-], name, and EITHER days "
         "(mon..sun, or daily / weekdays / weekends) + at (HH:MM, 24 h) OR every (15m..24h) + optional anchor "
         "(HH:MM; an every run restarts at its anchor each local day, at midnight without one, so every 10h from "
         "06:00 is 06:00 and 16:00 each day) + optional anchor_date (YYYY-MM-DD: the run then never restarts — one "
         "grid through that day's anchor, across days: every 10h from 02:00 on 2026-10-05 is 02:00, 12:00, 22:00, "
         "08:00 the next day …; use it for sessions that do not repeat daily); optional "
         "deadline_event / expires_event (an event id), enabled (true/false), notes. events (at most 60): id, name, "
         "kind (one of " + ", ".join(KINDS) + "), EITHER days + at OR date (YYYY-MM-DD) + at, optional "
         "duration_minutes (0..10080), notes. estimates: seconds per step (fetch, match, assemble, validate, fit, "
         "execute; 0..86400). place_minutes 0..1440, menu_valid_minutes 5..10080, notes. Unknown keys are refused.")



def _valid_tz(name: Any) -> bool:
    if not isinstance(name, str) or not name.strip() or len(name) > 64:
        return False
    try:
        zoneinfo.ZoneInfo(name.strip())
        return True
    except (zoneinfo.ZoneInfoNotFoundError, ValueError, TypeError, OSError):
        return False


def _num(v: Any) -> float | None:
    if isinstance(v, bool) or not isinstance(v, (int, float)):
        return None
    try:
        f = float(v)
    except OverflowError:
        return None
    return f if math.isfinite(f) else None


def _present(v: Any) -> bool:
    return v is not None and v != "" and v != []


def _days(v: Any) -> list[str] | None:
    items = [v] if isinstance(v, str) else v
    if not isinstance(items, list) or not items:
        return None
    out: set[str] = set()
    for d in items:
        if not isinstance(d, str):
            return None
        d = d.strip().lower()
        if d in SHORTHANDS:
            out.update(SHORTHANDS[d])
        elif d in DAYS:
            out.add(d)
        else:
            return None
    return [d for d in DAYS if d in out]


def _every_minutes(v: Any) -> float | None:
    if isinstance(v, bool) or v is None or v == "" or not isinstance(v, (str, int, float)):
        return None
    try:
        per = scheduler_scripts.parse_every(v)
    except (TypeError, ValueError, OverflowError):
        return None
    return per if per is not None and math.isfinite(per) else None


def _text(errs: list[str], where: str, v: Any, limit: int, *, required: bool = False) -> None:
    if v is None and not required:
        return
    if not isinstance(v, str) or (required and not v.strip()):
        errs.append(f"{where}: {'required, ' if required else ''}text up to {limit} characters")
    elif len(v) > limit:
        errs.append(f"{where}: at most {limit} characters (got {len(v)})")


def _check_id(errs: list[str], where: str, v: Any, seen: set) -> None:
    if not isinstance(v, str) or not ID_RE.fullmatch(v):
        errs.append(f"{where}.id: 1–40 lowercase letters, digits, - or _ (e.g. preclose; got {schemas.short(v)})")
    elif v in seen:
        errs.append(f"{where}.id: “{v}” is used twice — ids are unique")
    else:
        seen.add(v)


def _check_hm(errs: list[str], where: str, v: Any) -> None:
    if not isinstance(v, str) or not HM_RE.fullmatch(v.strip()):
        errs.append(f"{where}: a time as HH:MM (24 h), e.g. 14:30 (got {schemas.short(v)})")


def _is_date(v: Any) -> bool:
    if not isinstance(v, str) or not DATE_RE.fullmatch(v.strip()):
        return False
    try:
        dt.date.fromisoformat(v.strip())
    except ValueError:
        return False
    return True


def _check_run(errs: list[str], i: int, r: Any, seen: set, event_ids: list[str]) -> None:
    w = f"runs[{i}]"
    if not isinstance(r, dict):
        errs.append(f"{w}: an object with id, name and days + at or every")
        return
    errs += schemas.cap_errors([f"{w}: unknown key {schemas.short(k)} (allowed: {', '.join(RUN_KEYS)})" for k in r
                                if k not in RUN_KEYS], KEYS_ECHOED)
    _check_id(errs, w, r.get("id"), seen)
    _text(errs, f"{w}.name", r.get("name"), NAME_MAX, required=True)
    has_days, has_every = _present(r.get("days")), _present(r.get("every"))
    if has_days and has_every:
        errs.append(f"{w}: either days + at, or every (+ anchor) — not both")
    elif has_days:
        if _days(r["days"]) is None:
            errs.append(f"{w}.days: a list of mon…sun, or daily / weekdays / weekends "
                        f"(got {schemas.short(r['days'])})")
        _check_hm(errs, f"{w}.at", r.get("at"))
        for k in ("anchor", "anchor_date"):
            if _present(r.get(k)):
                errs.append(f"{w}.{k}: only with every — a days run starts at its `at`")
    elif has_every:
        per = _every_minutes(r["every"])
        if per is None or not EVERY_MIN <= per <= EVERY_MAX:
            errs.append(f"{w}.every: from 15m to 24h, e.g. 10h or 90m — it restarts at its anchor each day, or keeps "
                        f"one grid across days with an anchor_date (got {schemas.short(r['every'])})")
        if _present(r.get("anchor")):
            _check_hm(errs, f"{w}.anchor", r["anchor"])
        if _present(r.get("anchor_date")) and not _is_date(r["anchor_date"]):
            errs.append(f"{w}.anchor_date: a date as YYYY-MM-DD, e.g. 2026-10-05 — the day of one of the grid's "
                        f"times (got {schemas.short(r['anchor_date'])})")
        if _present(r.get("at")):
            errs.append(f"{w}.at: only with days — an every run starts at its anchor")
    else:
        errs.append(f"{w}: when does it run? Give days + at (e.g. weekdays at 14:30) or every (e.g. 10h)")
    for k in ("deadline_event", "expires_event"):
        v = r.get(k)
        if v not in (None, "") and (not isinstance(v, str) or v not in event_ids):
            errs.append(f"{w}.{k}: {schemas.short(v)} is not an event id of this schedule"
                        + (f" (events: {', '.join(event_ids)})" if event_ids else " (it has no events)"))
    if r.get("enabled") is not None and not isinstance(r["enabled"], bool):
        errs.append(f"{w}.enabled: true or false")
    _text(errs, f"{w}.notes", r.get("notes"), NOTES_MAX)


def _check_event(errs: list[str], i: int, e: Any, seen: set) -> None:
    w = f"events[{i}]"
    if not isinstance(e, dict):
        errs.append(f"{w}: an object with id, name, kind and days + at or date + at")
        return
    errs += schemas.cap_errors([f"{w}: unknown key {schemas.short(k)} (allowed: {', '.join(EVENT_KEYS)})" for k in e
                                if k not in EVENT_KEYS], KEYS_ECHOED)
    _check_id(errs, w, e.get("id"), seen)
    _text(errs, f"{w}.name", e.get("name"), NAME_MAX, required=True)
    if e.get("kind") not in KINDS:
        errs.append(f"{w}.kind: one of {', '.join(KINDS)} (got {schemas.short(e.get('kind'))})")
    has_days, has_date = _present(e.get("days")), _present(e.get("date"))
    if has_days and has_date:
        errs.append(f"{w}: either days or date — not both")
    elif has_days:
        if _days(e["days"]) is None:
            errs.append(f"{w}.days: a list of mon…sun, or daily / weekdays / weekends "
                        f"(got {schemas.short(e['days'])})")
    elif has_date:
        ok = isinstance(e["date"], str) and bool(DATE_RE.fullmatch(e["date"]))
        if ok:
            try:
                dt.date.fromisoformat(e["date"])
            except ValueError:
                ok = False
        if not ok:
            errs.append(f"{w}.date: a date as YYYY-MM-DD, e.g. 2026-11-26 (got {schemas.short(e['date'])})")
    else:
        errs.append(f"{w}: when is it? Give days + at, or date (YYYY-MM-DD) + at")
    _check_hm(errs, f"{w}.at", e.get("at"))
    if _present(e.get("duration_minutes")):
        v = _num(e["duration_minutes"])
        if v is None or not 0 <= v <= DURATION_MAX:
            errs.append(f"{w}.duration_minutes: minutes from 0 to {DURATION_MAX}")
    _text(errs, f"{w}.notes", e.get("notes"), NOTES_MAX)


def validate(doc: Any) -> list[str]:
    """Every problem of a schedule document at once (empty = accepted): the member's editor, the robot's `hcb schedule set` and the chat's proposal all fix everything in one retry."""
    if not isinstance(doc, dict):
        return ["the schedule must be a JSON object with timezone, runs and events (see `hcb schedule show`)"]
    errs = schemas.cap_errors([f"unknown key {schemas.short(k)} (allowed: {', '.join(TOP_KEYS)})" for k in doc
                               if k not in TOP_KEYS], KEYS_ECHOED)
    if not _valid_tz(doc.get("timezone")):
        errs.append(f"timezone: an IANA time zone such as America/New_York or Europe/London "
                    f"(got {schemas.short(doc.get('timezone'))})")
    runs = [] if doc.get("runs") is None else doc["runs"]
    evs = [] if doc.get("events") is None else doc["events"]
    if not isinstance(runs, list):
        errs.append("runs: a list of runs (it may be empty)")
        runs = []
    elif len(runs) > MAX_RUNS:
        errs.append(f"runs: at most {MAX_RUNS} (got {len(runs)})")
        runs = runs[:MAX_RUNS]
    if not isinstance(evs, list):
        errs.append("events: a list of market events (it may be empty)")
        evs = []
    elif len(evs) > MAX_EVENTS:
        errs.append(f"events: at most {MAX_EVENTS} (got {len(evs)})")
        evs = evs[:MAX_EVENTS]
    event_ids = [e["id"] for e in evs if isinstance(e, dict) and isinstance(e.get("id"), str)
                 and ID_RE.fullmatch(e["id"])]
    seen: set[str] = set()
    for i, r in enumerate(runs):
        _check_run(errs, i, r, seen, event_ids)
    seen = set()
    for i, e in enumerate(evs):
        _check_event(errs, i, e, seen)
    est = doc.get("estimates")
    if est is not None:
        if not isinstance(est, dict):
            errs.append(f"estimates: an object of seconds per step ({', '.join(PHASES)})")
        else:
            errs += schemas.cap_errors([f"estimates: unknown step {schemas.short(k)} (steps: {', '.join(PHASES)})"
                                        for k in est if k not in PHASES], KEYS_ECHOED)
            for k, v in est.items():
                if k in PHASES and (_num(v) is None or not 0 <= _num(v) <= ESTIMATE_MAX):
                    errs.append(f"estimates.{k}: seconds from 0 to {ESTIMATE_MAX} (got {schemas.short(v)})")
    for k, lo, hi in (("place_minutes", 0, PLACE_MAX), ("menu_valid_minutes", VALID_MIN, VALID_MAX)):
        if _present(doc.get(k)) and (_num(doc[k]) is None or not lo <= _num(doc[k]) <= hi):
            errs.append(f"{k}: minutes from {lo} to {hi} (got {schemas.short(doc[k])})")
    _text(errs, "notes", doc.get("notes"), NOTES_MAX)
    return schemas.cap_errors(errs)


def _every_text(v: Any) -> str:
    per = _every_minutes(v) or 0.0
    return f"{per / 60:g}h" if per % 60 == 0 else f"{per:g}m"


def normalise(doc: dict) -> dict:
    out = {k: v for k, v in json.loads(json.dumps(doc)).items() if _present(v) and v != {}}
    out["timezone"] = out["timezone"].strip()
    out["runs"] = out.get("runs") or []
    out["events"] = out.get("events") or []
    for item in out["runs"] + out["events"]:
        for k in [k for k, v in item.items() if not _present(v)]:
            del item[k]
        if isinstance(item.get("name"), str):
            item["name"] = item["name"].strip()
        if item.get("days") is not None:
            item["days"] = _days(item["days"])
        if item.get("every") is not None:
            item["every"] = _every_text(item["every"])
        for k in ("at", "anchor"):
            if isinstance(item.get(k), str):
                h, m = item[k].strip().split(":")
                item[k] = f"{int(h):02d}:{m}"
        if isinstance(item.get("anchor_date"), str):
            item["anchor_date"] = item["anchor_date"].strip()
    for r in out["runs"]:
        r["enabled"] = r.get("enabled", True)
    for item in [out, *out["events"]]:
        for k in ("place_minutes", "menu_valid_minutes", "duration_minutes"):
            if k in item:
                item[k] = _whole(item[k])
    if "estimates" in out:
        out["estimates"] = {k: _whole(v) for k, v in out["estimates"].items()}
    return out


def _whole(v: Any) -> Any:
    f = _num(v)
    return int(f) if f is not None and f.is_integer() else v


def _canon(doc: dict | None) -> str:
    return json.dumps(doc, sort_keys=True, separators=(",", ":"), ensure_ascii=False) if doc else ""



def _newest(bid: str) -> dict | None:
    return db.q1("SELECT id, doc, created_at, created_by, note FROM schedule_versions WHERE business_id=? "
                 "ORDER BY id DESC LIMIT 1", (bid,))


def _version_no(bid: str, vid: int) -> int:
    return int((db.q1("SELECT COUNT(*) n FROM schedule_versions WHERE business_id=? AND id<=?", (bid, vid))
                or {}).get("n") or 0)


def current(bid: str) -> dict | None:
    """The saved schedule (newest version): {id, business_id, doc, created_at, created_by, note}, or None."""
    row = _newest(bid)
    return {**row, "business_id": bid, "doc": db.jload(row["doc"], {})} if row else None


def history(bid: str, limit: int = 20) -> list[dict]:
    rows = db.q("SELECT id, doc, created_at, created_by, note FROM schedule_versions WHERE business_id=? "
                "ORDER BY id DESC LIMIT ?", (bid, int(limit)))
    if not rows:
        return []
    total = _version_no(bid, rows[0]["id"])
    tz = _tz(db.jload(rows[0]["doc"], {}))
    out = []
    for i, r in enumerate(rows):
        n = total - i
        by = BY_LABELS.get(r["created_by"], f"by {r['created_by']}")
        out.append({"id": r["id"], "version": n, "created_at": r["created_at"], "created_by": r["created_by"],
                    "note": r["note"], "current": i == 0,
                    "label": f"Version {n} · {by} · {_fmt_day(r['created_at'], tz)}"
                             + (f" — {r['note']}" if r["note"] else "")})
    return out


def _default_tz() -> str:
    row = db.q1("SELECT doc FROM schedule_versions ORDER BY id DESC LIMIT 1")
    tz = (db.jload((row or {}).get("doc"), {}) or {}).get("timezone")
    return tz.strip() if _valid_tz(tz) else "UTC"


def _cadence_doc(b: dict) -> dict | None:
    if not scheduler_scripts.parse_every(b.get("cadence") or ""):
        return None
    return {"timezone": _default_tz(), "events": [],
            "runs": [{"id": "cadence", "name": f"Every {b['cadence']}", "every": b["cadence"], "enabled": True}]}


def _effective(b: dict) -> tuple[dict | None, str, dict | None]:
    row = _newest(b["id"])
    if row:
        return db.jload(row["doc"], {}), "schedule", row
    doc = _cadence_doc(b)
    return (doc, "cadence", None) if doc else (None, "none", None)


def effective(b: dict) -> tuple[dict | None, str]:
    doc, source, _row = _effective(b)
    return doc, source



def _tz(doc: dict | None) -> zoneinfo.ZoneInfo:
    name = (doc or {}).get("timezone")
    return zoneinfo.ZoneInfo(name.strip()) if _valid_tz(name) else zoneinfo.ZoneInfo("UTC")


def _secs(hm: str) -> int:
    h, m = hm.strip().split(":")
    return int(h) * 3600 + int(m) * 60


def _instant(day: dt.date, sec_of_day: float, tz: zoneinfo.ZoneInfo) -> float:
    """The unix time of a local wall-clock time."""
    naive = dt.datetime(day.year, day.month, day.day) + dt.timedelta(seconds=sec_of_day)
    ts = naive.replace(tzinfo=tz, fold=0).timestamp()
    if dt.datetime.fromtimestamp(ts, tz).replace(tzinfo=None) == naive:
        return ts
    lo, hi = int(naive.replace(tzinfo=tz, fold=1).timestamp()), int(math.ceil(ts))
    while lo < hi:
        mid = (lo + hi) // 2
        if dt.datetime.fromtimestamp(mid, tz).replace(tzinfo=None) >= naive:
            hi = mid
        else:
            lo = mid + 1
    return float(lo)


def _local_days(start: float, end: float, tz: zoneinfo.ZoneInfo) -> list[dt.date]:
    d0 = dt.datetime.fromtimestamp(start, tz).date() - dt.timedelta(days=1)
    d1 = dt.datetime.fromtimestamp(end, tz).date() + dt.timedelta(days=1)
    return [d0 + dt.timedelta(days=i) for i in range((d1 - d0).days + 1)]


def _run_times(r: dict, day: dt.date) -> list[float]:
    """Seconds after local midnight at which run `r` fires on `day`: its `at` on its days, or every `every` from its anchor (midnight without one) until the day ends — the next day restarts at the anchor."""
    if r.get("days") is not None:
        return [_secs(r["at"])] if r.get("at") and DAYS[day.weekday()] in (_days(r["days"]) or []) else []
    per = _every_minutes(r.get("every"))
    if not per or per <= 0:
        return []
    t, out = float(_secs(r["anchor"]) if r.get("anchor") else 0), []
    while t < 86400 and len(out) < 1440:
        out.append(t)
        t += per * 60
    return out


def _grid(r: dict) -> bool:
    """An `every` run with an anchor date: one grid across days, never restarting at its anchor."""
    return r.get("days") is None and r.get("every") is not None and _is_date(r.get("anchor_date"))


def _grid_times(r: dict, tz: zoneinfo.ZoneInfo, start: float, end: float) -> list[float]:
    per = (_every_minutes(r.get("every")) or 0) * 60
    if per <= 0:
        return []
    ref = _instant(dt.date.fromisoformat(str(r["anchor_date"]).strip()),
                   _secs(r["anchor"]) if r.get("anchor") else 0, tz)
    k, out = math.ceil((start - ref) / per), []
    while len(out) < OCCURRENCES_MAX:
        at = ref + k * per
        if at >= end:
            break
        if at >= start:
            out.append(at)
        k += 1
    return out


def _run_occ(doc: dict | None, start: float, end: float) -> list[dict]:
    if not doc:
        return []
    tz, out, seen = _tz(doc), [], set()
    runs = [r for r in doc.get("runs") or [] if isinstance(r, dict) and r.get("enabled", True)]
    for r in [r for r in runs if _grid(r)]:
        out += [{"run_id": r.get("id"), "name": r.get("name") or r.get("id"), "at": at}
                for at in _grid_times(r, tz, start, end)]
    runs = [r for r in runs if not _grid(r)]
    for day in _local_days(start, end, tz) if runs else []:
        for r in runs:
            for s in _run_times(r, day):
                at = _instant(day, s, tz)
                if start <= at < end and (r.get("id"), at) not in seen:
                    seen.add((r.get("id"), at))
                    out.append({"run_id": r.get("id"), "name": r.get("name") or r.get("id"), "at": at})
    out.sort(key=lambda o: o["at"])
    return out


def _event_occ(doc: dict | None, start: float, end: float) -> list[dict]:
    if not doc:
        return []
    tz, out = _tz(doc), []
    evs = [e for e in doc.get("events") or [] if isinstance(e, dict) and e.get("at")]
    longest = max([float(e.get("duration_minutes") or 0) for e in evs] or [0]) * 60
    for day in _local_days(start - longest, end, tz) if evs else []:
        for e in evs:
            if e.get("date") is not None:
                if e["date"] != day.isoformat():
                    continue
            elif DAYS[day.weekday()] not in (_days(e.get("days")) or []):
                continue
            at = _instant(day, _secs(e["at"]), tz)
            dur = float(e.get("duration_minutes") or 0) * 60
            if at < end and (at >= start or (dur and at + dur > start)):
                out.append({"event_id": e.get("id"), "name": e.get("name") or e.get("id"), "kind": e.get("kind"),
                            "at": at, "end": at + dur if dur else None})
    out.sort(key=lambda o: o["at"])
    return out


def occurrences(doc: dict, start: float, end: float) -> dict:
    items = sorted([("r", o) for o in _run_occ(doc, start, end)] + [("e", o) for o in _event_occ(doc, start, end)],
                   key=lambda x: x[1]["at"])
    keep = items[:OCCURRENCES_MAX]
    return {"runs": [o for k, o in keep if k == "r"], "events": [o for k, o in keep if k == "e"],
            "truncated": len(items) > OCCURRENCES_MAX}


def next_run(doc: dict | None, after: float) -> dict | None:
    """The first enabled run strictly after `after`: {at, run_id, name}, or None (no enabled run)."""
    if not doc or not any(isinstance(r, dict) and r.get("enabled", True) for r in doc.get("runs") or []):
        return None
    for k in range(8):
        lo = after + k * 86400
        occ = [o for o in _run_occ(doc, lo, lo + 86400) if o["at"] > after]
        if occ:
            return occ[0]
    return None



def _fmt(ts: float, tz: zoneinfo.ZoneInfo) -> str:
    d = dt.datetime.fromtimestamp(ts, tz)
    return f"{d:%a %H:%M} {d.tzname()}"


def _fmt_day(ts: float, tz: zoneinfo.ZoneInfo) -> str:
    d = dt.datetime.fromtimestamp(ts, tz)
    return f"{d:%a} {d.day} {d:%b %H:%M} {d.tzname()}"


def _hhmm(ts: float, tz: zoneinfo.ZoneInfo, ref: float | None = None) -> str:
    d = dt.datetime.fromtimestamp(ts, tz)
    if ref is not None and dt.datetime.fromtimestamp(ref, tz).date() != d.date():
        return f"{d:%a %H:%M}"
    return f"{d:%H:%M}"


def _span(seconds: float, *, fine: bool = False) -> str:
    m = max(0, round(seconds / 60))
    if m < 1:
        return "under a minute"
    if m < 60:
        return f"{m} min"
    if m < 48 * 60:
        h, mm = divmod(m, 60)
        return f"{h} h" if mm == 0 or (h >= 3 and not fine) else f"{h} h {mm} min"
    return f"{round(m / 1440)} days"


def _rel(ts: float, now: float) -> str:
    s = ts - now
    if s > 0:
        return "in under a minute" if s < 60 else f"in {_span(s, fine=True)}"
    return "due now" if s > -60 else f"due {_span(-s, fine=True)} ago"


def _days_text(days: list[str] | None) -> str:
    days = days or []
    if len(days) == 7:
        return "every day"
    if days == list(DAYS[:5]):
        return "Mon–Fri"
    return ", ".join(d.title() for d in days)


def _when(r: dict) -> str:
    if r.get("every") is not None and _present(r.get("anchor_date")):
        return f"every {r['every']} from {r['anchor_date']} {r.get('anchor') or '00:00'}, on one grid across days"
    if r.get("every") is not None:
        return f"every {r['every']} from " + (r["anchor"] if r.get("anchor") else "midnight")
    return f"{_days_text(_days(r.get('days')))} at {r.get('at')}"


def _ev_when(e: dict) -> str:
    base = f"on {e['date']} at {e.get('at')}" if e.get("date") else _when(e)
    return base + (f" for {_span(float(e['duration_minutes']) * 60)}" if e.get("duration_minutes") else "")


def _est_text(seconds: Any) -> str:
    return _span(float(seconds)) if seconds is not None else "measured or a first guess"


def _run_changes(o: dict, r: dict, ev) -> list[str]:
    d = []
    if o.get("name") != r.get("name"):
        d.append(f"renamed from “{o.get('name')}”")
    if _when(o) != _when(r):
        d.append(f"{_when(o)} → {_when(r)}")
    if o.get("enabled", True) != r.get("enabled", True):
        d.append("switched on" if r.get("enabled", True) else "switched off")
    if o.get("deadline_event") != r.get("deadline_event"):
        d.append(f"deadline {ev(o.get('deadline_event'))} → {ev(r.get('deadline_event'))}")
    if o.get("expires_event") != r.get("expires_event"):
        d.append(f"expires at {ev(o.get('expires_event'))} → {ev(r.get('expires_event'))}")
    if (o.get("notes") or "") != (r.get("notes") or ""):
        d.append("notes changed")
    return d


def _event_changes(o: dict, e: dict) -> list[str]:
    d = []
    if o.get("name") != e.get("name"):
        d.append(f"renamed from “{o.get('name')}”")
    if o.get("kind") != e.get("kind"):
        d.append(f"{KIND_LABELS.get(o.get('kind'), o.get('kind'))} → {KIND_LABELS.get(e.get('kind'), e.get('kind'))}")
    if _ev_when(o) != _ev_when(e):
        d.append(f"{_ev_when(o)} → {_ev_when(e)}")
    if (o.get("notes") or "") != (e.get("notes") or ""):
        d.append("notes changed")
    return d


def _changes(old: dict | None, new: dict) -> list[str]:
    """What a new document changes, one plain line per change: the chat's result card, the robot's proposal and the preview list these instead of a JSON diff."""
    old = old or {}
    out: list[str] = []
    if not old:
        out.append(f"A new schedule in {new.get('timezone')}: {len(new.get('runs') or [])} run(s), "
                   f"{len(new.get('events') or [])} event(s)")
    elif old.get("timezone") != new.get("timezone"):
        out.append(f"Time zone: {old.get('timezone')} → {new.get('timezone')}")
    names = {e.get("id"): e.get("name") for e in (old.get("events") or []) + (new.get("events") or [])
             if isinstance(e, dict)}

    def ev(v):
        return f"“{names.get(v, v)}”" if v else "none"

    o_runs = {r.get("id"): r for r in old.get("runs") or [] if isinstance(r, dict)}
    n_runs = {r.get("id"): r for r in new.get("runs") or [] if isinstance(r, dict)}
    for rid, r in n_runs.items():
        if rid not in o_runs:
            out.append(f"New run “{r.get('name')}”: {_when(r)}" + ("" if r.get("enabled", True) else " (switched off)")
                       + (f", done before {ev(r['deadline_event'])}" if r.get("deadline_event") else ""))
        elif d := _run_changes(o_runs[rid], r, ev):
            out.append(f"Run “{r.get('name')}”: " + "; ".join(d))
    out += [f"Removed run “{r.get('name')}” ({_when(r)})" for rid, r in o_runs.items() if rid not in n_runs]
    o_evs = {e.get("id"): e for e in old.get("events") or [] if isinstance(e, dict)}
    n_evs = {e.get("id"): e for e in new.get("events") or [] if isinstance(e, dict)}
    for eid, e in n_evs.items():
        if eid not in o_evs:
            out.append(f"New event “{e.get('name')}” ({KIND_LABELS.get(e.get('kind'), e.get('kind'))}): {_ev_when(e)}")
        elif d := _event_changes(o_evs[eid], e):
            out.append(f"Event “{e.get('name')}”: " + "; ".join(d))
    out += [f"Removed event “{e.get('name')}”" for eid, e in o_evs.items() if eid not in n_evs]
    oe, ne = old.get("estimates") or {}, new.get("estimates") or {}
    for ph in PHASES:
        if oe.get(ph) != ne.get(ph):
            out.append(f"Estimate for “{PHASE_LABELS[ph]}”: " + (f"{_est_text(oe.get(ph))} → " if old else "")
                       + _est_text(ne.get(ph)))
    for k, what in (("place_minutes", "Time you take to place a portfolio"),
                    ("menu_valid_minutes", "How long a menu stays valid")):
        if old.get(k) != new.get(k):
            out.append(f"{what}: " + " → ".join(f"{v:g} min" if v is not None else "not set"
                                               for v in ((old.get(k),) if old else ()) + (new.get(k),)))
    if old and (old.get("notes") or "") != (new.get("notes") or ""):
        out.append("Notes changed")
    return out



REUSE_EVIDENCE_FITS = 10


def _reuses_mostly(bid: str, now: float | None = None) -> bool:
    now = time.time() if now is None else now
    rows = db.q("SELECT engine, status, error_code, CASE WHEN json_valid(request) THEN json_extract(request, "
                "'$.context.role') END role FROM fits WHERE business_id=? AND engine='p34' AND submitted_at>? AND "
                "submitted_at<=? ORDER BY submitted_at DESC LIMIT ?",
                (bid, now - safety.FIT_LOOKBACK_S, now, REUSE_EVIDENCE_FITS * 3))
    seen = [r for r in rows if r.get("role") == "reuse" or safety.counted_fit(r)][:REUSE_EVIDENCE_FITS]
    return bool(seen) and 2 * sum(r.get("role") == "reuse" for r in seen) > len(seen)


def _fit_cap(b: dict | None = None) -> int:
    rate = int(safety.setting("daily_fits_per_business") or 0)
    if rate and b is not None and b.get("id"):
        try:
            from . import p34_context
            if p34_context.mode(b) != "fresh" and p34_context.offered(b) and _reuses_mostly(b["id"]):
                return 0
        except Exception:
            pass
    return rate


def _cap_text(n: int, cap: int) -> str:
    return f"{n} menus a day, but the P34 fit allowance refills {cap} full fits a day (Settings)"


def _runs_per_day(doc: dict, now: float | None = None) -> int:
    """The most menus this schedule starts on one local day over the coming week."""
    now = now or time.time()
    tz, per_day = _tz(doc), {}
    for o in _run_occ(doc, now, now + 7 * 86400):
        d = dt.datetime.fromtimestamp(o["at"], tz).date()
        per_day[d] = per_day.get(d, 0) + 1
    return max(per_day.values() or [0])


def save(bid: str, doc: dict, *, by: str, note: str = "", run_id: str | None = None) -> dict:
    b = db.business(bid)
    if not b:
        raise HTTPException(404, "unknown business")
    errs = validate(doc)
    if errs:
        raise HTTPException(422, {"errors": errs})
    doc, note = normalise(doc), (note or "").strip()[:NOTE_MAX]
    canon = _canon(doc)
    if by in MEMBER_MADE:
        _close_questions(b)
    why: list[str] = []
    if by == "robot":
        cap, n = _fit_cap(b), _runs_per_day(doc)
        if cap and n > cap:
            why.append(_cap_text(n, cap))
    with db._write_lock:
        newest = _newest(bid)
        if newest and _canon(db.jload(newest["doc"], {})) == canon:
            if by in MEMBER_MADE and _manual_schedule(doc):
                _remember_schedule_answer(db.business(bid) or b)
            return {"ok": True, "stored": "unchanged", "version_id": newest["id"]}
        if by == "robot" and newest and newest["created_by"] in MEMBER_MADE:
            why.insert(0, f"you made the current schedule (version {_version_no(bid, newest['id'])}), so the "
                          "robot's change waits for you")
        if not why:
            now = time.time()
            vid = db.insert("schedule_versions", {"business_id": bid, "doc": db.jdump(doc), "created_at": now,
                                                  "created_by": by, "note": note})
    if why:
        return _propose(b, doc, note, run_id, "; ".join(why))
    with db._write_lock:
        prop = (db.business(bid) or b)["meta"].get("schedule_proposal")
        if prop and _canon(prop.get("doc")) == canon:
            db.merge_meta(bid, schedule_proposal=None)
    n = _version_no(bid, vid)
    events.emit("user" if by in MEMBER_MADE else "supervisor",
                f"schedule version {n} saved {BY_LABELS.get(by, 'by ' + by)}" + (f": {note}" if note else ""),
                business_id=bid, run_id=run_id)
    nxt = _arm(db.business(bid), doc, vid, now)
    b = db.business(bid)
    if by in MEMBER_MADE and _manual_schedule(doc):
        _remember_schedule_answer(b)
        b = db.business(bid)
    write_files(b)
    conflicts = _refresh_conflicts(b)
    events.state(bid, "schedule")
    events.state(bid, "business")
    return {"ok": True, "stored": "applied", "version_id": vid, "version": n,
            "next": _next_dict(nxt, _tz(doc), now) if nxt else None, "conflicts": conflicts}


def _propose(b: dict, doc: dict, note: str, run_id: str | None, why: str) -> dict:
    bid = b["id"]
    with db._write_lock:
        pending = (db.business(bid) or b)["meta"].get("schedule_proposal") or {}
        if _canon(pending.get("doc")) == _canon(doc):
            return {"ok": True, "stored": "unchanged", "why": why}
        db.merge_meta(bid, schedule_proposal={"doc": doc, "note": note, "at": time.time(), "run_id": run_id,
                                              "why": why})
    events.emit("supervisor", f"the robot proposes a schedule change ({why})" + (f": {note}" if note else ""),
                business_id=bid, run_id=run_id)
    from . import member_asks
    db.notify(bid, "info", f"“{b['name']}”: the robot proposes a schedule change — review it on the Schedule tab.",
              task_id=member_asks._guard("the schedule", member_asks.schedule_change, b, bid=bid))
    events.state(bid, "schedule")
    events.state(bid, "business")
    return {"ok": True, "stored": "proposal", "why": why}


def _close_questions(b: dict) -> None:
    from . import codex_runner, orchestrator
    if not codex_runner.claim("UPDATE tasks SET status='done', updated_at=? WHERE business_id=? AND list='question' "
                              "AND status='open' AND category=?", (time.time(), b["id"], CATEGORY)):
        return
    events.state(b["id"], "tasks")
    cur = db.business(b["id"]) or b
    if cur["status"] == "needs_user" and orchestrator.waited_question(b["id"]) is None:
        orchestrator.set_status(b["id"], "running", "")


def restore(bid: str, version_id: int, *, by: str) -> dict:
    """Make an older version the newest again — as a new version: history is never rewritten."""
    row = db.q1("SELECT id, doc FROM schedule_versions WHERE id=? AND business_id=?", (version_id, bid))
    if not row:
        raise HTTPException(404, "no such schedule version in this business")
    return save(bid, db.jload(row["doc"], {}), by="restore" if by in ("member", "restore") else by,
                note=f"restored version {_version_no(bid, row['id'])}")


def _arm(b: dict, doc: dict | None, vid: int | None, now: float | None = None) -> dict | None:
    """Recompute the armed occurrence (`next_cycle_at` + `meta.schedule_next`), written only when it changed."""
    nxt = next_run(doc, now or time.time())
    at = nxt["at"] if nxt else None
    if b.get("next_cycle_at") != at:
        db.update_business(b["id"], next_cycle_at=at)
    if b["meta"].get("schedule_next") != nxt or b["meta"].get("schedule_version_seen") != vid:
        db.merge_meta(b["id"], schedule_next=nxt, schedule_version_seen=vid)
    return nxt


NEXT_WORDS = {"title": "Next menu", "prefix": "in ", "done": "due now"}


def _next_dict(nxt: dict, tz: zoneinfo.ZoneInfo, now: float) -> dict:
    when = f"{nxt.get('name')} {_fmt(nxt['at'], tz)}"
    return {"at": nxt["at"], "run_id": nxt.get("run_id"), "name": nxt.get("name"), "due": nxt["at"] <= now,
            "timed": True, "when": when, "label": f"{when} ({_rel(nxt['at'], now)})", **NEXT_WORDS}


def _run(b: dict) -> bool:
    """RUN — the member's switch (flags): on, the menus start at their times."""
    from . import flags
    return flags.run_on(b)


def _next_of(b: dict, doc: dict | None, source: str, row: dict | None, now: float) -> dict | None:
    nxt = _next_on(b, doc, source, row, now)
    if nxt is None:
        return None
    from . import flags
    if not flags.run_on(b):
        nxt = _ahead(b, doc, source, nxt, now)
        from . import archive
        return {**nxt, "due": False, "run": False, "timed": False,
                "label": archive.SCHEDULE_NEXT.format(label=nxt["label"]) if archive.archived(b) else
                f"RUN is off — no menus run (on the schedule: {nxt['label']})"}
    if source == "cadence" and b.get("stage") not in CADENCE_STAGES:
        return nxt
    hold = _on_hold(b, source)
    if hold:
        nxt = _ahead(b, doc, source, nxt, now)
        return {**nxt, "due": False, "timed": False, "label": f"{nxt['when']} — {hold}"}
    w = waiting(b) if source == "schedule" else None
    if w and nxt.get("at") == w["at"]:
        what = waited_for(w, p34=True)
        label = (f"{nxt['when']} — waits for {what} to end, then starts ({LATE_RULE})" if wait_pending(w, now)
                 else f"{nxt['when']} — {what} ended: it starts now ({LATE_RULE_NOW})")
        return {**nxt, "due": False, "timed": False, "label": label,
                **({"waits_for_run": w["robot_run"]} if w.get("robot_run") else {"waits_for_fit": w.get("fit_id")})}
    from . import no_data_hold
    if (going := no_data_hold.next_going(b, nxt, now)):
        nxt = _next_dict(going, _tz(doc), now) if going["at"] != nxt["at"] else nxt
        return {**nxt, "one_a_day": True, "label": no_data_hold.NEXT.format(label=nxt["label"])}
    return nxt


def _ahead(b: dict, doc: dict | None, source: str, nxt: dict, now: float) -> dict:
    """`nxt`, or — its time passed while the business cannot run it (the clock lets an armed time wait up to an hour, then logs it skipped) — the first time after now: when a menu could start next."""
    if nxt["at"] > now or (source == "cadence" and b.get("stage") not in CADENCE_STAGES):
        return nxt
    tz = _tz(doc)
    if source == "schedule":
        fut = next_run(doc, now)
        return _next_dict(fut, tz, now) if fut else nxt
    per = (scheduler_scripts.parse_every(b.get("cadence") or "") or 0) * 60
    if source != "cadence" or per <= 0:
        return nxt
    at = nxt["at"] + (math.floor((now - nxt["at"]) / per) + 1) * per
    return {**_next_dict({"at": at, "run_id": "cadence", "name": nxt.get("name")}, tz, now), "timed": nxt["timed"]}


def _on_hold(b: dict, source: str) -> str | None:
    from . import menus, orchestrator
    status = b.get("status") or ""
    if status != "running":
        return "on hold: " + orchestrator.status_refusal(b)
    if source == "schedule" and b.get("stage") in menus.SETUP_STAGES:
        return "not during setup"
    return None


def _next_on(b: dict, doc: dict | None, source: str, row: dict | None, now: float) -> dict | None:
    if source == "none" or not doc:
        return None
    tz = _tz(doc)
    if source == "cadence":
        name = f"Every {b['cadence']}"
        at = b.get("next_cycle_at") or now + (scheduler_scripts.parse_every(b["cadence"]) or 0) * 60
        if b.get("stage") not in CADENCE_STAGES:
            label = f"{name} — " + ("after the current menu" if b.get("stage") in ("assemble", "fit")
                                    else "after setup")
            return {"at": at, "run_id": "cadence", "name": name, "due": False, "timed": False, "when": label,
                    "label": label, **NEXT_WORDS}
        return {**_next_dict({"at": at, "run_id": "cadence", "name": name}, tz, now),
                "timed": bool(b.get("next_cycle_at"))}
    at, meta = b.get("next_cycle_at"), b["meta"]
    old = at is not None and now - at > MISSED_AFTER_S and not waiting(b)
    if at is None or meta.get("schedule_version_seen") != (row or {}).get("id") or old:
        nxt = next_run(doc, now)
    elif (meta.get("schedule_next") or {}).get("at") == at:
        nxt = meta["schedule_next"]
    else:
        nxt = next_run(doc, at - 1)
        if not nxt or nxt["at"] != at:
            nxt = {"at": at, "run_id": None, "name": "Scheduled menu"}
    return _next_dict(nxt, tz, now) if nxt else None


def next_label(b: dict) -> dict | None:
    doc, source, row = _effective(b)
    return _next_of(b, doc, source, row, time.time())



def _phases(raw: Any) -> dict:
    """menus.phases ({phase: {started_at, ended_at, …}}) as a dict, whatever the row holds."""
    v = db.jload(raw, {})
    return v if isinstance(v, dict) else {}


def _stats(xs: list) -> dict | None:
    xs = sorted(float(x) for x in xs if x is not None and x >= 0)
    n = len(xs)
    if n < MEASURED_MIN_N:
        return None
    p90 = xs[max(0, math.ceil(0.9 * n) - 1)] if n >= P90_MIN_N else None
    return {"seconds": int(round(statistics.median(xs))), "p90": int(round(p90)) if p90 is not None else None,
            "source": "measured", "n": n}


db.register_schema("CREATE INDEX IF NOT EXISTS schedule_runs_main ON runs(created_at, started_at) "
                   "WHERE kind='main' AND started_at IS NOT NULL;")


def _queue_samples() -> list[float]:
    return [r["d"] for r in db.q("SELECT started_at - created_at d FROM runs WHERE kind='main' AND started_at IS NOT "
                                 "NULL ORDER BY created_at DESC LIMIT 20") if r["d"] is not None]


def estimates(b: dict, doc: dict | None = None, *, _queue: list[float] | None = None) -> dict:
    bid = b["id"]
    if doc is None:
        doc = effective(b)[0]
    sched = (doc or {}).get("estimates") or {}
    samples: dict[str, list] = {p: [] for p in ORDER}
    stamped: dict[str, list] = {p: [] for p in ("fetch", "match", "assemble")}
    builds: list[float] = []
    for r in db.q("SELECT m.phases, m.created_at, m.ready_at, m.steps_back, m.trigger, (SELECT MIN(r.started_at) "
                  "FROM runs r WHERE "
                  "r.business_id=m.business_id AND r.kind='main' AND r.created_at>=m.created_at-86400 AND "
                  "r.created_at<=COALESCE(m.ready_at, m.created_at) AND CASE WHEN json_valid(r.meta) THEN "
                  "json_extract(r.meta, '$.menu.id') END=m.id) run_started FROM menus m WHERE m.business_id=? AND "
                  "m.status IN ('executed','no_trade','failed','expired','superseded') ORDER BY m.created_at DESC "
                  "LIMIT 10", (bid,)):
        segs = {}
        for name, v in _phases(r["phases"]).items():
            if isinstance(v, dict) and _num(v.get("started_at")) is not None and _num(v.get("ended_at")) is not None:
                segs[name] = _num(v["ended_at"]) - _num(v["started_at"])
        for name in stamped:
            if name in segs:
                stamped[name].append(segs[name])
        validate = segs.get("validate")
        if validate is not None and validate >= STAMP_MIN_S:
            samples["validate"].append(validate)
        if r["trigger"] == "fit":
            continue
        opened, ready = _num(r["created_at"]), _num(r["ready_at"])
        if (not int(r["steps_back"] or 0) and opened is not None and ready is not None
                and ready - opened >= STAMP_MIN_S):
            started = _num(r["run_started"])
            queued = max(0.0, started - opened) if started is not None and started < ready else 0.0
            builds.append(max(0.0, ready - opened - queued - (validate or 0.0)))
            continue
        for name, d in segs.items():
            if d < STAMP_MIN_S:
                continue
            if name == "build":
                builds.append(d)
            elif name in stamped:
                samples[name].append(d)
    from .menus import role_sql
    role = "full"
    if db.q1("SELECT 1 FROM fits WHERE business_id=? AND api='v3' LIMIT 1", (bid,)):
        from . import p34_context
        role = p34_context.expected_role(b)
    samples["fit"] = [r["d"] for r in db.q(
        "SELECT COALESCE(changed_at, updated_at) - submitted_at d FROM fits WHERE business_id=? AND status='done' "
        f"AND {role_sql(role)} ORDER BY submitted_at DESC LIMIT 10", (bid,))]
    samples["execute"] = [r["d"] for r in db.q(
        "SELECT t.created_at - COALESCE(f.changed_at, f.updated_at) d FROM menus m JOIN fits f ON f.id=m.fit_id "
        "JOIN trades t ON t.id=m.trade_id WHERE m.business_id=? AND f.status='done' "
        "ORDER BY m.created_at DESC LIMIT 10", (bid,))]
    samples["queue"] = list(_queue if _queue is not None else _queue_samples())
    if builds:
        share = {}
        for p in ("fetch", "match", "assemble"):
            real = [d for d in stamped[p] if d >= STAMP_MIN_S]
            share[p] = (statistics.median(real) if real else 0.0 if stamped[p] else
                        float(sched.get(p, DEFAULT_ESTIMATES[p])))
        total = sum(share.values())
        if not total:
            share, total = {p: 1.0 for p in share}, 3.0
        for d in builds:
            for p in share:
                samples[p].append(d * share[p] / total)
    out = {}
    for p in ORDER:
        st = _stats(samples[p])
        if st is None:
            n = len([x for x in samples[p] if x is not None and x >= 0])
            st = ({"seconds": int(sched[p]), "p90": None, "source": "schedule", "n": n} if p in sched else
                  {"seconds": DEFAULT_ESTIMATES[p], "p90": None, "source": "default", "n": n})
        out[p] = st
    parts = [out[p] for p in ("fetch", "match", "assemble")]
    out["build"] = {"seconds": sum(s["seconds"] for s in parts),
                    "p90": sum(s["p90"] for s in parts) if all(s["p90"] is not None for s in parts) else None,
                    "source": min((s["source"] for s in parts), key=SOURCE_RANK.get),
                    "n": min(s["n"] for s in parts)}
    for p, st in out.items():
        st["label"] = (f"{PHASE_LABELS[p]} · ~{_span(st['seconds'])} ({SOURCE_WORDS[st['source']]}"
                       + (f", {st['n']} samples" if st["source"] == "measured" else "") + ")")
    return out



def _place_s(b: dict, doc: dict | None) -> float:
    """The member's own step after the cart is ready — only when the robot may not place it (autopilot off)."""
    if b.get("autopilot"):
        return 0.0
    v = (doc or {}).get("place_minutes")
    return float(DEFAULT_PLACE_MINUTES if v is None else v) * 60


def _saved_since(bid: str) -> float | None:
    """When the business's saved schedule first existed (its first version) — None without one."""
    r = db.q1("SELECT MIN(created_at) t FROM schedule_versions WHERE business_id=?", (bid,))
    return float(r["t"]) if r and r["t"] is not None else None


def _planned_starts(b: dict, doc: dict | None, source: str, start: float, end: float,
                    since: float | None = None) -> list[dict]:
    if not doc or source == "none":
        return []
    if since is not None and source == "schedule":
        start = max(start, since)
        if start >= end:
            return []
    if source == "cadence":
        per = max(60.0, (scheduler_scripts.parse_every(b["cadence"]) or 0) * 60)
        at, out = float(b.get("next_cycle_at") or time.time() + per), []
        if at < start:
            at += math.ceil((start - at) / per) * per
        while at < end and len(out) < OCCURRENCES_MAX:
            out.append({"run_id": "cadence", "name": f"Every {b['cadence']}", "at": at})
            at += per
        return out
    return _run_occ(doc, start, end)


def _segments(t0: float, est: dict, place_s: float, tz: zoneinfo.ZoneInfo) -> list[dict]:
    segs, t = [], t0
    for ph in ORDER:
        s = float(est[ph]["seconds"])
        segs.append({"phase": ph, "start": t, "end": t + s, "source": est[ph]["source"],
                     "label": f"{PHASE_LABELS[ph]} {_hhmm(t, tz)}–{_hhmm(t + s, tz, t)} · ~{_span(s)} "
                              f"({SOURCE_WORDS[est[ph]['source']]})"})
        t += s
    if place_s:
        segs.append({"phase": "place", "start": t, "end": t + place_s, "source": "schedule",
                     "label": f"{PHASE_LABELS['place']} {_hhmm(t, tz)}–{_hhmm(t + place_s, tz, t)} · "
                              f"~{_span(place_s)} (autopilot is off)"})
    return segs


def _total(est: dict, phases=ORDER, *, p90: bool = False) -> float:
    return sum(float(est[p]["p90"] if p90 and est[p]["p90"] is not None else est[p]["seconds"]) for p in phases)


def _other_businesses(b: dict) -> list[dict]:
    """The businesses whose menus would start by themselves: started and running (a cadence only fires at execute/monitor)."""
    return [o for o in db.businesses() if o["id"] != b["id"] and o["started"] and o["status"] == "running"]


def _machine(b: dict, tz: zoneinfo.ZoneInfo, start: float, end: float, queue: list[float]) -> list[dict]:
    """Other businesses' planned menus in the window: they share this machine's robot slots."""
    from . import no_data_hold
    out = []
    for o in _other_businesses(b):
        odoc, osrc, _row = _effective(o)
        if osrc == "none" or (osrc == "cadence" and o["stage"] not in ("execute", "monitor")):
            continue
        est = estimates(o, odoc, _queue=queue)
        ready, robot = _total(est), _total(est, ROBOT_PHASES)
        starts = _planned_starts(o, odoc, osrc, start - ready, end,
                                 since=_saved_since(o["id"]) if osrc == "schedule" else None)
        for occ in no_data_hold.going(o, starts, time.time()):
            out.append({"business_id": o["id"], "name": o["name"], "run_name": occ["name"], "start": occ["at"],
                        "end": occ["at"] + ready, "_robot_end": occ["at"] + robot,
                        "label": f"“{o['name']}”: {occ['name']} {_fmt(occ['at'], tz)} → ready "
                                 f"~{_hhmm(occ['at'] + ready, tz, occ['at'])}"})
            if len(out) >= 500:
                return out
    return out


def _past(b: dict, tz: zoneinfo.ZoneInfo, start: float, end: float, now: float) -> list[dict]:
    """This business's menus in the window as they happened (their stamped phases, and the fit)."""
    from . import menus
    rows = db.q("SELECT * FROM menus WHERE business_id=? AND created_at<? AND COALESCE(closed_at, ?)>? "
                "ORDER BY created_at LIMIT 200", (b["id"], end, now, start))
    fit_ids = [r["fit_id"] for r in rows if r.get("fit_id")]
    fits = {f["id"]: f for f in db.q(
        f"SELECT id, status, submitted_at, COALESCE(changed_at, updated_at) changed FROM fits WHERE business_id=? "
        f"AND id IN ({','.join('?' * len(fit_ids))})", (b["id"], *fit_ids))} if fit_ids else {}
    out = []
    for m in rows:
        segs = []
        for ph, v in _phases(m["phases"]).items():
            if isinstance(v, dict) and _num(v.get("started_at")) is not None:
                s = _num(v["started_at"])
                e = _num(v.get("ended_at")) if _num(v.get("ended_at")) is not None else float(m["closed_at"] or now)
                segs.append({"phase": ph, "start": s, "end": e, "source": "actual",
                             "label": f"{PHASE_LABELS.get(ph, ph)} {_hhmm(s, tz)}–{_hhmm(e, tz, s)} · {_span(e - s)}"})
        f = fits.get(m.get("fit_id"))
        if f and not any(s["phase"] == "fit" for s in segs):
            s, e = float(f["submitted_at"]), float(f["changed"] if f["status"] in ("done", "failed") else now)
            segs.append({"phase": "fit", "start": s, "end": e, "source": "actual",
                         "label": f"{PHASE_LABELS['fit']} {_hhmm(s, tz)}–{_hhmm(e, tz, s)} · {_span(e - s)}"})
        segs.sort(key=lambda x: x["start"])
        try:
            name = (menus.view(m) or {}).get("label") or ""
        except Exception:
            name = ""
        out.append({"menu_id": m["id"], "seq": m["seq"], "status": m["status"], "start": m["created_at"],
                    "end": m["closed_at"] or now, "segments": segs,
                    "label": f"{name or 'Menu #' + str(m['seq'])} · started {_fmt(m['created_at'], tz)}"})
    return out


def _conflicts_of(occ: dict, prev: dict | None, run: dict, later: list[dict], machine: list[dict], est: dict,
                  finish: float, p90_finish: float, nth_of_day: int, cap: int, slots: int,
                  tz: zoneinfo.ZoneInfo, same: dict | None = None) -> tuple[dict | None, list[tuple[str, str]]]:
    t0, ready, out, deadline = occ["at"], _total(est), [], None
    per = (_every_minutes(run.get("every")) or 0) * 60 if run.get("days") is None and not _grid(run) else 0
    if same is not None and per and 86400 % per and abs(t0 - same["at"] - per) > 60:
        out.append(("gap", f"{_span(t0 - same['at'])} after the previous one ({_hhmm(same['at'], tz, t0)}), not "
                           f"{run.get('every')} — an every run restarts at its anchor each day; give it an anchor "
                           f"date (the day of one of its times) to keep one {run.get('every')} grid across days"))
    if run.get("deadline_event"):
        ev = next((e for e in later if e["event_id"] == run["deadline_event"] and e["at"] >= t0), None)
        if ev:
            deadline = {"event_id": ev["event_id"], "name": ev["name"], "at": ev["at"],
                        "label": f"{ev['name']} {_fmt(ev['at'], tz)}"}
            if t0 + finish > ev["at"]:
                out.append(("deadline", f"may miss {ev['name']} — done ~{_hhmm(t0 + finish, tz, t0)}, "
                                        f"{ev['name']} at {_hhmm(ev['at'], tz, t0)}"))
            elif t0 + p90_finish > ev["at"]:
                out.append(("deadline", f"may miss {ev['name']} in about 1 of 10 runs"))
    if prev is not None and prev["at"] + ready > t0:
        out.append(("overlap", f"starts before the previous menu ({prev['name']} {_hhmm(prev['at'], tz, t0)}) is "
                               "ready — it would be skipped"))
    busy = [m for m in machine if m["start"] <= t0 < m["_robot_end"] or abs(m["start"] - t0) <= 300]
    if len(busy) + 1 > slots:
        frees = sorted(m["_robot_end"] for m in busy)
        wait = max(300.0, round((frees[len(busy) - slots] - t0) / 300) * 300)
        when = ("at " if all(abs(m["start"] - t0) < 60 for m in busy) else "around ") + _hhmm(t0, tz)
        robots = f"{slots} robots run" if slots != 1 else "1 robot runs"
        out.append(("contention", f"{len(busy) + 1} menus start {when} and {robots} at a time — this one may wait "
                                  f"~{_span(wait)}"))
    if cap and nth_of_day > cap:
        out.append(("fitcap", f"menu {nth_of_day} of the day — the P34 fit allowance refills {cap} full fits a day "
                              "(Settings), so its fit may wait"))
    return deadline, out


def timeline(b: dict, start: float, hours: float, doc: dict | None = None, compact: bool = False,
             chat: bool = False, est: dict | None = None) -> dict:
    now, preview = time.time(), doc is not None
    if preview:
        source, row = "schedule", None
    else:
        doc, source, row = _effective(b)
    tz, end = _tz(doc), start + float(hours) * 3600
    queue = [] if compact and est is not None else _queue_samples()
    est = estimates(b, doc, _queue=queue) if est is None else est
    place, ready = _place_s(b, doc), _total(est)
    finish, p90_finish = ready + place, _total(est, p90=True) + place
    runs = {r.get("id"): r for r in (doc or {}).get("runs") or [] if isinstance(r, dict)}
    out_events = [{**e, "label": f"{e['name']} {_fmt(e['at'], tz)}"
                   + (f"–{_hhmm(e['end'], tz, e['at'])}" if e["end"] else "")} for e in _event_occ(doc, start, end)]
    later = _event_occ(doc, start - 86400, end + 8 * 86400)
    since = _saved_since(b["id"]) if not preview and source == "schedule" else None
    starts = _planned_starts(b, doc, source, start - max(86400.0, finish), end, since=since)
    listed_from = now if preview else max(since or 0.0, float(row["created_at"] or 0)) if row else None
    machine = [] if compact else _machine(b, tz, start - finish, end, queue)
    from .orchestrator import robot_slots
    cap, slots = _fit_cap(b), max(1, robot_slots())
    per_day: dict[dt.date, int] = {}
    planned, found, prev, truncated, shown_days, last = [], [], None, False, set(), {}
    from . import no_data_hold
    go = {(o["run_id"], o["at"]) for o in (starts if preview else no_data_hold.going(b, starts, now))}
    for occ in starts:
        same, last[occ["run_id"]] = last.get(occ["run_id"]), occ
        if (occ["run_id"], occ["at"]) not in go:
            continue
        day = dt.datetime.fromtimestamp(occ["at"], tz).date()
        per_day[day] = per_day.get(day, 0) + 1
        before, prev = prev, occ
        if occ["at"] + finish <= start or occ["at"] >= end:
            continue
        if listed_from is not None and occ["at"] < listed_from:
            continue
        if len(planned) >= OCCURRENCES_MAX:
            truncated = True
            continue
        shown_days.add(day)
        deadline, conf = _conflicts_of(occ, before, runs.get(occ["run_id"]) or {}, later, machine, est, finish,
                                       p90_finish, per_day[day], cap, slots, tz, same)
        texts, t0 = [t for _k, t in conf], occ["at"]
        planned.append({"run_id": occ["run_id"], "name": occ["name"], "start": t0, "end": t0 + finish,
                        "segments": _segments(t0, est, place, tz), "deadline": deadline,
                        "conflict": " · ".join(texts) or None, "conflicts": texts,
                        "label": f"{occ['name']} {_fmt(t0, tz)} → ready ~{_hhmm(t0 + ready, tz, t0)}"})
        found += [((occ["run_id"], k), f"{occ['name']} {_fmt(occ['at'], tz)}: {t}") for k, t in conf]
    first, count = {}, {}
    for key, text in found:
        first.setdefault(key, text)
        count[key] = count.get(key, 0) + 1
    conflicts = [t + (f" (and {count[k] - 1} more like it)" if count[k] > 1 else "") for k, t in first.items()]
    worst = max([per_day[d] for d in shown_days] or [0])
    if cap and worst > cap:
        conflicts.insert(0, _cap_text(worst, cap))
    if preview:
        nxt = next_run(doc, now)
        next_text = _next_dict(nxt, tz, now)["label"] if nxt else "No menu would be scheduled"
    else:
        nl = _next_of(b, doc, source, row, now)
        next_text = nl["label"] if nl else "No menu is scheduled"
    if source == "none":
        empty = {"label": "No schedule yet", "text": "Menus are assembled only when you press “Assemble a new menu "
                 "now”. Add the times menus should be assembled and the market's key events, or ask below."}
    elif not planned:
        empty = {"label": "No menus planned in these hours",
                 "text": ("Every run is switched off, or none falls in this window — switch a run on or pick a "
                          "longer window.") if source == "schedule" else
                 "The next menu of the cadence falls after this window."}
    else:
        empty = None
    d0, d1 = dt.datetime.fromtimestamp(start, tz), dt.datetime.fromtimestamp(end, tz)
    window = (f"{d0:%a %H:%M} – {d1:%a %H:%M} {d1.tzname()}" if d0.tzname() == d1.tzname()
              else f"{d0:%a %H:%M} {d0.tzname()} – {d1:%a %H:%M} {d1.tzname()}")
    return {"start": start, "end": end, "now": now, "timezone": tz.key, "source": source, "preview": preview,
            "compact": compact,
            "events": out_events, "planned": planned, "past": [] if compact else _past(b, tz, start, end, now),
            "chat": _chat_lane(b, start, end) if chat and not compact else [],
            "machine": [{k: v for k, v in m.items() if not k.startswith("_")} for m in machine
                        if m["end"] > start and m["start"] < end],
            "estimates": est, "empty": empty, "truncated": truncated,
            "labels": {"next": next_text, "conflicts": conflicts[:10], "window": window}}


def _refresh_conflicts(b: dict) -> list[str]:
    """The coming week's conflicts, kept in meta for the workflow lane (which must stay SQL-only)."""
    try:
        tl = timeline(b, time.time(), 168)
    except Exception as e:
        events.emit("error", f"schedule conflicts: {e}", business_id=b["id"])
        return []
    keep = {"all": tl["labels"]["conflicts"],
            "runs": [{"at": p["start"], "texts": p["conflicts"]} for p in tl["planned"] if p["conflicts"]][:20]}
    old = b["meta"].get("schedule_conflicts") or {}
    if {k: old.get(k) for k in keep} != keep:
        db.merge_meta(b["id"], schedule_conflicts=keep)
    return keep["all"]



def _log(bid: str, entry: dict) -> None:
    with db._write_lock:
        cur = db.business(bid) or {"meta": {}}
        db.merge_meta(bid, schedule_log=([entry] + list(cur["meta"].get("schedule_log") or []))[:LOG_KEEP])


def _advance(bid: str, armed: float, nxt: dict | None) -> bool:
    """Claim the armed occurrence: one conditional UPDATE moves `next_cycle_at` on."""
    from . import codex_runner
    if not codex_runner.claim("UPDATE businesses SET next_cycle_at=?, updated_at=? WHERE id=? AND next_cycle_at=?",
                              (nxt["at"] if nxt else None, time.time(), bid, armed)):
        return False
    db.merge_meta(bid, schedule_next=nxt, schedule_wait=None)
    return True


def waiting(b: dict) -> dict | None:
    w = (b.get("meta") or {}).get("schedule_wait")
    if not isinstance(w, dict) or w.get("at") is None or w.get("at") != b.get("next_cycle_at"):
        return None
    return w


def waited_for(w: dict, *, p34: bool = False) -> str:
    if w.get("robot_run"):
        return f"the robot run “{w.get('robot_title') or 'Operate'}”"
    return f"{'P34 ' if p34 else ''}fit {w.get('fit_id')}"


def run_pending(rid: str | None, now: float | None = None) -> bool:
    from . import orchestrator
    r = db.q1("SELECT business_id, status, ended_at FROM runs WHERE id=?", (rid,)) if rid else None
    if not r:
        return False
    if r["status"] in ("queued", "running"):
        return True
    return orchestrator.deciding(r["business_id"]) or \
        (now or time.time()) - float(r["ended_at"] or 0) < orchestrator.CYCLE_JUST_ENDED_S


def wait_pending(w: dict | None, now: float | None = None) -> bool:
    """What a recorded wait (waiting) waits for still holds it: its Operate pass (run_pending) or its fit (fit_pending)."""
    if not w:
        return False
    return run_pending(w["robot_run"], now) if w.get("robot_run") else fit_pending(w.get("fit_id"), now)


def fit_pending(fid: str | None, now: float | None = None) -> bool:
    from . import p34
    f = db.q1("SELECT f.status, f.handled_at, f.released_at, COALESCE(f.changed_at, f.updated_at) changed, m.status "
              "menu_status, m.fit_id menu_fit FROM fits f LEFT JOIN menus m ON m.id=f.menu_id WHERE f.id=?",
              (fid,)) if fid else None
    if not f or f.get("released_at"):
        return False
    if f["status"] in p34.LIVE:
        return True
    if (now or time.time()) - float(f["changed"] or 0) >= FIT_HANDOFF_WAIT_S:
        return False
    return not f["handled_at"] or (f["menu_status"] == "fitting" and f["menu_fit"] == fid)


def _assembly_s(b: dict, doc: dict | None) -> float:
    """How long a new menu takes to assemble (estimates: waiting for a robot, fetch, match, assemble, validate)."""
    return _total(estimates(b, doc), ROBOT_PHASES)


def waits_for(b: dict, fid: str | None = None, now: float | None = None) -> dict | None:
    w, armed = waiting(b), b.get("next_cycle_at")
    if w and w.get("robot_run"):
        w = None
    if w and fid not in (None, w.get("fit_id")):
        return None
    if not w and armed is not None and 0 <= (now or time.time()) - armed <= MISSED_AFTER_S:
        occ = (b.get("meta") or {}).get("schedule_next") or {}
        w = {"at": armed, "name": occ.get("name") if occ.get("at") == armed else None}
    return w


def fit_wait_words(b: dict, fid: str | None = None, now: float | None = None) -> str:
    try:
        doc, source, _row = _effective(b)
        tz, now = _tz(doc), now or time.time()
        if source == "schedule":
            w = waits_for(b, fid, now)
            if w:
                return (f"the scheduled menu {w.get('name') or 'Scheduled menu'} {_fmt(float(w['at']), tz)} waits for "
                        f"it and starts once it ends, {LATE_RULE}")
            nxt = next_run(doc, now)
            when = f" ({nxt['name']} {_fmt(nxt['at'], tz)})" if nxt else ""
            return (f"a scheduled menu that comes due while it runs{when} waits for it and starts once it ends, "
                    f"{LATE_RULE}")
    except Exception:
        source = "none"
    if source == "cadence":
        return "the next menu waits for it"
    return "no menu is scheduled"


def tick(b: dict, away: str | None = None) -> None:
    """business_tick, every 3 s, for a started business whose menus follow a saved schedule (any other source: nothing — the legacy cadence block runs)."""
    doc, source, row = _effective(b)
    if source != "schedule":
        return
    bid, now, meta = b["id"], time.time(), b["meta"]
    armed = b.get("next_cycle_at")
    if armed is None or meta.get("schedule_version_seen") != row["id"]:
        _arm(b, doc, row["id"], now)
        return
    if now < armed:
        return
    tz = _tz(doc)
    occ = meta.get("schedule_next") if (meta.get("schedule_next") or {}).get("at") == armed else None
    if occ is None:
        occ = next_run(doc, armed - 1)
        if not occ or occ["at"] != armed:
            occ = {"at": armed, "run_id": None, "name": "Scheduled menu"}
    run = next((r for r in doc.get("runs") or [] if r.get("id") == occ.get("run_id")), {})
    name, when = occ.get("name") or "Scheduled menu", _fmt(armed, tz)
    entry = {"at": armed, "ts": now, "run_id": occ.get("run_id"), "name": name}
    nxt = next_run(doc, max(now, armed))
    from . import flags, menus, orchestrator
    wait = waiting(b)
    fit_wait = bool(wait and not wait.get("robot_run"))
    cannot = bool(away) or b["status"] != "running"
    late = now - armed > MISSED_AFTER_S
    brief = bool(away) or b["status"] in SHORT_PAUSES
    if cannot and (not late or (wait and brief and wait_pending(wait, now))):
        return
    if late and not cannot and not wait:
        if _advance(bid, armed, nxt):
            why = (f"the app was not running at {when}" if armed < STARTED_AT
                   else f"nothing started it within an hour of {when}")
            _log(bid, {**entry, "action": "missed", "why": why})
            events.emit("supervisor", f"schedule: “{name}” at {when} was missed — {why}", business_id=bid)
            events.state(bid, "schedule")
            events.state(bid, "business")
        return
    off = flags.run_refusal(b)
    if wait and not off and not cannot and (wait_pending(wait, now) or _came_due(doc, armed, now)):
        _wait_for(b, doc, entry, wait.get("why") or "a P34 fit is still running", now, fid=wait.get("fit_id") or "",
                  run={"id": wait["robot_run"], "title": wait.get("robot_title") or ""} if wait.get("robot_run")
                  else None)
        return
    if not off and not away and not fit_wait:
        if menus.expire_due(now, business_id=bid):
            orchestrator._menu_gone_at_fit(db.business(bid) or b)
    elif fit_wait and not off and not cannot:
        orchestrator._menu_gone_at_fit(db.business(bid) or b)
    refusal = off or away or orchestrator.cycle_refusal(b)
    if refusal and not off and not away and orchestrator.cycle_waits(b):
        return
    fid = "" if off or away else getattr(refusal, "fit_id", "")
    if fid:
        _wait_for(b, doc, entry, str(refusal), now, fid=fid)
        return
    rid = "" if off or away else getattr(refusal, "run_id", "")
    if rid:
        _wait_for(b, doc, entry, str(refusal), now, run={"id": rid, "title": getattr(refusal, "title", "")})
        return
    if wait and not refusal:
        cur = menus.current(bid)
        need = 0.0 if cur or not nxt else _assembly_s(db.business(bid) or b, doc)
        if cur:
            refusal = (f"{waited_for(wait)} ended, and "
                       + ("its result goes on" if fit_wait else "its work goes on")
                       + f" with menu #{cur['seq']} ({menus.STATUS_WORDS.get(cur['status'], cur['status'])}) — a "
                       "menu that waited never replaces it")
        elif nxt and nxt["at"] - now < need:
            refusal = (f"{waited_for(wait)} ended at {_hhmm(now, tz, armed)}, but the next run ({nxt['name']} "
                       f"{_fmt(nxt['at'], tz)}) is nearer than a menu takes to assemble (~{_span(need)})")
    elif wait and refusal and not (off or cannot):
        refusal = f"{refusal} (it had waited for {waited_for(wait)} to end)"
    skip = probe = None
    if not refusal:
        skip = orchestrator.assembly_skip(db.business(bid) or b, now)
        if skip and skip.get("kind") != "no_data" and menus.probe_due(db.business(bid) or b, now):
            probe, skip = skip, None
        refusal = skip["why"] if skip else None
    if refusal:
        last = (meta.get("schedule_log") or [None])[0]
        idle = bool(off or cannot or skip)
        quiet = bool(idle and isinstance(last, dict) and last.get("action") == "skipped" and last.get("why") == refusal)
        if _advance(bid, armed, nxt):
            if skip:
                orchestrator.skipped_assembly(db.business(bid) or b, skip, f"“{name}” at {when}")
            if not quiet:
                _log(bid, {**entry, "action": "skipped", "why": str(refusal)})
                events.emit("supervisor", f"schedule: “{name}” at {when} skipped — {refusal}", business_id=bid)
            events.state(bid, "schedule")
            events.state(bid, "business")
        return
    if not _advance(bid, armed, nxt):
        return
    try:
        why = orchestrator.start_cycle(db.business(bid) or b, run.get("notes") or None,
                                       trigger=f"schedule:{occ.get('run_id')}", label=name,
                                       **({"probe": probe["why"]} if probe else {}))
    except Exception as e:
        why = f"error: {e}"
        events.emit("error", f"schedule: starting “{name}” failed: {e}", business_id=bid)
    if why:
        _log(bid, {**entry, "action": "failed", "why": why})
        events.emit("supervisor", f"schedule: “{name}” at {when} could not start — {why}", business_id=bid)
    elif wait:
        said = f"fired late (waited for {waited_for(wait)}), at {_hhmm(now, tz, armed)}"
        _log(bid, {**entry, "action": "fired", "late": True, **_waited_keys(wait), "why": said})
        events.emit("supervisor", f"schedule: “{name}” at {when} — {said}: a new menu is assembled (RUN is on)",
                    business_id=bid)
    elif probe:
        said = f"{menus.PROBE_WORDS} ({probe['why'].split(' — ')[0]})"
        _log(bid, {**entry, "action": "fired", "probe": True, "why": said})
        events.emit("supervisor", f"schedule: “{name}” at {when} — {said}: a new menu is assembled and fitted",
                    business_id=bid)
    else:
        _log(bid, {**entry, "action": "fired", "why": "RUN is on"})
        events.emit("supervisor", f"schedule: “{name}” at {when} — a new menu is assembled (RUN is on)",
                    business_id=bid)
    _refresh_conflicts(db.business(bid) or b)
    events.state(bid, "schedule")
    events.state(bid, "business")


def _came_due(doc: dict, armed: float, now: float) -> dict | None:
    """The run after the armed one when it is due already (the armed one can no longer start before it)."""
    after = next_run(doc, armed)
    return after if after and after["at"] <= now else None


def _waited_keys(w: dict) -> dict:
    """What a log entry records of the wait: the fit (`fit_id`) or the Operate pass (`robot_run`)."""
    return {"robot_run": w["robot_run"]} if w.get("robot_run") else {"fit_id": w.get("fit_id")}


def _wait_for(b: dict, doc: dict, entry: dict, why: str, now: float, *, fid: str = "",
              run: dict | None = None) -> None:
    bid, armed, tz = b["id"], entry["at"], _tz(doc)
    name, when = entry["name"], _fmt(entry["at"], tz)
    rec = {"at": armed, "since": now, "run_id": entry.get("run_id"), "name": name, "why": why[:1000],
           **({"robot_run": run["id"], "robot_title": (run.get("title") or "")[:200]} if run else {"fit_id": fid})}
    after = _came_due(doc, armed, now)
    if after:
        if _advance(bid, armed, after):
            said = f"{why} — {after['name']} {_fmt(after['at'], tz)} came due first"
            _log(bid, {**entry, "action": "skipped", **_waited_keys(rec), "why": said})
            events.emit("supervisor", f"schedule: “{name}” at {when} skipped — {said}", business_id=bid)
            events.state(bid, "schedule")
            events.state(bid, "business")
        return
    w = waiting(b)
    if w and _waited_keys(w) == _waited_keys(rec):
        return
    db.merge_meta(bid, schedule_wait=rec)
    events.emit("supervisor", f"schedule: “{name}” at {when} waits — {why}; it starts once {waited_for(rec)} ends, "
                              f"{LATE_RULE}", business_id=bid)
    events.state(bid, "schedule")
    events.state(bid, "business")



S = {"type": "string"}
CHAT_TOOLS = [
    llm.tool("propose_schedule", "Propose the COMPLETE new schedule document (every run and event, changed or "
             "not) and a one- or two-sentence summary for the member.",
             {"schedule": {"type": "object", "description": "the complete schedule document"}, "summary": S}),
    llm.tool("ask_robot", "The request needs facts about the market that the context does not give (opening "
             "hours, cut-offs, holidays, catalogue times): an instruction for the business's robot to find them and "
             "update the schedule.", {"instruction": S, "why": S}),
    llm.tool("no_schedule_change", "The text is not a change to this business's schedule, or nothing needs to "
             "change.", {"reason": S, "suggestions": {"type": "array", "items": S}}),
]
CHAT_SYSTEM = (
    "You edit the menu schedule of ONE business in HyperC Business Builder — nothing else. A schedule says when a "
    "new opportunity menu is assembled (runs) and lists the market's key events; the app fires the runs on its own "
    "clock in the schedule's time zone. Rules: edit ONLY this business's schedule. With propose_schedule return "
    "the COMPLETE document, never a fragment or a diff. Keep everything the member did not ask to change exactly as "
    "it is (ids, names, notes, estimates). Never invent market hours, holidays, cut-offs or event times: when the "
    "request needs such facts and the context does not give them, call ask_robot with a concrete instruction for "
    "the business's robot. When the text is not about this schedule, call no_schedule_change with 2-4 short "
    "suggestions of schedule changes that are possible. The summary is one or two plain sentences for the member. "
    "context.p34_menus_a_day_cap: how many menus a day the member's P34 fit allowance lets fit for good — its daily "
    f"rate of full fits ({safety.FIT_BURST_DAYS} days' worth may go at once, then it refills continuously); null = no "
    "cap (no allowance set, or this business's fits mostly reuse its kept P34 context, which is never limited) — never "
    "zero fits. With more menus a day than it, say that some menus' fits may wait. "
    "Document rules: " + RULES)


NO_CHANGE_TEXT = "Nothing to change in the schedule for that — say which menu or event to move, add or remove."


def _menu_timings(bid: str, tz: zoneinfo.ZoneInfo) -> list[dict]:
    out = []
    for m in db.q("SELECT seq, status, trigger_label, created_at, ready_at, closed_at, phases FROM menus "
                  "WHERE business_id=? ORDER BY seq DESC LIMIT 5", (bid,)):
        ph = _phases(m["phases"])
        out.append({"menu": m["seq"], "status": m["status"], "why": m["trigger_label"],
                    "started": _fmt_day(m["created_at"], tz),
                    "assembled_in": _span(m["ready_at"] - m["created_at"]) if m["ready_at"] else None,
                    "closed_after": _span(m["closed_at"] - m["created_at"]) if m["closed_at"] else None,
                    "steps": {k: _span(_num(v["ended_at"]) - _num(v["started_at"])) for k, v in ph.items()
                              if isinstance(v, dict) and _num(v.get("started_at")) and _num(v.get("ended_at"))}})
    return out


def _chat_context(b: dict, text: str, doc: dict | None, what: str) -> str:
    from . import markets
    tz, now = _tz(doc), time.time()
    est = estimates(b, doc)
    try:
        market = markets.get(b["market_id"]) or {}
    except Exception:
        market = {}
    return json.dumps({
        "member_request": text, "schedule_is": what, "schedule": doc, "document_example": EXAMPLE,
        "now": _fmt_day(now, tz),
        "estimates_seconds": {p: {"seconds": v["seconds"], "source": v["source"]} for p, v in est.items()},
        "next_7_days": [{"run": o["name"], "at": _fmt_day(o["at"], tz)}
                        for o in _run_occ(doc, now, now + 7 * 86400)][:60],
        "recent_menus": _menu_timings(b["id"], tz), "business": b["name"],
        "market": market.get("name") or b["market_id"], "line_item": (b.get("line_item") or "")[:800],
        "autopilot": bool(b.get("autopilot")), "run_on": _run(b),
        "p34_menus_a_day_cap": _fit_cap(b) or None,
    }, default=str)[:60000]


def chat(b: dict, text: str, base: dict | None = None) -> dict:
    saved = current(b["id"])
    if base is not None:
        doc, what = base, "the member's pending proposal (not saved) — refine it"
    elif saved:
        doc, what = saved["doc"], "the saved schedule"
    else:
        doc, source = effective(b)
        what = ("derived from the old cadence setting (not saved yet)" if source == "cadence"
                else "none yet — write a new document")
    user, errs = _chat_context(b, text, doc, what), []
    for _attempt in range(2):
        prompt = user if not errs else user + "\n\n" + json.dumps(
            {"your_previous_proposal_was_rejected": errs,
             "fix": "call propose_schedule again with the COMPLETE corrected document"})
        name, args = llm.pick_action(CHAT_SYSTEM, prompt, CHAT_TOOLS, source="schedule", business_id=b["id"],
                                     max_tokens=4000)
        if not isinstance(args, dict):
            args = {}
        llm.log_decision(b["id"], "schedule chat", name, {k: v for k, v in args.items() if k != "schedule"})
        instruction = str(args.get("instruction") or "").strip()[:TEXT_MAX]
        if name == "ask_robot" and instruction:
            return {"action": "ask_robot", "instruction": instruction,
                    "summary": str(args.get("why") or "").strip()[:600]
                    or "This needs facts about the market that only the business's robot can find.", "changes": []}
        if name != "propose_schedule":
            sugg = args.get("suggestions") if isinstance(args.get("suggestions"), list) else []
            return {"action": "no_schedule_change",
                    "summary": str(args.get("reason") or "").strip()[:600] or NO_CHANGE_TEXT,
                    "suggestions": [str(s)[:120] for s in sugg if str(s).strip()][:4], "changes": []}
        prop = args.get("schedule")
        if isinstance(prop, str):
            prop = db.jload(prop, prop)
        errs = validate(prop)
        if not errs:
            prop = normalise(prop)
            if doc and _canon(doc if validate(doc) else normalise(doc)) == _canon(prop):
                return {"action": "no_schedule_change", "summary": "That is already the schedule — nothing changes.",
                        "suggestions": [], "changes": []}
            changes = _changes(doc, prop)
            return {"action": "propose_schedule", "proposal": prop, "changes": changes,
                    "summary": str(args.get("summary") or "").strip()[:600]
                    or f"A changed schedule ({len(changes)} change{'s' if len(changes) != 1 else ''}) — preview it "
                       "on the timeline before you apply it."}
    return {"action": "invalid", "errors": errs, "changes": [],
            "summary": "The assistant could not write a valid schedule for this — say it differently, or edit the "
                       "schedule below."}



def _manual_schedule(doc: dict | None) -> bool:
    """An empty or deliberately disabled schedule never authorizes an automatic menu."""
    return isinstance(doc, dict) and not any(r.get("enabled", True) for r in doc.get("runs") or [])


def _question_setting(b: dict, row: dict | None) -> dict:
    return {"version_id": (row or {}).get("id"), "cadence": b.get("cadence") or "",
            "auto_cadence": bool(b.get("auto_cadence"))}


def _remember_schedule_answer(b: dict, task: dict | None = None) -> None:
    """Remember acknowledgment only: no cadence, schedule or switch is changed."""
    task = task or {}
    db.merge_meta(b["id"], **{QUESTION_ANSWERED: {**_question_setting(b, _newest(b["id"])),
                                               "task_id": task.get("id"),
                                               "at": time.time()}})


def _rhythm_answer(answer: str) -> tuple[str, str] | None:
    a = (answer or "").strip()
    if a.lower() == OPT_DAILY.lower():
        return "24h", "Every day"
    if a.lower() == OPT_10H.lower():
        return "10h", "Every 10 hours"
    a = re.sub(r"(?i)^every\s+", "", a)
    per = _every_minutes(a)
    return (a, f"Every {a}") if per is not None and EVERY_MIN <= per <= EVERY_MAX else None


def question_answered(b: dict, *, remember: bool = False) -> bool:
    """A no-rhythm answer leaves scheduling with the member, including while its answer router works."""
    row = _newest(b["id"])
    now = _question_setting(b, row)
    ack = b["meta"].get(QUESTION_ANSWERED)
    if isinstance(ack, dict):
        same_cadence = all(ack.get(k) == now[k] for k in ("cadence", "auto_cadence"))
        return same_cadence and (ack.get("version_id") == now["version_id"] or
                                 bool(row and _manual_schedule(db.jload(row["doc"], {}))))
    if row and row.get("created_by") in MEMBER_MADE and _manual_schedule(db.jload(row["doc"], {})):
        if remember:
            _remember_schedule_answer(b)
        return True
    task = db.q1("SELECT id, answer, updated_at FROM tasks WHERE business_id=? AND list='question' "
                  "AND status='answered' AND category=? AND created_by='supervisor' AND COALESCE(ref,'')='' "
                  "AND title=? ORDER BY updated_at DESC, id DESC LIMIT 1",
                  (b["id"], CATEGORY, QUESTION_TITLE))
    if not task or not str(task.get("answer") or "").strip() or _rhythm_answer(task["answer"]):
        return False
    if row and float(task["updated_at"]) < float(row["created_at"]) and not _manual_schedule(db.jload(row["doc"], {})):
        return False
    if remember:
        _remember_schedule_answer(b, task)
    return True


def ask_next_cycle(b: dict) -> int | None:
    """An operating business went idle and nothing schedules its next menu (orchestrator.idle, the reconcile check call it then): ask the member — one open question at most."""
    from . import codex_runner, orchestrator
    with db._write_lock:
        b = db.business(b["id"]) or b
        if next_label(b) is not None:
            return None
        if question_answered(b, remember=True):
            if codex_runner.claim("UPDATE tasks SET status='dismissed', updated_at=? WHERE business_id=? "
                                  "AND list='question' AND status='open' AND category=? AND created_by='supervisor' "
                                  "AND COALESCE(ref,'')='' AND title=?",
                                  (time.time(), b["id"], CATEGORY, QUESTION_TITLE)):
                events.state(b["id"], "tasks")
            return None
        q = db.q1("SELECT id FROM tasks WHERE business_id=? AND list='question' AND status='open' AND category=? "
                  "ORDER BY id LIMIT 1", (b["id"], CATEGORY))
        if q:
            return q["id"]
        tid = orchestrator.ask(b["id"], QUESTION_TITLE, body=QUESTION_BODY, options=list(QUESTION_OPTIONS),
                               category=CATEGORY, ref="")
    events.emit("supervisor", "asked the member when the next menu should be assembled", business_id=b["id"])
    return tid


RHYTHM_ID = "rhythm"


def _rhythm_doc(b: dict, every: str, name: str) -> dict:
    saved = (current(b["id"]) or {}).get("doc") or None
    if saved and validate(saved):
        saved = None
    tz = _tz(saved) if saved else zoneinfo.ZoneInfo(_default_tz())
    last = (db.q1("SELECT MAX(created_at) t FROM menus WHERE business_id=?", (b["id"],)) or {}).get("t")
    if last:
        d = dt.datetime.fromtimestamp(last, tz)
        d = d.replace(minute=d.minute // 5 * 5, second=0, microsecond=0)
    else:
        d = dt.datetime.fromtimestamp(time.time() + 300, tz)
        d = d.replace(second=0, microsecond=0) + dt.timedelta(minutes=-d.minute % 5)
    per = scheduler_scripts.parse_every(every) or 1440
    if 1440 % per:
        run = {"id": RHYTHM_ID, "name": name, "every": every, "anchor": f"{d:%H:%M}",
               "anchor_date": d.date().isoformat(), "enabled": True}
    else:
        mins = int((d.hour * 60 + d.minute) % int(per)) % 1440
        run = {"id": RHYTHM_ID, "name": name, "every": every, "anchor": f"{mins // 60:02d}:{mins % 60:02d}",
               "enabled": True}
    note = f"Set from your answer to “{QUESTION_TITLE}”"
    if not saved:
        return {"timezone": tz.key, "events": [], "runs": [run], "notes": note}
    others = [r for r in saved.get("runs") or [] if r.get("id") != RHYTHM_ID][:MAX_RUNS - 1]
    return {**saved, "runs": others + [run]}


def _answer_hook(task: dict, answer: str) -> bool:
    if (task.get("category") != CATEGORY or task.get("created_by") != "supervisor" or not task.get("business_id")
            or (task.get("ref") or "")):
        return False
    b = db.business(task["business_id"])
    a = (answer or "").strip()
    if not b:
        return True
    rhythm = _rhythm_answer(a)
    if rhythm is None:
        if a:
            _remember_schedule_answer(b, task)
        if a.replace("’", "'").lower() == OPT_TAB.lower():
            return True
        from . import answer_router
        if answer_router.enabled():
            events.emit("supervisor", f"the answer “{a[:80]}” is not a rhythm the app understands — the robot "
                        "reads it like any other answer", business_id=b["id"])
            return False
        events.emit("supervisor", f"the answer “{a[:80]}” is not a rhythm the app understands — the Schedule "
                    "tab sets exact times", business_id=b["id"])
        db.notify(b["id"], "info", f"“{b['name']}”: set when menus are assembled on the Schedule tab.")
        return True
    every, name = rhythm
    try:
        save(b["id"], _rhythm_doc(b, every, name), by="member", note="answer to the question")
    except HTTPException as e:
        events.emit("error", f"saving the schedule from the answer failed: {e.detail}", business_id=b["id"])
        db.notify(b["id"], "warn", f"“{b['name']}”: the schedule could not be set from your answer — set it on "
                                   "the Schedule tab.")
        return True
    return True


def register_hooks(hooks: list) -> None:
    """app.py: the answer to the next-menu question is handled here, never by the needs_user resume."""
    if _answer_hook not in hooks:
        hooks.append(_answer_hook)


def copy_to(src_bid: str, dst_bid: str, *, by: str = "variant") -> None:
    """A new variant starts from its source's schedule with every run switched off: two businesses on one market account must not both start menus at the same minute until the member says so."""
    row = _newest(src_bid)
    if not row:
        return None
    doc = db.jload(row["doc"], {}) or {}
    for r in doc.get("runs") or []:
        if isinstance(r, dict):
            r["enabled"] = False
    try:
        save(dst_bid, doc, by=by, note=COPY_NOTE)
    except HTTPException as e:
        events.emit("error", f"copying the schedule failed: {e.detail}", business_id=dst_bid)
    return None


def write_files(b: dict) -> None:
    try:
        folder = pathlib.Path(b["folder"])
        doc, source, row = _effective(b)
        if not folder.is_dir() or source != "schedule":
            return
        tz, now = _tz(doc), time.time()
        evs = {e.get("id"): e for e in doc.get("events") or []}
        lines = ["# Schedule", "",
                 f"Written by the app from the saved schedule (version {_version_no(b['id'], row['id'])}, "
                 f"{BY_LABELS.get(row['created_by'], 'by ' + row['created_by'])}, {_fmt_day(row['created_at'], tz)}) — "
                 "do not edit this file. To change the schedule, write the COMPLETE document to schedule.json and run "
                 "`hcb schedule set --file schedule.json --note \"what changed and why\"`; when the member made the "
                 "current version your change waits as a proposal they review. `hcb schedule show` prints it with "
                 "the step estimates and the next run.", "",
                 f"Time zone: **{doc['timezone']}** · RUN: **{'on' if _run(b) else 'off'}** "
                 "(the member's switch: off, no menu runs at these times)", "", "## Menu runs", ""]
        for r in doc.get("runs") or []:
            extra = []
            if r.get("deadline_event"):
                extra.append(f"must be done before {evs.get(r['deadline_event'], {}).get('name')}")
            if r.get("expires_event"):
                extra.append(f"the menu expires at {evs.get(r['expires_event'], {}).get('name')}")
            if not r.get("enabled", True):
                extra.append("switched off")
            lines.append(f"- **{r['name']}** (`{r['id']}`): {_when(r)}" + "".join(f" · {x}" for x in extra)
                         + (f" — {r['notes']}" if r.get("notes") else ""))
        lines += [] if doc.get("runs") else ["- none"]
        lines += ["", "## Market events", ""]
        for e in doc.get("events") or []:
            lines.append(f"- **{e['name']}** (`{e['id']}`, {e['kind']}): {_ev_when(e)}"
                         + (f" — {e['notes']}" if e.get("notes") else ""))
        lines += [] if doc.get("events") else ["- none"]
        est = doc.get("estimates") or {}
        lines += ["", "## Estimates", "",
                  "Seconds per step written in the schedule (measured values replace them once 3 menus are measured): "
                  + (", ".join(f"{k} {v:g}" for k, v in est.items()) or "none — first guesses")
                  + f". The member places a portfolio in about {doc.get('place_minutes', DEFAULT_PLACE_MINUTES)} min."
                  + (f" A menu stays valid {doc['menu_valid_minutes']} min after it is ready."
                     if doc.get("menu_valid_minutes") else ""), "", "## Next runs", ""]
        lines += [f"- {o['name']} {_fmt_day(o['at'], tz)}" for o in _run_occ(doc, now, now + 7 * 86400)[:10]] or \
            ["- none (no run is switched on)"]
        if doc.get("notes"):
            lines += ["", "## Notes", "", doc["notes"]]
        (folder / "SCHEDULE.md").write_text("\n".join(lines) + "\n")
        (folder / "schedule.json").write_text(json.dumps(doc, indent=2, ensure_ascii=False) + "\n")
    except Exception as e:
        events.emit("error", f"writing SCHEDULE.md failed: {e}", business_id=b["id"])


def lane(b: dict) -> dict:
    """The Schedule lane on the workflow map."""
    doc, source, row = _effective(b)
    base = {"id": "schedule", "title": "Schedule", "tab": "schedule"}
    meta, run = b["meta"], _run(b)
    operating = bool(meta.get("operating_since") or meta.get("idle_since") or b.get("stage") == "monitor"
                     or any(isinstance(h, dict) and h.get("to") == "monitor" for h in meta.get("stage_history") or []))
    if source == "none":
        return {**base, "state": "attention" if operating else "idle", "label": "No schedule",
                "text": ("Nothing schedules the next menu — set it on the Schedule tab" if operating else
                         "Menus start only when you press Assemble now — set times on the Schedule tab"),
                "numbers": []}
    nxt = _next_of(b, doc, source, row, time.time())
    conf = meta.get("schedule_conflicts") or {}
    label = (f"Every {b['cadence']} · " if source == "cadence" else "") + ("RUN on" if run else "RUN off")
    state, text = "ok", f"Next: {nxt['label']}" if nxt else "No menu is scheduled — every run is switched off"
    hit = next((c for c in conf.get("runs") or [] if nxt and c.get("at") == nxt["at"] and c.get("texts")), None)
    if hit:
        state, text = "attention", f"{text} — {hit['texts'][0].split(' — ')[0]}"
    elif conf.get("all"):
        n = len(conf["all"])
        state, text = "attention", f"{text} — {n} conflict{'s' if n != 1 else ''} this week"
    if not nxt:
        state = "attention" if operating else "idle"
    elif not run:
        from . import archive
        state, text = "idle", (archive.SCHEDULE_OFF if archive.archived(b) else
                               "RUN is off — no menu runs at these times; switch RUN on (top left) to run them")
    else:
        from . import menus
        skip = menus.skip_view(b)
        if skip:
            state, text = state if skip["kind"] == "no_data" else "attention", skip["line"]
    if meta.get("schedule_proposal"):
        state, label = "attention", "The robot proposes a change"
        text = "Review it on the Schedule tab — " + (meta["schedule_proposal"].get("why") or "")
    runs_on = [r for r in doc.get("runs") or [] if isinstance(r, dict) and r.get("enabled", True)]
    return {**base, "state": state, "label": label, "text": text,
            "numbers": [{"label": "runs on", "value": str(len(runs_on))},
                        {"label": "events", "value": str(len(doc.get("events") or []))}]}



_TZ_LIST: list[str] = []


def _timezones() -> list[str]:
    """The editor's datalist (computed once; two first requests at once build it twice, never doubled)."""
    if not _TZ_LIST:
        zones = sorted(z for z in zoneinfo.available_timezones()
                       if "/" in z and not z.startswith(("posix/", "right/", "Etc/", "SystemV/"))) + ["UTC"]
        _TZ_LIST[:] = zones
    return _TZ_LIST


def _biz(bid: str) -> dict:
    b = db.business(bid)
    if not b:
        raise HTTPException(404, "unknown business")
    return b


def _proposal_view(b: dict, doc: dict | None) -> dict | None:
    p = b["meta"].get("schedule_proposal")
    if not p or not isinstance(p.get("doc"), dict):
        return None
    from .member_asks import WORDS as ASKS
    return {"doc": p["doc"], "note": p.get("note") or "", "why": p.get("why") or "", "at": p.get("at"),
            "answers": [ASKS["sched_apply"], ASKS["sched_keep"]],
            "run_id": p.get("run_id"), "changes": _changes(doc, p["doc"]),
            "label": "The robot proposes a schedule change",
            "text": (p.get("note") or "The robot did not say why") + (f" ({p['why']})" if p.get("why") else "")}


def view(b: dict) -> dict:
    from . import archive
    doc, source, row = _effective(b)
    now, tz, run = time.time(), _tz(doc), _run(b)
    nxt = _next_of(b, doc, source, row, now)
    conflicts = _refresh_conflicts(b) if source != "none" else []
    log = [{**e, "label": f"{ACTION_LABELS.get(e.get('action'), e.get('action'))}: {e.get('name')} "
                          f"({_fmt_day(e['at'], tz)})" + (f" — {e['why']}" if e.get("why") else "")}
           for e in b["meta"].get("schedule_log") or [] if isinstance(e, dict) and e.get("at")]
    if source == "schedule":
        src = (f"Your schedule — version {_version_no(b['id'], row['id'])}, "
               f"{BY_LABELS.get(row['created_by'], 'by ' + row['created_by'])}, {_fmt_day(row['created_at'], tz)}")
    elif source == "cadence":
        src = f"Every {b['cadence']} (the cadence setting) — save a schedule to set exact times and market events"
    else:
        src = "No schedule"
    held = None
    if run and nxt is None and b.get("stage") == "monitor":
        from . import flags
        held = flags.view(b, fit=flags.live_fit(b["id"]), here=True)["hold"] or None
    empty = None
    if source != "schedule":
        empty = {"label": "No schedule yet" if source == "none" else f"Following the cadence: every {b['cadence']}",
                 "text": ("Menus are assembled only when you press “Assemble a new menu now”. " if source == "none"
                          else f"A menu starts every {b['cadence']} from whenever the last one started. ")
                 + "Add the times menus should be assembled and the market's key events — or ask below in your own "
                   "words.",
                 "suggest_cadence": b.get("cadence") or b.get("recommended_cadence") or "10h"}
    return {"doc": doc, "source": source, "run": run, "auto": run, "run_held": bool(held), "timezone": tz.key,
            "next": nxt,
            "estimates": estimates(b, doc), "history": history(b["id"]),
            "proposal": _proposal_view(b, doc if source == "schedule" else None), "log": log,
            "waiting": waiting(b) if source == "schedule" else None,
            "labels": {"next": nxt["label"] if nxt else "No menu is scheduled",
                       "run": (held or "RUN is on — each scheduled menu starts by itself" if run else
                               archive.SCHEDULE_OFF if archive.archived(b) else
                               "RUN is off — no menu runs at these times; switch RUN on (top left) to run them"),
                       "source": src, "conflicts": conflicts},
            "empty": empty, "kinds": list(KINDS), "kind_labels": KIND_LABELS, "phases": list(PHASES),
            "phase_labels": PHASE_LABELS, "days": list(DAYS), "timezones": _timezones()}


def _member_screen(request: Request | None) -> bool:
    """The member's own page (never an agent, the Business chat's included, nor a guest): the timeline's lane of the chat's tasks is drawn only there — the tab's card reads the member-only …/chat/tasks."""
    if request is None:
        return False
    from . import app_access
    try:
        app_access._member_only(request)
        return True
    except HTTPException:
        return False


def _chat_lane(b: dict, start: float, end: float) -> list[dict]:
    """The timeline's lane of the chat's tasks (bizchat_tasks.timeline_items) — [] when the chat is not loaded."""
    try:
        from . import bizchat_tasks
        return bizchat_tasks.timeline_items(b, start, end)
    except Exception:
        return []


def _unknown(body: dict, allowed: set[str]) -> list[str]:
    return schemas.cap_errors([f"unknown field {schemas.short(k)} (allowed: {', '.join(sorted(allowed))})"
                               for k in body if k not in allowed])


def _note(errs: list[str], v: Any) -> str:
    if v is None:
        return ""
    if not isinstance(v, str) or len(v) > NOTE_MAX:
        errs.append(f"note: text up to {NOTE_MAX} characters")
        return ""
    return v


def _float(v: Any) -> float:
    if isinstance(v, bool) or not isinstance(v, (str, int, float)):
        return math.nan
    try:
        return float(v)
    except (ValueError, OverflowError):
        return math.nan


def _hours(errs: list[str], v: Any) -> float:
    if v is None or v == "":
        return 24.0
    n = _float(v)
    if not (math.isfinite(n) and HOURS_MIN <= n <= HOURS_MAX):
        errs.append(f"hours: from {HOURS_MIN} to {HOURS_MAX} (24, 72 or 168; got {v!r})")
        return 24.0
    return n


def _start(errs: list[str], v: Any) -> float:
    """Unix seconds; by default an hour before now, on the hour."""
    if v is None or v == "":
        return math.floor((time.time() - 3600) / 3600) * 3600
    n = _float(v)
    if not (math.isfinite(n) and START_MIN <= n <= START_MAX):
        errs.append(f"start: unix seconds between 2000 and 2100 (got {v!r})")
        return 0.0
    return n


@router.get("/api/businesses/{bid}/schedule")
def get_schedule(bid: str):
    return view(_biz(bid))


@router.put("/api/businesses/{bid}/schedule")
def put_schedule(bid: str, body: dict = Body(...)):
    _biz(bid)
    body = body or {}
    errs = _unknown(body, {"doc", "note"})
    note = _note(errs, body.get("note"))
    errs += ["doc: required — the complete schedule document"] if body.get("doc") is None else validate(body["doc"])
    if errs:
        raise HTTPException(422, {"errors": errs})
    res = save(bid, body["doc"], by="member", note=note)
    return {**view(db.business(bid)), **res}


@router.post("/api/businesses/{bid}/schedule/restore")
def restore_schedule(bid: str, body: dict = Body(...)):
    _biz(bid)
    body = body or {}
    errs = _unknown(body, {"version_id"})
    vid = body.get("version_id")
    if isinstance(vid, bool) or not isinstance(vid, int) or not 0 < vid < 2 ** 63:
        errs.append("version_id: the id of a version in the history")
    if errs:
        raise HTTPException(422, {"errors": errs})
    res = restore(bid, vid, by="member")
    return {**view(db.business(bid)), **res}


@router.get("/api/businesses/{bid}/schedule/timeline")
def get_timeline(bid: str, request: Request, start: str | None = None, hours: str | None = None,
                 compact: str | None = None):
    b = _biz(bid)
    errs: list[str] = []
    h, s = _hours(errs, hours), _start(errs, start)
    if compact not in (None, "", "0", "1"):
        errs.append(f"compact: 1 (the Overview's preview: no past menus, no other businesses) or 0 (got {compact!r})")
    if errs:
        raise HTTPException(422, {"errors": errs})
    return timeline(b, s, h, compact=compact == "1", chat=_member_screen(request))


@router.post("/api/businesses/{bid}/schedule/preview")
def preview(bid: str, request: Request, body: dict = Body(...)):
    b = _biz(bid)
    body = body or {}
    errs = _unknown(body, {"doc", "hours", "start"})
    h, s = _hours(errs, body.get("hours")), _start(errs, body.get("start"))
    errs += ["doc: required — the draft schedule document"] if body.get("doc") is None else validate(body["doc"])
    if errs:
        raise HTTPException(422, {"errors": errs})
    doc = normalise(body["doc"])
    out = timeline(b, s, h, doc=doc, chat=_member_screen(request))
    saved = current(bid)
    out["changes"] = _changes(saved["doc"] if saved else None, doc)
    return out


@router.post("/api/businesses/{bid}/schedule/chat")
def chat_route(bid: str, body: dict = Body(...)):
    from . import archive, orchestrator
    b = _biz(bid)
    archive.refuse_if_archived(b)
    body = body or {}
    errs = _unknown(body, {"text", "base"})
    text = body.get("text")
    if not isinstance(text, str) or not text.strip():
        errs.append("text: required — what to change, in your own words")
    elif len(text) > TEXT_MAX:
        errs.append(f"text: at most {TEXT_MAX:,} characters")
    base = body.get("base")
    if base is not None:
        errs += [f"base: {e}" for e in validate(base)]
    if errs:
        raise HTTPException(422, {"errors": errs})
    try:
        out = chat(b, text.strip(), normalise(base) if base is not None else None)
    except llm.BudgetExhausted as e:
        orchestrator.enter_budget_pause(str(e))
        raise HTTPException(402, "token budget exhausted")
    except llm.LLMError as e:
        raise HTTPException(409, str(e))
    from . import answer_router
    if out.get("action") == "no_schedule_change" and answer_router.enabled():
        out["route_offer"] = answer_router.offer("schedule")
    return out


ROBOT_PROMPT = (
    "The member asks about this business's menu schedule:\n> {instruction}\n\n"
    "Read SCHEDULE.md and schedule.json (`hcb schedule show` prints the document, the step estimates and the next "
    "run). Find the facts the change needs (market hours, cut-offs, holidays, catalogue times) on the market's own "
    "pages, in your research and in memory — never invent them; say where each one comes from in the run's or "
    "event's notes. Write the COMPLETE document to schedule.json and save it with `hcb schedule set --file "
    "schedule.json --note \"what changed and why\"` (when the member made the current version, it waits as a "
    "proposal they review). Change nothing else of the business. If only the member can answer, end with "
    "`hcb blocked --reason need_user` and the exact question.")


@router.post("/api/businesses/{bid}/schedule/robot")
def robot_route(bid: str, body: dict = Body(...)):
    b = _biz(bid)
    body = body or {}
    errs = _unknown(body, {"instruction"})
    ins = body.get("instruction")
    if not isinstance(ins, str) or not ins.strip():
        errs.append("instruction: required — what the robot should find out or change")
    elif len(ins) > TEXT_MAX:
        errs.append(f"instruction: at most {TEXT_MAX:,} characters")
    if errs:
        raise HTTPException(422, {"errors": errs})
    ok, why = safety.allow("run", b)
    if not ok:
        raise HTTPException(409, f"A robot cannot start now: {why}")
    rid = start_robot(b, ins)
    if not rid:
        raise HTTPException(409, "A robot is already working on the schedule — wait for it to finish")
    return {"ok": True, "run_id": rid}


def start_robot(b: dict, instruction: str, *, extra: str = "") -> str | None:
    from . import orchestrator, prompts
    ins = instruction.strip()
    rid = orchestrator.queue_subtask(b, "schedule", "Schedule · " + " ".join(ins.split())[:60],
                                     prompts.action_prompt(ROBOT_PROMPT.format(instruction=ins) + extra, None),
                                     member=True)
    if rid:
        events.emit("user", f"asked a robot about the schedule: {ins[:200]}", business_id=b["id"], run_id=rid)
    return rid


@router.post("/api/businesses/{bid}/schedule/proposal")
def proposal_route(bid: str, body: dict = Body(...)):
    """Apply or reject the robot's pending schedule proposal."""
    b = _biz(bid)
    body = body or {}
    errs = _unknown(body, {"apply"})
    if not isinstance(body.get("apply"), bool):
        errs.append("apply: true (apply the robot's proposal) or false (reject it)")
    if errs:
        raise HTTPException(422, {"errors": errs})
    prop = b["meta"].get("schedule_proposal")
    if not prop or not isinstance(prop.get("doc"), dict):
        raise HTTPException(409, "There is no schedule proposal to apply — it was applied or rejected already")
    if body["apply"]:
        res = save(bid, prop["doc"], by="member", note="applied the robot's proposal"
                   + (f": {prop['note']}" if prop.get("note") else ""))
    else:
        res = {"ok": True, "stored": "rejected"}
        events.emit("user", "rejected the robot's schedule proposal", business_id=bid)
    db.merge_meta(bid, schedule_proposal=None)
    if not body["apply"]:
        write_files(db.business(bid))
    events.state(bid, "schedule")
    events.state(bid, "business")
    from . import member_asks
    member_asks._guard("the schedule", member_asks.schedule_change, b, bid=bid)
    return {**view(db.business(bid)), **res}



def register_agent_commands() -> None:
    """`hcb schedule show` / `hcb schedule set` (app.py calls this once, after every module is imported)."""
    from .agent_api import Bad, _b, _emit, handler

    @handler("schedule_show")
    def schedule_show(ctx, body):
        b = _b(ctx)
        doc, source, row = _effective(b)
        return {"ok": True, "doc": doc, "source": source, "next": _next_of(b, doc, source, row, time.time()),
                "conflicts": _refresh_conflicts(b) if source != "none" else [],
                "estimates": estimates(b, doc), "history": history(b["id"], 10),
                "proposal": b["meta"].get("schedule_proposal"), "run_on": _run(b),
                "automatic": _run(b), "rules": RULES, "example": EXAMPLE}

    @handler("schedule_set")
    def schedule_set(ctx, body):
        b = _b(ctx)
        if not isinstance(body, dict):
            raise Bad("the body must be a JSON object: {\"doc\": {…the complete schedule…}, \"note\": \"why\"}")
        errs = _unknown(body, {"doc", "note"})
        note = _note(errs, body.get("note"))
        doc = body.get("doc")
        if isinstance(doc, str):
            try:
                doc = json.loads(doc)
            except ValueError:
                errs.append("doc: not JSON — pass the file with --file schedule.json")
                doc = False
        if doc is None:
            errs.append("doc: required — the COMPLETE schedule document (`hcb schedule set --file schedule.json`; "
                        "`hcb schedule show` prints the current one)")
        elif doc is not False:
            errs += validate(doc)
        if errs:
            raise Bad(errs)
        res = save(b["id"], doc, by="robot", note=note, run_id=ctx.get("run_id"))
        _emit(ctx, "tool", f"schedule {res['stored']}" + (f" — {res['why']}" if res.get("why") else ""))
        return {**res, "ok": True}
