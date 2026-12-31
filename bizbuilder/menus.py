from __future__ import annotations

import datetime as dt
import math
import os
import pathlib
import re
import sqlite3
import tempfile
import threading
import time
from typing import Any
from zoneinfo import ZoneInfo

from fastapi import APIRouter, Body, HTTPException, Request

from . import db, events, p34, predictions, prompts, scheduler_scripts
from . import workflow_schema

router = APIRouter()

OPEN = ("assembling", "ready", "fitting", "fitted", "proposed")
CLOSED = ("executed", "no_trade", "failed", "expired", "superseded")
PHASES = ("fetch", "match", "assemble", "validate")
ROBOT_PHASES = ("fetch", "match", "assemble")
PLACED = ("committed", "open", "settled", "closed", "cancel_requested")
RUNS_DIR = "menu_runs"
HISTORY_MENUS = 10
INSTRUCTIONS_MAX = 20_000
INSTRUCTIONS_EXCERPT = 1500
FILE_MAX = 200_000
RUNBOOK_SHOWN = 50_000
EXCLUDED_MAX = 500
DEFAULT_VALID_S = 24 * 3600
MODEL_RE = re.compile(r"^[A-Za-z0-9._:/-]{1,80}$")
_COLUMNS = {"phase", "trigger", "trigger_label", "folder", "phases", "counts", "excluded", "instructions", "error",
            "note", "steps_back", "run_id", "fit_id", "trade_id", "data_version", "ready_at", "closed_at",
            "expires_at", "meta"}

STATUS_WORDS = {"ready": "ready for P34", "fitting": "P34 fit", "fitted": "fitted", "proposed": "portfolio proposed",
                "executed": "placed", "no_trade": "no trade", "failed": "failed", "expired": "expired",
                "superseded": "replaced"}
PHASE_WORDS = {"fetch": "fetching", "match": "matching", "assemble": "assembling", "validate": "validating"}
PHASE_TEXT = {"fetch": "fetching the offers", "match": "matching them to the history",
              "assemble": "building the menu", "validate": "checking it with P34"}
STATES = {"assembling": "working", "ready": "waiting", "fitting": "working", "fitted": "working",
          "proposed": "attention", "executed": "ok", "no_trade": "ok", "failed": "attention", "expired": "idle",
          "superseded": "idle"}
TRIGGER_LABELS = {"first": "First menu", "stage": "The business is at First menu", "cycle": "New cycle",
                  "cadence": "Cadence", "member": "Assembled on request", "robot": "Opened by the robot",
                  "fit": "Fit without an assembled menu", "retry": "Retry with the data collected meanwhile",
                  "warmed": "Assembled on P34's fresh cache"}
STEP_TITLES = {"build": "Fetch, match and assemble", "fetch": "Fetch", "match": "Match", "assemble": "Assemble",
               "validate": "Validate", "fit": "P34 fit", "portfolio": "Portfolio"}
EXPIRES_BY = {"robot": "the robot's valid-until", "event": "the schedule's expiry event",
              "schedule": "the schedule's menu validity", "period": "the schedule's next menu (valid for one period)",
              "data_status": "the data status's valid-until",
              "cadence": "one cadence period", "default": "24 hours after it was ready",
              "late_fit": "a fresh validity from when the result of its kept fit landed"}

RUNBOOK_TEMPLATE = """\
# Menu runbook — how this business assembles a menu

Yours to keep current: the app only creates this file. Every new menu starts from it, so write down the steps
that worked, in order, with the exact commands, scripts and files — the next run (maybe a fresh conversation)
repeats them from here. The member's own instructions are in INSTRUCTIONS.md and win where the two disagree.
HISTORY.md (written by the app) shows how the last menus went.

## 1. Fetch
- Where the fresh offers come from (collectors, pages, APIs), the command that refreshes them, how long it takes.
- `hcb menu phase fetch --rows N` when it is done (optional; it feeds the schedule's timeline).

## 2. Match
- How the offers are matched to the keys of the historical menus (which script, which columns).

## 3. Assemble
- How data/current_menu.* is built: columns, the key rule, the qty options, the checks before validating.
- Items we already hold stay IN the menu; the propose later orders only the units we do not hold (POSITIONS.md).

## 4. Validate and choose the fit
- `hcb p34 validate` until ok. Read FIT_ATTEMPTS.md, then
  `hcb menu ready --model M --why "…"` and `hcb done`.

## Known problems and their fixes
- (date) what went wrong — what fixed it.
"""


class MenuRefused(Exception):
    pass


def register_agent_commands() -> None:
    """The robots' `hcb menu …` commands."""
    from .agent_api import handler
    for name, fn in (("menu_show", _cmd_show), ("menu_list", _cmd_list), ("menu_phase", _cmd_phase),
                     ("menu_ready", _cmd_ready),
                     ("menu_no_trade", _cmd_no_trade), ("menu_fail", _cmd_fail),
                     ("menu_reassemble", _cmd_reassemble)):
        handler(name)(fn)



def _dec(m: dict | None) -> dict | None:
    """A menus row with its JSON columns decoded (idempotent: a decoded row passes through)."""
    if not m:
        return None
    m = dict(m)
    for k, default in (("phases", {}), ("counts", {}), ("excluded", []), ("meta", {})):
        v = m.get(k)
        if v is None or isinstance(v, str):
            v = db.jload(v, default)
        m[k] = v if isinstance(v, type(default)) else type(default)()
    return m


def current(bid: str) -> dict | None:
    """The business's open menu (at most one), or None."""
    marks = ",".join("?" for _ in OPEN)
    return _dec(db.q1(f"SELECT * FROM menus WHERE business_id=? AND status IN ({marks}) ORDER BY seq DESC LIMIT 1",
                      (bid, *OPEN)))


def get(mid: str | None) -> dict | None:
    return _dec(db.q1("SELECT * FROM menus WHERE id=?", (mid,))) if mid else None


def latest(bid: str) -> dict | None:
    """The newest menu, open or closed (an open one is always the newest: it is created last)."""
    return _dec(db.q1("SELECT * FROM menus WHERE business_id=? ORDER BY seq DESC LIMIT 1", (bid,)))


def ref(mid: str | None) -> dict | None:
    m = db.q1("SELECT id, seq, status FROM menus WHERE id=?", (mid,)) if mid else None
    return {"id": m["id"], "seq": m["seq"], "status": m["status"], "label": f"Menu #{m['seq']}"} if m else None


def ref_label(ref_: str | None, *, seq: int | None = None, lower: bool = False) -> str:
    kind, _, oid = (ref_ or "").partition(":")
    if kind == "menu":
        if seq is None:
            r = ref(oid)
            seq = r["seq"] if r else None
        text = f"Menu #{seq}" if seq is not None else "A menu"
    elif kind == "portfolio" and oid:
        text = f"Portfolio #{oid}"
    else:
        return ""
    return text[0].lower() + text[1:] if lower else text


def operating(b: dict) -> bool:
    from . import test_trades
    meta = b.get("meta") or {}
    if isinstance(meta, str):
        meta = db.jload(meta, {}) or {}
    if meta.get("operating_since") or b.get("stage") == "monitor":
        return True
    if any(isinstance(s, dict) and s.get("to") == "monitor" for s in meta.get("stage_history") or []):
        return True
    marks = ",".join("?" for _ in PLACED)
    return bool(db.q1(f"SELECT 1 FROM trades WHERE business_id=? AND status IN ({marks}) AND "
                      f"{test_trades.not_test_sql()} LIMIT 1", (b["id"], *PLACED)))


def _live_fit(m: dict | None) -> dict | None:
    if not m:
        return None
    if m.get("fit_id"):
        f = db.q1("SELECT id, status FROM fits WHERE id=?", (m["fit_id"],))
        if f and f["status"] in p34.LIVE:
            return f
    if m.get("status") == "fitting":
        f = db.q1("SELECT id, status, menu_id FROM fits WHERE business_id=? ORDER BY submitted_at DESC LIMIT 1",
                  (m["business_id"],))
        if f and f["status"] in p34.LIVE and f.get("menu_id") in (None, "", m["id"]):
            return f
    return None


def _business_live_fit(bid: str) -> dict | None:
    f = db.q1("SELECT id, status, released_at FROM fits WHERE business_id=? ORDER BY submitted_at DESC LIMIT 1", (bid,))
    return f if f and f["status"] in p34.LIVE and not f.get("released_at") else None


OPERATING = "Operating"
OPERATES = "collects data, watches placed orders, runs menus on its schedule"
BETWEEN_SHORT = "next menu"
BETWEEN_SOON = "next menu soon"
COLLECTING = "collecting data"
WATCHING = "watching {n} placed portfolio{s}"
UNSCHEDULED = "nothing scheduled; set a schedule"
UNSCHEDULED_SHORT = "nothing scheduled"
LIVE_PLACED = ("committed", "open", "cancel_requested")


def doing_words(collecting: dict | None, watching: int = 0) -> str:
    parts = [COLLECTING] if collecting and collecting.get("on") else []
    if watching:
        parts.append(WATCHING.format(n=watching, s="" if watching == 1 else "s"))
    return ", ".join(parts)


def operate_words(b: dict, between: Any = None, since: str = "", selling: str = "") -> tuple[str, str]:
    from . import flags
    on = f"Set up — operating{f' since {since}' if since else ''}"
    why = flags.stopped(b, selling=selling)
    if why is None:
        if isinstance(between, dict) and between.get("scheduled") is False:
            return f"{on}; {flags.NOTHING_SCHEDULED.lower()}: {flags.UNSCHEDULED_WORDS}", "attention"
        return f"{on}: {OPERATES}", "ok"
    if not flags.data_on(b):
        return f"Set up — {why}", "off"
    if not flags.run_on(b):
        return f"Set up — {why}", "idle"
    return f"{on}; on hold: {why}", "attention"


def _next_when(nxt: dict) -> str:
    return nxt["when"] if nxt.get("timed") and nxt.get("at") and nxt.get("when") else nxt["label"]


def operate_line(nxt: dict | None, *, live: bool = False) -> str:
    if not nxt or not nxt.get("label"):
        return f"{OPERATING} — {UNSCHEDULED}"
    return f"{OPERATING} — next menu {_next_when(nxt) if live else nxt['label']}"


def between(b: dict, *, active: Any, live_fit: bool, open_menu: dict | None, nxt: dict | None,
            now: float | None = None, collecting: dict | None = None, watching: int = 0,
            asked: bool = False) -> dict | None:
    from . import flags, orchestrator
    if b.get("stage") != "monitor" or not b.get("started") or b.get("status") != "running" or not flags.run_on(b):
        return None
    if active or live_fit or open_menu or orchestrator.upstream_waiting(b, now):
        return None
    doing = doing_words(collecting, watching)
    watched = WATCHING.format(n=watching, s="" if watching == 1 else "s") if watching else ""
    if not nxt or not nxt.get("label"):
        words = flags.unscheduled_words(asked)
        return {"label": words[:1].upper() + words[1:], "short": UNSCHEDULED_SHORT, "at": None, "prefix": "",
                "done": "",
                "tip": f"{OPERATING}{': ' + doing if doing else ''} — but nothing schedules the next menu (no saved "
                       f"schedule, no cadence, or every run switched off): {words}. {flags.RUN_STAYS_ON}",
                "robot": operate_line(None, live=True), "doing": doing, "watching": watched, "state": "attention",
                "scheduled": False, "asked": bool(asked)}
    timed = bool(nxt.get("timed") and nxt.get("at"))
    when = _next_when(nxt)
    return {"label": f"{OPERATING} — {doing + '; ' if doing else ''}next menu {when}",
            "short": BETWEEN_SHORT if timed else BETWEEN_SOON,
            "at": float(nxt["at"]) if timed else None,
            "prefix": (nxt.get("prefix") or "") if timed else "", "done": (nxt.get("done") or "") if timed else "",
            "tip": f"{OPERATING} between two menus{': ' + doing if doing else ''} — the next menu starts by itself: "
                   f"{when} (RUN is on)",
            "robot": operate_line(nxt, live=True), "doing": doing, "watching": watched, "state": "idle",
            "scheduled": True, "asked": bool(asked)}


def watched_count(bid: str) -> int:
    """How many of its portfolios are placed and still at the market (LIVE_PLACED) — one indexed read."""
    marks = ",".join("?" for _ in LIVE_PLACED)
    r = db.q1(f"SELECT COUNT(*) n FROM trades WHERE business_id=? AND status IN ({marks})", (bid, *LIVE_PLACED))
    return int((r or {}).get("n") or 0)


_READ = object()


def between_now(b: dict, active: list[dict] | None = None, fit: dict | None = None,
                now: float | None = None, collecting: Any = _READ) -> dict | None:
    from . import datastream, flags, orchestrator, schedule
    if b.get("stage") != "monitor" or b.get("status") != "running" or not flags.run_on(b) \
            or orchestrator.upstream_waiting(b, now):
        return None
    if active is None:
        active = orchestrator.active_runs(b["id"])
    f = fit if fit is not None else orchestrator.latest_fit(b["id"])
    live = orchestrator.holds_business(f)
    om = None if active or live else current(b["id"])
    if active or live or om:
        return None
    asked = bool(db.q1("SELECT id FROM tasks WHERE business_id=? AND list='question' AND status='open' AND category=? "
                       "LIMIT 1", (b["id"], schedule.CATEGORY)))
    if collecting is _READ:
        collecting = datastream.collecting(b)
    return between(b, active=active, live_fit=live, open_menu=om, nxt=schedule.next_label(b), now=now,
                   collecting=collecting, watching=watched_count(b["id"]), asked=asked)



def move(mid: str, frm: tuple, to: str, **fields: Any) -> bool:
    """The one way a menu changes status: `UPDATE menus SET status=<to>, … WHERE id=? AND status IN (<frm>)`."""
    return _move(mid, frm, to, **fields)


def _move(mid: str, frm: tuple, to: str, *, where: str = "", **fields: Any) -> bool:
    from . import codex_runner
    if to not in OPEN + CLOSED:
        raise ValueError(f"unknown menu status {to!r}")
    bad = set(fields) - _COLUMNS
    if bad:
        raise ValueError(f"not a menus column: {sorted(bad)}")
    now = time.time()
    if to in CLOSED:
        fields.setdefault("closed_at", now)
    sets, args = ["status=?", "updated_at=?"], [to, now]
    for k, v in fields.items():
        if k == "meta":
            sets.append("meta=json_patch(COALESCE(meta,'{}'), ?)")
            args.append(db.jdump(v or {}))
        else:
            sets.append(f"{k}=?")
            args.append(db.jdump(v) if isinstance(v, (dict, list)) else v)
    marks = ",".join("?" for _ in frm)
    sql = f"UPDATE menus SET {', '.join(sets)} WHERE id=? AND status IN ({marks})" + (f" AND {where}" if where else "")
    with db._write_lock:
        seen = db.journal_peek("menus", mid)
        try:
            won = codex_runner.claim(sql, (*args, mid, *frm))
        except sqlite3.IntegrityError:
            db.connect().rollback()
            return False
    if won:
        db.journal_moved(seen, to, fields)
        _after_move(mid, to)
    return won


def _patch_meta(mid: str, patch: dict) -> None:
    db.x("UPDATE menus SET meta=json_patch(COALESCE(meta,'{}'), ?), updated_at=? WHERE id=?",
         (db.jdump(patch), time.time(), mid))


def _after_move(mid: str, to: str) -> None:
    m = get(mid)
    if not m:
        return
    bid = m["business_id"]
    if to in CLOSED:
        from . import business_repair
        business_repair.menu_closed(m)
        if db.q1("SELECT 1 FROM tasks WHERE business_id=? AND ref=? AND list='checklist' AND status='open'",
                 (bid, f"menu:{mid}")):
            db.x("UPDATE tasks SET status='dismissed', answer=COALESCE(answer, ?), updated_at=? WHERE business_id=? "
                 "AND ref=? AND list='checklist' AND status='open'",
                 (f"(menu #{m['seq']} closed — {STATUS_WORDS.get(to, to)})", time.time(), bid, f"menu:{mid}"))
            events.state(bid, "checklist")
        n = db.q1("SELECT COUNT(*) n FROM tasks WHERE business_id=? AND ref=? AND list='question' AND status='open'",
                  (bid, f"menu:{mid}"))["n"]
        if n:
            db.x("UPDATE tasks SET status='dismissed', body=COALESCE(body,'') || ?, updated_at=? WHERE business_id=? "
                 "AND ref=? AND list='question' AND status='open'",
                 (f"\n\n(menu #{m['seq']} closed)", time.time(), bid, f"menu:{mid}"))
            events.state(bid, "tasks")
            from . import orchestrator
            orchestrator.requeue_waited_question(bid, f"menu:{mid}",
                                                 f"Menu #{m['seq']} closed ({STATUS_WORDS.get(to, to)})")
    events.state(bid, "menus")
    b = db.business(bid)
    if b and to == "ready" and (b.get("meta") or {}).get("menu_retry_at"):
        db.merge_meta(bid, menu_retry_at=None, menu_retry_seq=None)
        b = db.business(bid) or b
    if b:
        _write_menu_md(b, m)
        _write_history(b)


def _trigger_label(trigger: str, label: str) -> str:
    if trigger.startswith("schedule:"):
        return f"Scheduled: {label or trigger.split(':', 1)[1]}"[:200]
    return (label or TRIGGER_LABELS.get(trigger) or trigger or "New menu")[:200]


def _data_version(bid: str) -> int | None:
    try:
        from . import datastream
        v = datastream.latest_version(bid)
        return int(v["version"]) if v and v.get("version") is not None else None
    except Exception:
        return None


def open(b: dict, trigger: str, label: str = "") -> dict:
    """A new cycle's menu."""
    return _open(b, trigger, label, replace=True)


def _open(b: dict, trigger: str, label: str = "", *, replace: bool = True) -> dict:
    bid = b["id"]
    tlabel = _trigger_label(trigger, label)
    now = time.time()
    with db._write_lock:
        cur = current(bid)
        if cur and not replace:
            return cur
        seq = int((db.q1("SELECT MAX(seq) s FROM menus WHERE business_id=?", (bid,)) or {}).get("s") or 0) + 1
        if cur:
            if _live_fit(cur):
                raise MenuRefused(f"menu #{cur['seq']} has a live P34 fit — wait for it or cancel it first")
            marks = ",".join("?" for _ in PLACED)
            placed = db.q1(f"SELECT id FROM trades WHERE menu_id=? AND status IN ({marks}) LIMIT 1",
                           (cur["id"], *PLACED))
            if placed:
                to, note = "executed", f"portfolio #{placed['id']} was placed"
            elif cur["status"] in ("fitted", "proposed"):
                to, note = "no_trade", f"nothing was placed before menu #{seq} started ({tlabel})"
            else:
                to, note = "superseded", f"replaced by menu #{seq} ({tlabel})"
            _move(cur["id"], (cur["status"],), to, note=note[:500])
        mid = db.new_id("menu")
        row = {"id": mid, "business_id": bid, "seq": seq, "status": "assembling", "phase": "fetch",
               "trigger": trigger[:120], "trigger_label": tlabel, "folder": f"{RUNS_DIR}/{seq}-{mid[-6:]}",
               "phases": db.jdump({"fetch": {"started_at": now}}), "counts": "{}", "excluded": "[]",
               "instructions": (b.get("menu_instructions") or "")[:INSTRUCTIONS_MAX], "error": "", "note": "",
               "steps_back": 0, "data_version": _data_version(bid), "created_at": now, "updated_at": now,
               "meta": "{}"}
        try:
            db.insert("menus", row)
        except sqlite3.IntegrityError:
            db.connect().rollback()
            again = current(bid)
            if again:
                return again
            raise
    m = get(mid)
    events.emit("supervisor", f"menu #{seq} opened — {tlabel}", business_id=bid)
    events.state(bid, "menus")
    write_files(db.business(bid) or b)
    return m


def _close_segments(ph: dict, now: float, keep: str | None = None) -> dict:
    """End every running phase segment except `keep`."""
    out = {k: dict(v) for k, v in ph.items() if isinstance(v, dict)}
    for k, seg in out.items():
        if k != keep and seg.get("started_at") and not seg.get("ended_at"):
            seg["ended_at"] = now
    return out


def _ready_phases(ph: dict, now: float) -> dict:
    """Phases at ready: running segments end; a menu the robot never stamped records one `build` segment for fetch+match+assemble (the schedule splits it by the ratios of stamped menus)."""
    out = _close_segments(ph, now)
    stamped = any(seg.get("by") == "robot" for seg in out.values())
    if not stamped and "build" not in out:
        start = (out.get("fetch") or {}).get("started_at") or now
        end = (out.get("validate") or {}).get("started_at") or now
        for k in ROBOT_PHASES:
            out.pop(k, None)
        out["build"] = {"started_at": start, "ended_at": end}
    return out


def _expiry(b: dict, m: dict, now: float, valid_until: Any = None) -> tuple[float, str]:
    from .cleanup import parse_ts
    vu = parse_ts(valid_until)
    if vu and vu > now:
        return vu, "robot"
    doc = None
    try:
        from . import schedule
        doc, _src = schedule.effective(b)
    except Exception:
        doc = None
    doc = doc if isinstance(doc, dict) else None
    trig = m.get("trigger") or ""
    if doc and trig.startswith("schedule:"):
        run = next((r for r in doc.get("runs") or [] if isinstance(r, dict) and r.get("id") == trig.split(":", 1)[1]),
                   None)
        ev = (run or {}).get("expires_event")
        if ev:
            try:
                from . import schedule
                only = {**doc, "runs": [], "events": [e for e in doc.get("events") or []
                                                      if isinstance(e, dict) and e.get("id") == ev]}
                occ = schedule.occurrences(only, now, now + 8 * 86400) or {}
                ats = [float(e["at"]) for e in occ.get("events") or []
                       if isinstance(e, dict) and (e.get("event_id") or e.get("id")) == ev and e.get("at")
                       and float(e["at"]) > now]
                if ats:
                    return min(ats), "event"
            except Exception:
                pass
    try:
        mins = float((doc or {}).get("menu_valid_minutes") or 0)
    except (TypeError, ValueError):
        mins = 0
    if mins > 0:
        end = _period_end(doc, mins, now)
        return (end, "period") if end and end < now + mins * 60 else (now + mins * 60, "schedule")
    ds = db.q1("SELECT reported FROM data_status WHERE business_id=?", (b["id"],)) or {}
    rep = db.jload(ds.get("reported"), {}) or {}
    cm = rep.get("current_menu") if isinstance(rep, dict) else None
    vu = parse_ts(cm.get("valid_until")) if isinstance(cm, dict) else None
    if vu and vu > now:
        return vu, "data_status"
    per = scheduler_scripts.parse_every(b.get("cadence") or "")
    if per and per > 0:
        return now + per * 60, "cadence"
    return now + DEFAULT_VALID_S, "default"


def _period_end(doc: dict | None, mins: float, now: float) -> float | None:
    from . import schedule
    runs = [r for r in (doc or {}).get("runs") or [] if isinstance(r, dict) and r.get("enabled", True)
            and r.get("days") is None and abs((schedule._every_minutes(r.get("every")) or 0) - mins) < 0.5]
    if not runs:
        return None
    try:
        nxt = schedule.next_run({**doc, "runs": runs}, now)
    except Exception:
        return None
    return float(nxt["at"]) if nxt else None


def robot_came_late(b: dict, m: dict) -> bool:
    from . import codex_runner, schedule
    trig = str(m.get("trigger") or "")
    if m.get("ready_at") or m.get("steps_back") or not trig.startswith("schedule:"):
        return False
    first = db.q1("SELECT MIN(started_at) at FROM runs WHERE business_id=? AND kind='main' AND json_valid(meta) "
                  "AND json_extract(meta,'$.menu.id')=? AND (status!='interrupted' OR json_extract(meta,?))",
                  (b["id"], m["id"], "$." + codex_runner.MEMORY_STOP))["at"]
    if not first:
        return False
    then = db.q1("SELECT doc, created_at FROM schedule_versions WHERE business_id=? AND created_at<=? "
                 "ORDER BY id DESC LIMIT 1", (b["id"], first)) or {}
    doc = db.jload(then.get("doc"), {}) or schedule.effective(b)[0] or {}
    runs = [r for r in doc.get("runs") or [] if isinstance(r, dict) and r.get("enabled", True)]
    own = [r for r in runs if r.get("id") == trig.split(":", 1)[1]]
    nxt = schedule.next_run({**doc, "runs": own or runs}, max(m["created_at"], then.get("created_at") or 0))
    return bool(nxt and first >= nxt["at"])


def mark_ready(b: dict, m: dict, *, valid_until: Any = None) -> None:
    from . import codex_runner
    m = get(m["id"]) if m and m.get("id") else None
    if not m or m["ready_at"] is not None or m["status"] in CLOSED:
        return
    now = time.time()
    exp, by = _expiry(b, m, now, valid_until)
    phases = _ready_phases(m["phases"], now)
    if m["status"] == "assembling":
        won = _move(m["id"], ("assembling",), "ready", where="ready_at IS NULL", ready_at=now, expires_at=exp,
                    phases=phases, phase="validate", meta={"expires_by": by})
    else:
        won = codex_runner.claim(
            "UPDATE menus SET ready_at=?, expires_at=?, phases=?, meta=json_patch(COALESCE(meta,'{}'), ?), "
            "updated_at=? WHERE id=? AND ready_at IS NULL",
            (now, exp, db.jdump(phases), db.jdump({"expires_by": by}), now, m["id"]))
        if won:
            _after_move(m["id"], m["status"])
    if won:
        events.emit("supervisor", f"menu #{m['seq']} is ready for P34 (valid until {_utc(exp)}, from "
                                  f"{EXPIRES_BY[by]})", business_id=b["id"])
        refresh_exclusions(b, force=True)


def _step_back(b: dict, m: dict, why: str, *, who: str, reassembled: bool = False) -> bool:
    now = time.time()
    ph = _close_segments(m["phases"], now)
    ph.pop("validate", None)
    ph["assemble"] = {"started_at": now, "by": "stepback", "note": why[:200]}
    steps = (m["meta"].get("steps") or [])[-19:] + [{"at": now, "from": m["status"], "why": why[:300], "who": who}]
    patch: dict = {"steps": steps}
    if reassembled:
        patch.update(reassembled_at=now, reassembled_by=who)
    won = _move(m["id"], (m["status"],), "assembling", phase="assemble", phases=ph,
                steps_back=int(m["steps_back"] or 0) + 1, note=why[:500], ready_at=None, expires_at=None, meta=patch)
    if won:
        events.emit("supervisor", f"menu #{m['seq']} stepped back to assembling ({why[:200]})", business_id=b["id"])
        _settle_rejected_fit(b, m)
    return won


def _settle_rejected_fit(b: dict, m: dict) -> None:
    """The menu stepped back while a fit of it had finished but was not handed on yet (it ended while the robot's run still worked: meta.fit_deferred; or while a pause held the business)."""
    from . import attempts, orchestrator
    bid = b["id"]
    fid = (db.business(bid) or b)["meta"].get("fit_deferred")
    for f in db.q("SELECT * FROM fits WHERE business_id=? AND status IN ('done','failed') AND handled_at IS NULL "
                  "AND (id=? OR (id=? AND menu_id=?))", (bid, m.get("fit_id") or "", fid or "", m["id"])):
        if not orchestrator.claim_fit(f["id"]):
            continue
        if (db.business(bid) or b)["meta"].get("fit_deferred") == f["id"]:
            db.merge_meta(bid, fit_deferred=None, fit_deferred_at=None)
        attempts.on_fit_terminal(b, f)
        events.emit("supervisor", f"P34 fit {f['id']} of menu #{m['seq']} ({f['status']}) is recorded and not used — "
                                  "the menu was stepped back", business_id=bid)


def on_stage(b: dict, stage: str, why: str = "") -> None:
    """orchestrator.set_stage moved the business."""
    try:
        bid = b["id"]
        b = db.business(bid) or b
        cur = current(bid)
        if stage == "assemble":
            if not cur:
                first = not operating(b) and not db.q1("SELECT 1 FROM menus WHERE business_id=? LIMIT 1", (bid,))
                _open(b, "first" if first else "stage", "" if first else why, replace=False)
            elif cur["status"] in ("ready", "fitted", "proposed") or (cur["status"] == "fitting"
                                                                      and not _live_fit(cur)):
                _step_back(b, cur, why or "the business went back to First menu", who="supervisor")
        elif stage in ("define", "discover", "collect"):
            if cur:
                _move(cur["id"], (cur["status"],), "superseded",
                      note=f"the business went back to {prompts.STAGE_TITLES.get(stage, stage)}"
                           + (f" ({why[:200]})" if why else ""))
        elif stage == "fit" and cur and cur["status"] == "assembling":
            mark_ready(b, cur)
    except MenuRefused:
        pass
    except Exception as e:
        events.emit("error", f"menus.on_stage({stage}) failed: {e}", business_id=b.get("id"))


def on_validate(b: dict, ok: bool) -> None:
    from . import codex_runner
    try:
        with db._write_lock:
            m = current(b["id"])
            if not m:
                return
            now = time.time()
            ph = {k: dict(v) for k, v in m["phases"].items() if isinstance(v, dict)}
            phase = m["phase"]
            if m["status"] == "assembling":
                if not (ph.get("validate") or {}).get("started_at"):
                    ph = _close_segments(ph, now)
                    ph["validate"] = {"started_at": now}
                phase = "validate"
            elif not (ph.get("validate") or {}).get("started_at"):
                ph["validate"] = {"started_at": now, "ended_at": now, "by": "supervisor"}
            v = ph.setdefault("validate", {})
            v.update(last_ok=bool(ok), last_at=now, n=int(v.get("n") or 0) + 1)
            won = codex_runner.claim("UPDATE menus SET phases=?, phase=?, updated_at=? WHERE id=? AND status=?",
                                     (db.jdump(ph), phase, now, m["id"], m["status"]))
        if won:
            events.state(b["id"], "menus")
    except Exception as e:
        events.emit("error", f"menus.on_validate failed: {e}", business_id=b.get("id"))


def on_fit_submitted(b: dict, fit_id: str, *, menu_id: str | None = None, recovered: bool = False) -> str | None:
    bid = b["id"]
    if recovered:
        m = get(menu_id) if menu_id else None
        cur = current(bid)
        if not m or m["business_id"] != bid or not cur or cur["id"] != m["id"]:
            db.x("UPDATE fits SET released_at=COALESCE(released_at, ?) WHERE id=? AND business_id=? AND status IN "
                 "('grounding','queued','processing')", (time.time(), fit_id, bid))
            if not m or m["business_id"] != bid:
                return None
            _patch_meta(m["id"], {"fit_sent": {"fit_id": fit_id, "recovered": True}})
            db.x("UPDATE fits SET menu_id=? WHERE id=? AND business_id=?", (m["id"], fit_id, bid))
            return m["id"]
    m = current(bid) or _open(b, "fit", "", replace=False)
    if m["status"] == "assembling":
        mark_ready(b, m)
        m = get(m["id"]) or m
    left = float(m["expires_at"]) - time.time() if m.get("expires_at") else None
    probe = is_probe(m)
    sent = {"fit_sent": {"fit_id": fit_id, "left_s": left, **({"probe": True} if probe else {})}}
    if probe:
        rec = _probe_rec(db.business(bid) or b)
        if rec.get("menu_id") == m["id"]:
            role = fit_role(db.q1("SELECT request FROM fits WHERE id=?", (fit_id,)))
            db.merge_meta(bid, fit_probe={**rec, "fit_id": fit_id, "outcome": "sent", "submitted_at": time.time(),
                                          "role": role})
    if m["status"] in ("assembling", "ready", "fitted", "fitting"):
        _move(m["id"], ("assembling", "ready", "fitted", "fitting"), "fitting", fit_id=fit_id, meta=sent)
    else:
        _patch_meta(m["id"], sent)
    db.x("UPDATE fits SET menu_id=? WHERE id=? AND business_id=?", (m["id"], fit_id, bid))
    _no_fit_reset(bid)
    return m["id"]


def on_fit_terminal(b: dict, f: dict) -> None:
    """A fit finished."""
    from . import attempts
    bid = b["id"]
    if f.get("status") not in ("done", "failed"):
        return
    mid = f.get("menu_id") or (db.q1("SELECT menu_id FROM fits WHERE id=?", (f["id"],)) or {}).get("menu_id")
    cur = current(bid)
    m = get(mid) if mid else (cur if cur and cur.get("fit_id") == f["id"] else None)
    if not m or m["business_id"] != bid:
        return
    now = time.time()
    sel = attempts._selection(f["id"]) if f["status"] == "done" else None
    n = int(sel["n_selected"]) if sel else 0
    other_live = m.get("fit_id") and m["fit_id"] != f["id"] and _live_fit(m)
    if not cur or cur["id"] != m["id"] or other_live:
        late = (m["meta"].get("late_results") or [])[-9:] + [{"fit_id": f["id"], "status": f["status"],
                                                               "n_selected": n if sel else None, "at": now}]
        _patch_meta(m["id"], {"late_results": late})
        events.state(bid, "menus")
        return
    code = f.get("error_code") or ""
    from . import warmup
    if warmup.handles(m, f, now):
        return
    if f["status"] == "done" and n > 0 and _kept_late(db.business(bid) or b, m, f, now):
        exp, by = _expiry(db.business(bid) or b, m, now)
        late = {"fit_id": f["id"], "landed_at": now, "old_expires_at": m["expires_at"], "expires_by": by,
                "old_expires_by": m["meta"].get("expires_by")}
        if _move(m["id"], ("fitting",), "fitted", fit_id=f["id"], expires_at=exp,
                 meta={"expires_by": "late_fit", "late_fit": late}):
            events.emit("supervisor", f"menu #{m['seq']}: P34's result landed after its expiry "
                                      f"({_utc(m['expires_at'])}) — the fit was kept running ({_kept_by(m)}); it "
                                      f"goes on with a fresh validity until {_utc(exp)} ({EXPIRES_BY.get(by, by)}), "
                                      "and the robot re-checks it on the live market before the cart", business_id=bid)
    elif f["status"] == "done" and n > 0:
        _move(m["id"], ("fitting", "ready"), "fitted", fit_id=f["id"])
    elif f["status"] == "done" and p34.ended_by(f) == "unfinished":
        _move(m["id"], ("fitting",), "ready", note=f"P34 could not finish its analysis (fit {f['id']})")
    elif f["status"] == "done" and p34.ended_by(f) == p34.WAITED:
        _move(m["id"], ("fitting",), "ready", note=f"{p34.waited_words(f)} (fit {f['id']}) — no verdict on the menu")
    elif f["status"] == "done":
        nothing = (f"P34 selected nothing on menu #{m['seq']}" if p34.ended_by(f) == "complete" else
                   f"P34 stopped before finishing and selected nothing on menu #{m['seq']}")
        declined = p34.declined(f, n)
        if declined:
            nothing += f" — {p34.declined_words(declined)}"
        elif said := p34.verdict_words(f):
            nothing += f" — {said}"
        if operating(b) and m["expires_at"] and m["expires_at"] < now:
            _move(m["id"], ("fitting", "ready", "fitted"), "expired", fit_id=f["id"],
                  note=f"expired at {_utc(m['expires_at'])}, before P34's result landed (it selected nothing)")
        elif operating(b):
            _move(m["id"], ("fitting", "ready", "fitted"), "no_trade", fit_id=f["id"], note=nothing)
        elif declined:
            _move(m["id"], ("fitting",), "ready",
                  note=f"P34 selected nothing — {p34.declined_words(declined, again=False)} — the menu is re-assembled")
        else:
            _move(m["id"], ("fitting",), "ready", note=nothing.split(" on menu")[0] + " — the menu is re-assembled")
    else:
        _move(m["id"], ("fitting",), "ready",
              note=f"the fit was {attempts.cancel_words(f, robot=True)}" if code == "fit_canceled" else
              f"fit {f['id']} failed" + (f" ({code})" if code else ""))
    m = get(m["id"])
    if m and m["status"] in ("ready", "fitted", "proposed") and m["expires_at"] and m["expires_at"] < now:
        _move(m["id"], (m["status"],), "expired",
              note=f"expired at {_utc(m['expires_at'])}, before the P34 result could be used")


def link_trade(b: dict, tid: int, fit_id: str | None = None) -> dict | None:
    """`hcb trade propose`: the portfolio comes from the menu of its fit (else the open menu) and from that fit's attempt; the menu shows it as proposed."""
    from . import attempts
    bid = b["id"]
    _no_fit_reset(bid)
    m, aid = None, None
    if fit_id:
        f = db.q1("SELECT menu_id, attempt_id FROM fits WHERE id=? AND business_id=?", (fit_id, bid))
        if f:
            m, aid = (get(f["menu_id"]) if f["menu_id"] else None), f["attempt_id"]
    m = m if m and m["business_id"] == bid else current(bid)
    if not m:
        return None
    if not aid:
        a = db.q1("SELECT a.id FROM fit_attempts a JOIN fits f ON f.id=a.fit_id WHERE a.menu_id=? AND f.status='done' "
                  "ORDER BY a.seq DESC LIMIT 1", (m["id"],)) or attempts.latest(bid, m["id"])
        aid = (a or {}).get("id")
    db.x("UPDATE trades SET menu_id=?, attempt_id=?, updated_at=? WHERE id=? AND business_id=?",
         (m["id"], aid, time.time(), tid, bid))
    _move(m["id"], ("fitted", "ready", "fitting", "proposed"), "proposed", trade_id=tid)
    return {"menu_id": m["id"], "attempt_id": aid}


def on_portfolio(b: dict, tid: int, status: str) -> None:
    """portfolio.apply_op moved a portfolio."""
    t = db.q1("SELECT id, menu_id, committed_at FROM trades WHERE id=? AND business_id=?", (tid, b["id"]))
    if not t or not t["menu_id"]:
        return
    m = get(t["menu_id"])
    if not m:
        return
    if status in PLACED:
        _move(m["id"], ("ready", "fitting", "fitted", "proposed", "no_trade", "superseded", "expired"), "executed",
              trade_id=tid, note=f"portfolio #{tid} was placed")
        return
    marks = ",".join("?" for _ in PLACED)
    if db.q1(f"SELECT id FROM trades WHERE menu_id=? AND id!=? AND status IN ({marks}) LIMIT 1",
             (m["id"], tid, *PLACED)):
        return
    if status == "reverted":
        _move(m["id"], ("executed",), "no_trade", note=f"portfolio #{tid} was not placed after all")
    elif status == "cancelled" and not t["committed_at"] and m["status"] == "proposed":
        if not db.q1("SELECT id FROM trades WHERE menu_id=? AND id!=? AND status IN ('proposed','cart_ready') LIMIT 1",
                     (m["id"], tid)):
            _move(m["id"], ("proposed",), "no_trade", note=f"portfolio #{tid} was discarded")


def reassemble(b: dict, reason: str, *, who: str, run: dict | None = None) -> dict:
    from . import attempts, cleanup, orchestrator
    bid = b["id"]
    reason = (reason or "").strip() or "re-assemble the menu"
    m = current(bid)
    if not m:
        raise MenuRefused("there is no open menu to step back — assemble a new menu instead")
    live = _live_fit(m)
    if live:
        raise MenuRefused(f"fit {live['id']} is still running — wait for it or cancel it")
    if m["status"] == "assembling":
        if who != "member" and m["meta"].get("reassembled_at") and m["note"] == reason[:500]:
            return {"ok": True, "stored": "unchanged", "menu": view(m),
                    "note": "Already stepped back for this reason: rebuild data/current_menu.*, `hcb p34 validate`, "
                            "`hcb menu ready`, then `hcb done`."}
        raise MenuRefused(f"menu #{m['seq']} is already being assembled" + (
            "" if who == "member" else " — rebuild data/current_menu.* from fresh data, `hcb p34 validate`, then "
                                       "`hcb menu ready`"))
    if who == "member" and orchestrator.main_active(bid):
        raise MenuRefused("a robot run is active — wait for it to end (or stop it), then step back")
    cap = int(cleanup.setting("menu_steps_back_max"))
    if int(m["steps_back"] or 0) >= cap:
        text = f"menu #{m['seq']} was already stepped back {m['steps_back']} times (the limit is {cap}, in Settings)"
        if who == "robot":
            fail(b, f"{text}: {reason}", who="supervisor", run_id=(run or {}).get("id"))
            raise MenuRefused(text + " — the menu failed instead; end your run with `hcb done --summary …` ("
                              + ("the next scheduled menu tries again)" if operating(b) else
                                 "the member decides how to go on)"))
        raise MenuRefused(text + " — assemble a new menu instead")
    if not _step_back(b, m, reason, who=who, reassembled=True):
        raise MenuRefused(f"menu #{m['seq']} changed meanwhile — look again")
    a = attempts.latest(bid, m["id"])
    if a:
        attempts.mark_outcome(a["id"], "menu_rejected")
    if who == "member":
        orchestrator.set_stage(bid, "assemble", f"the member stepped back menu #{m['seq']}")
        orchestrator.queue_main(db.business(bid) or b, _reassemble_prompt(m, reason), member=True,
                                title=f"Re-assemble menu #{m['seq']}")
        note = f"Menu #{m['seq']} is re-assembled: a robot run starts."
    elif (run or {}).get("kind") == "main":
        orchestrator.set_stage(bid, "assemble", f"the robot stepped back menu #{m['seq']}: {reason[:120]}")
        note = ("The stage is back at First menu: rebuild data/current_menu.* from fresh data, `hcb p34 validate`, "
                "`hcb menu ready`, then `hcb done`.")
    elif (run or {}).get("kind") == "subtask":
        with db._write_lock:
            row = db.q1("SELECT meta FROM runs WHERE id=?", (run["id"],))
            rmeta = db.jload((row or {}).get("meta"), {}) or {}
            db.update("runs", "id", run["id"], {"meta": db.jdump({**rmeta, "menu_reassembled": m["id"]})})
        _patch_meta(m["id"], {"reassembled_run": run["id"]})
        note = ("Recorded: when this run ends the supervisor restarts the menu's assembly. End your run now with "
                "`hcb done --summary …`.")
    else:
        orchestrator.set_stage(bid, "assemble", f"menu #{m['seq']} was stepped back: {reason[:120]}")
        orchestrator.start_stage(db.business(bid) or b)
        note = "The stage is back at First menu: a robot run re-assembles the menu."
    events.state(bid, "attempts")
    return {"ok": True, "stored": "applied", "menu": view(get(m["id"])), "note": note}


def _reassemble_prompt(m: dict, reason: str) -> str:
    return (f"{prompts.read_first('memory/MEMORY.md')}\n\nThe member stepped back menu #{m['seq']}: “{reason}”.\n"
            f"Re-assemble it: read {m['folder']}/MENU.md, {RUNS_DIR}/RUNBOOK.md and {RUNS_DIR}/INSTRUCTIONS.md (the "
            "member's — they win), and FIT_ATTEMPTS.md (what the fits so far showed). Rebuild data/current_menu.* "
            "from fresh data, `hcb p34 validate` until ok, `hcb menu ready [--model M --why W]`, "
            "keep RUNBOOK.md current, then `hcb done --summary …`. If it cannot be assembled this time: "
            "`hcb menu fail --reason …`.")


NO_FIT_WORDS = {
    "member": ("the member chose selectivity {cc} for the coming fits and none has gone at it yet: `hcb menu ready` "
               "(the supervisor's fit uses it), then `hcb done` — never `hcb menu no-trade` before that fit"),
    "risk": ("the risk strategy sets model confidence {cc} for the coming fits (the Risk tab) and none has gone at it "
             "yet: `hcb menu ready` (the supervisor's fit uses it), then `hcb done` — never `hcb menu no-trade` "
             "before that fit"),
}


def no_fit_refusal(b: dict) -> str | None:
    """Why a robot may not close the open menu before a fit now (NO_FIT_WORDS) — None when it may."""
    try:
        from . import fit_evidence, orchestrator
        low = fit_evidence.standing_lower(b)
        if low:
            from . import risk
            from . import risk_ladder
            if risk.enabled() and risk_ladder.sweep_step_open(b):
                return risk.WORDS["sweep_ladder"].format(words=fit_evidence.standing_words(low))
        d = orchestrator.fit_selectivity_of(b)
        if d:
            cc, at = d["cc"], d["at"]
            if d["source"] == "risk":
                from . import risk
                at = float(((risk.levers(b).get("set") or {}).get("confidence") or {}).get("at") or at)
            went = db.q1("SELECT 1 FROM fits WHERE business_id=? AND engine='p34' AND submitted_at>? AND "
                         "json_valid(request) AND json_extract(request, '$.confidence_correction') IS NOT NULL AND "
                         "ABS(CAST(json_extract(request, '$.confidence_correction') AS REAL) - ?) < 1e-9 LIMIT 1",
                         (b["id"], at, cc))
            if not went:
                return NO_FIT_WORDS["risk" if d["source"] == "risk" else "member"].format(cc=f"{cc:g}")
    except Exception:
        return None
    return None


def no_trade(b: dict, reason: str, *, who: str) -> dict:
    """Nothing on this menu is worth proposing (or everything selected is already held): the menu closes as no_trade, a clean outcome — the business waits for the next menu."""
    bid = b["id"]
    reason = (reason or "").strip()
    m = current(bid)
    if not m:
        raise MenuRefused("there is no open menu")
    now_b = db.business(bid) or b
    stage = now_b.get("stage")
    at_assembly = who == "robot" and stage == "assemble" and m["status"] in ("assembling", "ready") \
        and operating(now_b)
    if m["status"] == "assembling" and not at_assembly:
        raise MenuRefused(f"menu #{m['seq']} is still being assembled — when it cannot be assembled this time, use "
                          "`hcb menu fail --reason …`")
    if who == "robot" and stage not in ("fit", "execute") and not at_assembly:
        raise MenuRefused(f"`hcb menu no-trade` is for “P34 fit” and “Execute” — the business is at "
                          f"“{prompts.STAGE_TITLES.get(stage, stage)}”"
                          + (" (use `hcb menu fail --reason …` when this menu cannot be used)" if stage == "assemble"
                             else ""))
    live = _live_fit(m)
    if live:
        raise MenuRefused(f"fit {live['id']} is still running — wait for its result")
    no_fit = not m.get("fit_id") and operating(now_b)
    if no_fit and who == "robot" and (owed := no_fit_refusal(now_b)):
        raise MenuRefused(owed)
    from . import business_repair
    proof = business_repair.proof(now_b, m) if no_fit and who == "robot" and business_repair.enabled() else None
    frm, ph = ("fitted", "proposed", "ready", "fitting"), {}
    if at_assembly:
        frm = (m["status"],)
        ph = {"phases": _ready_phases(m["phases"], time.time())} if m["status"] == "assembling" else {}
    if not _move(m["id"], frm, "no_trade", note=reason[:1000],
                 meta={"no_trade_by": who, **({"no_fit": stage} if no_fit else {}),
                       **({"skip_proof": proof} if proof else {})}, **ph):
        raise MenuRefused(f"menu #{m['seq']} changed meanwhile — look again")
    with db._write_lock:
        cur = db.business(bid) or b
        funnel = cur["meta"].get("funnel")
        funnel = dict(funnel) if isinstance(funnel, dict) else {}
        reasons = dict(funnel["reasons"]) if isinstance(funnel.get("reasons"), dict) else {}
        key = f"no trade: {reason[:80]}" if reason else "no trade"
        try:
            n = int(reasons.get(key) or 0)
        except (TypeError, ValueError):
            n = 0
        reasons[key] = n + 1
        db.merge_meta(bid, funnel={**funnel, "reasons": reasons})
    events.emit("supervisor", f"menu #{m['seq']}: no trade{', no P34 fit' if no_fit else ''} — {reason[:300]}",
                business_id=bid)
    events.state(bid, "trades")
    if no_fit:
        _no_fit_streak(db.business(bid) or b, m, reason)
    return {"ok": True, "stored": "applied", "menu": view(get(m["id"]))}


def refused_by_data(b: dict, m: dict, why: str, context_id: str | None) -> bool:
    ok = _move(m["id"], ("ready", "fitting", "fitted"), "no_trade", note=why[:1000],
               meta={"no_trade_by": "supervisor", "data_refused": context_id})
    if ok:
        events.emit("supervisor", f"menu #{m['seq']}: no trade, no P34 fit — {why[:300]}", business_id=b["id"])
        events.state(b["id"], "trades")
    return ok


def fail(b: dict, reason: str, *, who: str, run_id: str | None = None, retry_at: float | None = None) -> dict:
    """The menu cannot be assembled (or used) this time."""
    bid = b["id"]
    reason = (reason or "").strip() or "no reason given"
    m = current(bid)
    if not m:
        raise MenuRefused("there is no open menu")
    live = _live_fit(m)
    if live:
        raise MenuRefused(f"fit {live['id']} is still running — wait for it or cancel it")
    meta = {"failed_by": who, "failed_run": run_id, **({"retry_at": float(retry_at)} if retry_at else {})}
    if not _move(m["id"], OPEN, "failed", error=reason[:2000], meta=meta):
        raise MenuRefused(f"menu #{m['seq']} changed meanwhile — look again")
    events.emit("supervisor", f"menu #{m['seq']} failed: {reason[:300]}"
                + (f" — the robot says it can work again at {_utc(retry_at)}" if retry_at else ""),
                business_id=bid, run_id=run_id)
    return {"ok": True, "stored": "applied", "menu": view(get(m["id"]))}


MENU_RETRY_MAX_S = 24 * 3600
MENU_RETRY_MIN_S = 60
MENU_RETRY_AUTO = 10
MENU_RETRY_REASON = "menu_failed"
MENU_RETRY_NOTICE = ("“{name}”: menu #{seq} could not be assembled — {why} It was temporary, by the robot's account: "
                     "a new menu is assembled by itself at {when}. After {n} such retries in a row you are asked.")


def _utc(ts: float | None) -> str:
    return time.strftime("%a %H:%M UTC", time.gmtime(float(ts or 0)))


def auto_retries(bid: str, before_seq: int) -> int:
    n = 0
    for r in db.q("SELECT status, meta FROM menus WHERE business_id=? AND seq<? ORDER BY seq DESC LIMIT 50",
                  (bid, int(before_seq))):
        if r["status"] == "superseded":
            continue
        if r["status"] == "failed" and (db.jload(r["meta"], {}) or {}).get("auto_retry"):
            n += 1
            continue
        break
    return n


def retry_plan(b: dict, m: dict) -> tuple[float, str] | None:
    try:
        at = float((m.get("meta") or {}).get("retry_at") or 0)
    except (TypeError, ValueError):
        return None
    if not at:
        return None
    at = max(at, time.time() + MENU_RETRY_MIN_S)
    if not operating(b):
        cap = int(db.get_setting("menu_fail_auto_retries", MENU_RETRY_AUTO) or 0)
        if auto_retries(b["id"], int(m["seq"])) >= cap:
            return None
    return at, "the robot's estimate of when the menu can be assembled again"


NO_DATA = "no usable data for this menu: "


def after_main(b: dict, run: dict) -> bool:
    try:
        bid = b["id"]
        b = db.business(bid) or b
        since = float(run.get("started_at") or run.get("created_at") or 0)
        m = _dec(db.q1("SELECT * FROM menus WHERE business_id=? AND status='failed' AND closed_at>=? "
                       "ORDER BY seq DESC LIMIT 1", (bid, since)))
        if m and _claim_failure(m, run):
            _local_failure(b, m, run)
            return True
        if _after_no_fit(b, run, since):
            return True
        if b["stage"] != "assemble" or run.get("signal") != "blocked" or not operating(b):
            return False
        cur = current(bid)
        if not cur:
            return False
        kind = (run.get("signal_reason") or "").split(":", 1)[0].strip()
        explain = (run.get("summary") or run.get("signal_reason") or "").strip() or "no explanation given"
        if kind in ("waiting_data", "no_usable_data"):
            why = f"{NO_DATA}{explain}"
        elif kind == "cant":
            n = int(cur["meta"].get("cant") or 0) + 1
            _patch_meta(cur["id"], {"cant": n})
            db.merge_meta(bid, cant_count=0)
            if n < 2:
                return False
            why = f"the robot could not assemble it twice: {explain}"
        else:
            return False
        fail(b, why, who="supervisor", run_id=run.get("id"))
        m = get(cur["id"])
        if m and _claim_failure(m, run):
            _local_failure(b, m, run)
        return True
    except Exception as e:
        events.emit("error", f"menus.after_main failed: {e}", business_id=b.get("id"), run_id=run.get("id"))
        return False


def _claim_failure(m: dict, run: dict, key: str = "failure_handled") -> bool:
    from . import codex_runner
    return codex_runner.claim(f"UPDATE menus SET meta=json_set(COALESCE(meta,'{{}}'), '$.{key}', ?) "
                              f"WHERE id=? AND json_extract(meta, '$.{key}') IS NULL",
                              (run.get("id") or "-", m["id"]))


def _local_failure(b: dict, m: dict, run: dict) -> None:
    from . import orchestrator
    bid = b["id"]
    err = (m.get("error") or "no reason given").strip()
    why = f"menu #{m['seq']} failed: {err[:200]}"
    plan = retry_plan(b, m)
    if operating(b):
        orchestrator.set_stage(bid, "monitor", why)
        orchestrator.idle(db.business(bid) or b, why)
        if plan:
            db.merge_meta(bid, menu_retry_at=plan[0], menu_retry_seq=m["seq"])
            events.emit("supervisor", f"menu #{m['seq']} failed for a temporary reason — the next menus wait until "
                                      f"{_utc(plan[0])} ({plan[1]})", business_id=bid, run_id=run.get("id"))
        db.notify(bid, "warn", f"“{b['name']}”: menu #{m['seq']} failed: {err[:300]} — " + (
            f"menus wait until {_utc(plan[0])} (the robot's estimate of when it can work again), then the schedule "
            "goes on." if plan else "the next scheduled menu tries again."))
    else:
        if (db.business(bid) or b)["stage"] != "assemble":
            orchestrator.set_stage(bid, "assemble", why)
        if plan:
            _patch_meta(m["id"], {"auto_retry": plan[0]})
            cap = int(db.get_setting("menu_fail_auto_retries", MENU_RETRY_AUTO) or 0)
            first = err if err[-1:] in ".!?…" else err + "."
            orchestrator.enter_waiting_data(
                db.business(bid) or b, why, reason=MENU_RETRY_REASON, retry=plan,
                notice=MENU_RETRY_NOTICE.format(name=b["name"], seq=m["seq"], why=first[:300], when=_utc(plan[0]),
                                                n=cap))
            return
        n = auto_retries(bid, int(m["seq"]))
        body = err[:3000] + (f"\n\n(The robot said it was temporary; it was retried by itself {n} time"
                             f"{'s' if n != 1 else ''} in a row and failed each time — you decide now.)"
                             if (m.get("meta") or {}).get("retry_at") and n else "")
        orchestrator.stuck(db.business(bid) or b, run, why,
                           "The first menu could not be assembled. Retry, or change something?",
                           body, ["Retry", "Simplify the approach", "Pause"])


NO_FIT_SETTING = "menu_no_fit_streak"
NO_FIT_NOTICE = ("“{name}”: the robot found nothing worth fitting on the last {n} menus in a row (no P34 fit was "
                 "sent, nothing was traded; latest, menu #{seq}: {why}). Each of those menus still costs a robot run — "
                 "you may want to pause the business (switch RUN off; its data collection goes on) or run its menus "
                 "less often (the Schedule tab). You are told this once: the count starts again when a fit is sent "
                 "or a portfolio proposed.")


def _after_no_fit(b: dict, run: dict, since: float) -> bool:
    from . import orchestrator
    bid = b["id"]
    if b["stage"] != "assemble" or not operating(b) or current(bid):
        return False
    m = _dec(db.q1("SELECT * FROM menus WHERE business_id=? AND status='no_trade' AND closed_at>=? AND "
                   "json_extract(meta, '$.no_fit') IS NOT NULL ORDER BY seq DESC LIMIT 1", (bid, since)))
    if not m or not _claim_failure(m, run, "no_fit_handled"):
        return False
    why = f"menu #{m['seq']} ended without a P34 fit: {(m.get('note') or 'no fit was worth sending')[:200]}"
    orchestrator.set_stage(bid, "monitor", why)
    orchestrator.idle(db.business(bid) or b, why)
    return True


def _no_fit_streak(b: dict, m: dict, reason: str) -> None:
    from . import cleanup, investigation
    bid = b["id"]
    try:
        with db._write_lock:
            meta = (db.business(bid) or b)["meta"]
            try:
                n = int(meta.get("no_fit_streak") or 0) + 1
            except (TypeError, ValueError):
                n = 1
            at = n >= int(cleanup.setting(NO_FIT_SETTING))
            due = at and not meta.get("no_fit_said")
            db.merge_meta(bid, no_fit_streak=n, **({"no_fit_said": time.time()} if due else {}))
        from . import business_repair
        if at and business_repair.enabled():
            business_repair.request(bid, business_repair.REPAIR, "repeated_skip")
            return
        if at and investigation.start(db.business(bid) or b, f"the robot found nothing worth fitting on {n} menus in "
                                                             "a row (no P34 fit was sent)"):
            due = False
        if due:
            why = " ".join(reason.split())
            why = why[:240].rstrip() + "…" if len(why) > 240 else why
            events.emit("supervisor", f"menu #{m['seq']}: {n} menus in a row without a P34 fit — the member is told "
                                      "once", business_id=bid)
            db.notify(bid, "warn", NO_FIT_NOTICE.format(name=b["name"], n=n, seq=m["seq"],
                                                        why=why or "no reason given"))
    except Exception as e:
        events.emit("error", f"counting menus without a P34 fit failed: {e}", business_id=bid)


def _no_fit_reset(bid: str) -> None:
    """A fit was sent or a portfolio proposed: the streak of menus without a fit ends (and its notice is armed again)."""
    meta = (db.business(bid) or {}).get("meta") or {}
    if meta.get("no_fit_streak") or meta.get("no_fit_said"):
        db.merge_meta(bid, no_fit_streak=0, no_fit_said=None)



def attach(run: dict, b: dict | None) -> dict:
    try:
        if not b or run.get("kind") != "main":
            return run
        meta = db.jload(run.get("meta"), {}) or {}
        if "menu" in meta:
            return run
        stage = b.get("stage")
        if stage not in ("assemble", "fit", "execute"):
            return run
        if stage == "assemble" and (meta.get("risk_step") or (b.get("meta") or {}).get("risk_assess")):
            from . import risk_step
            if meta.get("risk_step") or risk_step.in_assess(run, b):
                return run
        m = current(b["id"])
        if not m and stage == "assemble":
            m = _open(b, "stage", "Assembling (no menu was open)", replace=False)
        if not m:
            return run
        meta["menu"] = {"id": m["id"], "seq": m["seq"]}
        fields = {"meta": db.jdump(meta), "prompt": (run.get("prompt") or "") + _attach_block(b, m)}
        db.update("runs", "id", run["id"], fields)
        if stage == "assemble" and m.get("run_id") != run["id"]:
            db.x("UPDATE menus SET run_id=? WHERE id=?", (run["id"], m["id"]))
        return {**run, **fields}
    except Exception as e:
        events.emit("error", f"adding the current menu to the run failed: {e}", run_id=run.get("id"),
                    business_id=run.get("business_id"))
        return run


def _attach_block(b: dict, m: dict) -> str:
    v = view(m, tz=_tz(b))
    n_ex = _held_count(b, m)
    lines = [f"\n\n## Your current menu: {v['label']}",
             f"Folder `{m['folder']}/` (MENU.md; keep your notes in NOTES.md there). Repeat `{RUNS_DIR}/RUNBOOK.md` "
             f"(yours to keep current); the member's `{RUNS_DIR}/INSTRUCTIONS.md` win where they disagree; earlier "
             f"menus: `{RUNS_DIR}/HISTORY.md`.",
             f"Opened {_utc(m['created_at'])} ({m['trigger_label']})"
             + (f"; {v['expires_label']}" if v["expires_label"] else "") + "."]
    if n_ex:
        lines.append(f"{n_ex} item{'s' if n_ex != 1 else ''} of this menu {'are' if n_ex != 1 else 'is'} already held: "
                     "keep them in the menu; the propose orders only the units we do not hold (POSITIONS.md).")
    lines.append("`hcb menu show` for the details.")
    return "\n".join(lines)


def _held_count(b: dict, m: dict) -> int:
    keys = {str(e.get("key")) for e in m.get("excluded") or [] if isinstance(e, dict)}
    if not keys:
        return 0
    return len(keys & set(_held(b, m)))


def stage_context(b: dict) -> dict:
    bid = b["id"]
    m = current(bid)
    if not m and b.get("stage") in ("fit", "execute"):
        m = latest(bid)
    if not m:
        return {}
    now = time.time()
    expired = m["status"] == "expired" or (m["status"] in OPEN and m["expires_at"] and m["expires_at"] < now)
    note = None
    if expired and keep_mode(b, m) == "warmup" and m["status"] == "fitting":
        note = robot_expiry_note(b, m)
    elif expired:
        note = (_kept_note(m) if kept_live(b, m) else
                f"Menu #{m['seq']} expired at {_utc(m['expires_at'] or m['closed_at'] or now)} — its prices may be "
                "gone: do not build a cart from it.")
    prev = db.q("SELECT seq, status, phase FROM menus WHERE business_id=? AND seq<? ORDER BY seq DESC LIMIT 3",
                (bid, m["seq"]))
    out = {"id": m["id"], "seq": m["seq"], "label": _label(m), "folder": m["folder"], "phase": m["phase"],
           "instructions_excerpt": (b.get("menu_instructions") or m.get("instructions") or "").strip()
           [:INSTRUCTIONS_EXCERPT],
           "runbook_path": f"{RUNS_DIR}/RUNBOOK.md", "history_path": f"{RUNS_DIR}/HISTORY.md",
           "excluded_count": _held_count(b, m), "expires_at": m["expires_at"], "expired_note": note,
           "late_note": _late_note(m) if not expired and m["status"] in ("fitted", "proposed") else None,
           "previous_label": _label(prev[0]) if prev else None,
           "recent": [{"seq": p["seq"], "status": p["status"], "label": _label(p)} for p in prev]}
    from . import timeline
    if m["status"] in OPEN:
        line = timeline.prompt_line(b)
        if line:
            out["timeline"] = line
    if m["status"] in OPEN:
        from . import cost_structure
        line = cost_structure.prompt_block(b, why=(
            "every menu's assembly: each offer's unit_cost and fees, and the history's labels, by exactly these costs; "
            "a cost the market shows otherwise (a fee, a rate) → `hcb costs discrepancy --what \"…\"` — never change "
            "the table here."))
        if line:
            out["costs"] = line
    if m["status"] in OPEN:
        from . import outcome_bounds
        line = outcome_bounds.prompt_line(b)
        if line:
            out["bounds"] = line
        from . import goods_check
        line = goods_check.prompt_line(b)
        if line:
            out["goods"] = line
    from . import p34_context
    line = p34_context.prompt_line(b, m) if m["status"] in OPEN else None
    if line:
        out["p34_context"] = line
    return out



_excl_lock = threading.Lock()
_excl_threads: dict[str, threading.Thread] = {}
_excl_again: set[str] = set()


def refresh_exclusions(b: dict, *, force: bool = False) -> None:
    """Compute which keys of the current menu are already held (in a thread, one per business)."""
    try:
        from . import ledger
        bid = b["id"]
        m = current(bid)
        if not m or m["ready_at"] is None:
            return
        if not force and m["counts"].get("at") and m["meta"].get("held_sig") == _sig(ledger.held_signature(b)):
            from . import menu_items
            if not menu_items.offers_due(b, m):
                return
        with _excl_lock:
            t = _excl_threads.get(bid)
            if t and t.is_alive():
                _excl_again.add(bid)
                return
            t = threading.Thread(target=_exclusions_job, args=(bid,), daemon=True, name=f"exclusions-{bid}")
            _excl_threads[bid] = t
            t.start()
    except Exception as e:
        events.emit("error", f"held items of the menu: {e}", business_id=b.get("id"))


def _sig(sig: Any) -> Any:
    """The holds signature as it reads back from the menu's meta (JSON: tuples become lists), so an unchanged signature compares equal and nothing is recomputed."""
    return db.jload(db.jdump(list(sig or ())), [])


def _exclusions_job(bid: str) -> None:
    try:
        while True:
            _exclusions_now(bid)
            with _excl_lock:
                if bid not in _excl_again:
                    return
                _excl_again.discard(bid)
    except Exception as e:
        events.emit("error", f"held items of the menu could not be computed: {e}", business_id=bid)
    finally:
        with _excl_lock:
            if _excl_threads.get(bid) is threading.current_thread():
                _excl_threads.pop(bid, None)


VALUE_FIELDS = ("value", "value_price", "units")


def _exclusions_now(bid: str) -> None:
    """One pass: the holds, then the `key` column of data/current_menu.* in batches (ledger.exclusions — never the whole table), stored on the menu; meta.held_count is the number of keys held in scope."""
    from . import ledger, menu_items
    b, m = db.business(bid), current(bid)
    if not b or not m or m["ready_at"] is None:
        return
    sig = _sig(ledger.held_signature(b))
    held = {str(k): h for k, h in (ledger.held(b) or {}).items()}
    keeper = menu_items.keeper_for(b, m)
    res = ledger.exclusions(pathlib.Path(b["folder"]), set(held), **({"keep": keeper} if keeper else {})) or {}
    if keeper is not None:
        menu_items.keep(b, m, keeper, res)
    keys = [str(k) for k in res.get("excluded_keys") or []]
    excluded = [_hold_row(k, held.get(k)) for k in keys[:EXCLUDED_MAX]]
    counts = {"rows": res.get("rows"), "keys": res.get("keys"), "excluded_keys": len(keys),
              "excluded_rows": int(res.get("excluded_rows") or 0), "at": res.get("at") or time.time()}
    prev = m.get("counts") or {}
    if res.get("error"):
        counts.update({k: prev[k] for k in ("rows", "keys") if prev.get(k) is not None and counts.get(k) is None})
        counts.update({k: prev[k] for k in VALUE_FIELDS if k in prev})
    elif any(k in res for k in VALUE_FIELDS):
        counts.update({k: res[k] for k in VALUE_FIELDS if k in res})
    else:
        counts.update({k: prev[k] for k in VALUE_FIELDS if k in prev})
    db.x("UPDATE menus SET counts=?, excluded=?, meta=json_set(COALESCE(meta,'{}'), '$.held_sig', json(?)), "
         "updated_at=? WHERE id=? AND business_id=?",
         (db.jdump(counts), db.jdump(excluded), db.jdump(sig), time.time(), m["id"], bid))
    if b["meta"].get("held_count") != len(held):
        db.merge_meta(bid, held_count=len(held))
    events.state(bid, "menus")


HOLD_KEYS = ("key", "why", "position_id", "trade_id", "business_id", "business_name", "since", "qty", "source",
             "unconfirmed", "label")


def _hold_row(key: str, h: dict | None) -> dict:
    h = h if isinstance(h, dict) else {}
    out = {k: h.get(k) for k in HOLD_KEYS}
    out["key"] = key
    out["unconfirmed"] = bool(out["unconfirmed"])
    out["label"] = out["label"] or "Held"
    return out



KEEP_FIT_LABEL = "Keep P34 fits running past the menu's expiry"
KEEP_FIT_TIP = ("Off (the default): when a menu expires while P34 is still fitting it, the app cancels the fit — its "
                "result could no longer be used — and the next menu starts on time. Should P34 refuse the cancel, "
                "the app tries again every 10 minutes, and a scheduled menu that comes due meanwhile waits for the "
                "fit to end and starts then. On: the fit keeps running past "
                "the expiry, whatever set it (the robot's valid-until — a market session's close —, the schedule, "
                "the cadence). No new menu starts while it runs (one fit at a time): a scheduled menu that comes due "
                "meanwhile waits for it and starts once it ends — skipped instead when the next one is due, or "
                "nearer than a menu takes to assemble, by then, or when the fit's result goes on with its own "
                "menu; the cadence waits. When its result lands with a selection, the robot "
                "re-checks every selected item and price on the live market before it builds a cart — on a market "
                "whose offers last one session (t5market's ticks), a result that lands after its session closed "
                "cannot be traded and ends without a trade. Switching it off cancels a fit already kept past its "
                "expiry at the next clean-up (within 10 minutes) — not one you chose to keep for its menu (that "
                "menu's own choice wins over this switch), nor one the HyperC team is looking at. Your Cancel in the "
                "P34 fit panel always works. A kept fit holds the next menus only while its result could still be "
                "traded: when its menu's market session closes (a menu valid for one session or tick), or one menu "
                "interval after the expiry elsewhere, it stops holding them — cancelled if P34 has not started it, "
                "else it finishes and its result is recorded, never traded — and a fit sent with less time left than "
                "this business's fits take is never kept.")
SESSION_LATE = ("on a market whose offers last one session (t5market's ticks), a result that lands after the "
                "session closed cannot be traded — its offers are gone")
TEAM_LOOKS = "the HyperC team is looking at this fit"
CANCEL_RETRY = "the app tries again at every clean-up (every 10 minutes)"
TEAM_HOLD = f"{TEAM_LOOKS}, so the app leaves it running at the expiry — cancel it in the P34 fit panel to stop it"


KEEP_MODES = ("off", "first", "full")
KEEP_FIRST_CAP_S = 600
KEPT_RUN_CAP_FACTOR = 2.0
KEPT_RUN_CAP_MIN_S = 2 * 3600
KEEP_FIRST_LABEL = "Keep running until its first portfolio"
KEEP_FULL_LABEL = "Keep calculating until P34 has nothing more to add"
KEEP_FIRST_TIP = ("On: a P34 fit still without a portfolio at its menu's expiry keeps running until P34 serves its "
                  "first portfolio — 10 minutes past the expiry at most: no trade selected by then, it is cancelled "
                  "anyway. The first portfolio is then taken (the calculation stops) and goes to Execute, where the "
                  "robot re-checks every selected item and price on the live market. No new menu starts meanwhile. "
                  "On a market whose offers last one session (t5market's ticks) a portfolio after the session closed "
                  "cannot be traded.")
KEEP_FULL_TIP = ("On (expensive): a P34 fit still running at its menu's expiry keeps calculating until P34 has nothing "
                 "more to add — every further update is charged for its compute. Its result goes to Execute, where "
                 "the robot re-checks it on the live market. It holds the next menus only while its result could "
                 "still be traded (its market session's close, or one menu interval past the expiry); then it runs "
                 "on at P34 and its result is only recorded.")


def business_keep_mode(b: dict | None) -> str:
    """The business's switches (businesses.keep_fits_mode): off | first | full — from before the switches, keep_expired_fits 1 reads as full (the fit ran to its end), 0 as off."""
    mode = str((b or {}).get("keep_fits_mode") or "")
    if mode in KEEP_MODES:
        return mode
    return "full" if (b or {}).get("keep_expired_fits") else "off"


def keep_mode(b: dict | None, m: dict | None) -> str:
    from . import warmup
    if warmup.is_warmup(m):
        return "warmup"
    meta = (m or {}).get("meta") or {}
    if isinstance(meta, str):
        meta = db.jload(meta, {}) or {}
    v = meta.get("keep_fit") if isinstance(meta, dict) else None
    if v is False:
        return "off"
    if v is True:
        return "full"
    if v in KEEP_MODES:
        return v
    return business_keep_mode(b)


def keeps_fit(b: dict | None, m: dict | None) -> bool:
    """Whether a fit still running at menu `m`'s expiry keeps running (keep_mode: first or full)."""
    return keep_mode(b, m) != "off"


def _kept_by(m: dict) -> str:
    from . import warmup
    if warmup.is_warmup(m):
        return warmup.WORDS["kept_by"]
    v = (m.get("meta") or {}).get("keep_fit")
    return "your choice for this menu" if isinstance(v, bool) or v in KEEP_MODES else "your setting"


def _keep_label(mode: str) -> str:
    return KEEP_FIRST_LABEL if mode == "first" else KEEP_FULL_LABEL if mode == "full" else KEEP_FIT_LABEL


def _setting_label(b: dict | None) -> str:
    mode = str((b or {}).get("keep_fits_mode") or "")
    return _keep_label(mode) if mode in ("first", "full") else KEEP_FIT_LABEL


def keep_fit_view(b: dict) -> dict:
    mode = business_keep_mode(b)
    on = mode != "off"
    refused = cancel_refused_view(b)
    text = ("On, until its first portfolio — the fit keeps running for 10 minutes past the expiry at most, and no "
            "new menu starts meanwhile; its first portfolio is taken at once (the calculation stops) and used only "
            "after the robot re-checks it on the live market; none by then: it is cancelled anyway. "
            + SESSION_LATE[0].upper() + SESSION_LATE[1:] + "." if mode == "first" else
            "On — the fit keeps running and no new menu starts meanwhile (a scheduled menu that comes due waits for "
            "it and starts once it ends) — for one menu interval at most; P34 calculates until it has nothing more to "
            "add (each further update is charged); a late result is used only after the robot "
            "re-checks it on the live market. At its market session's close a kept fit stops holding the next menus "
            "(not started at P34: cancelled; running: it finishes, recorded only). "
            + SESSION_LATE[0].upper() + SESSION_LATE[1:] + "." if on else
            "Off — the app cancels the fit at the expiry." if refused else
            "Off — the app cancels the fit, and the next menu starts on time.")
    if refused:
        text += f" Now: {refused['text']}."
    return {"on": on, "mode": mode, "title": "When a menu expires while P34 is still fitting it",
            "label": KEEP_FIT_LABEL, "tip": KEEP_FIT_TIP, "text": text, "cancel_refused": refused,
            "switches": [{"id": "first", "label": KEEP_FIRST_LABEL, "tip": KEEP_FIRST_TIP, "on": mode == "first"},
                         {"id": "full", "label": KEEP_FULL_LABEL, "tip": KEEP_FULL_TIP, "on": mode == "full"}]}


def _team_holds(b: dict | None, f: dict) -> bool:
    """The HyperC team is looking at fit `f` — the business is escalated, or its open escalation is about this fit: expire_due never cancels it, whatever the member keeps."""
    from . import orchestrator
    if not b or not isinstance(b.get("meta"), dict):
        return False
    return b.get("status") == "escalated" or orchestrator.escalation_open_for(b, f["id"])


def cancels_at_expiry(b: dict | None, m: dict, f: dict) -> bool:
    """Whether expire_due cancels fit `f` once its menu `m` has expired: not when the member keeps such fits (keeps_fit), nor while the HyperC team is looking at it (_team_holds)."""
    return not keeps_fit(b, m) and not _team_holds(b, f)


def _while_kept_words(b: dict, now: float | None = None, fid: str | None = None) -> str:
    from . import schedule
    sooner = "cancel the fit in the P34 fit panel, then press “Assemble a new menu now”"
    try:
        doc, source = schedule.effective(b)
        waits = schedule.waits_for(b, fid, now) if source == "schedule" else None
    except Exception:
        source, waits = "none", None
    if source == "schedule":
        if waits:
            sooner = "cancel the fit in the P34 fit panel: the menu waiting for it then starts"
        return f"{schedule.fit_wait_words(b, fid, now)}; to have a menu sooner, {sooner}"
    if source == "cadence":
        return f"the next menu waits for it; to have one sooner, {sooner}"
    return f"no menu is scheduled; for a new one, {sooner}"


def _after_cancel_words(b: dict, now: float | None = None, fid: str | None = None) -> str:
    from . import schedule
    now_btn = "press “Assemble a new menu now” to have one sooner"
    now = now or time.time()
    try:
        doc, source = schedule.effective(b)
        w = schedule.waits_for(b, fid, now) if source == "schedule" and fid else None
        nxt = schedule.next_run(doc, now) if source == "schedule" else None
    except Exception:
        source, nxt, w = "none", None, None
    if w and b.get("status") != "running" and now - float(w["at"]) > schedule.MISSED_AFTER_S:
        w = None
    if w:
        at, tz = float(w["at"]), schedule._tz(doc)
        waited = w.get("fit_id") == fid
        what = (f"the scheduled menu {'that waited for it' if waited else 'due now'} "
                f"({w.get('name') or 'Scheduled menu'} {schedule._fmt(at, tz)})")
        if b.get("status") != "running":
            return (f"{what} starts if the business runs again by "
                    f"{schedule._hhmm(at + schedule.MISSED_AFTER_S, tz, now)}")
        return f"{what} starts now, {schedule.LATE_RULE_NOW}" if waited else f"{what} starts now"
    if nxt:
        return f"the next scheduled menu is {nxt['name']} {schedule._fmt(nxt['at'], schedule._tz(doc))} — {now_btn}"
    if source == "cadence":
        return "the next menu follows on its cadence"
    return "press “Assemble a new menu now” for a new menu"


def expiry_cancel_words(b: dict, m: dict, fid: str) -> tuple[str, str]:
    """orchestrator.cancel_expired_fit: (the event's text, the notification's extra sentence) when menu `m`'s expiry cancelled fit `fid`."""
    exp = time.strftime("%H:%M UTC", time.gmtime(float(m["expires_at"])))
    meta = m.get("meta") or {}
    rel = meta.get("kept_released") if isinstance(meta.get("kept_released"), dict) else {}
    if rel.get("fit_id") == fid and rel.get("action") == "cancelled" and keep_mode(b, m) == "first":
        return (f"fit {fid}, kept past menu #{m['seq']}'s expiry at {exp} until its first portfolio, was cancelled — "
                f"{rel.get('why') or 'none came in time'}; {_after_cancel_words(b, fid=fid)}"), ""
    if rel.get("fit_id") == fid and rel.get("action") == "cancelled":
        return (f"fit {fid}, kept past menu #{m['seq']}'s expiry at {exp}, was cancelled before P34 started it — "
                f"{rel.get('why') or 'its hold ended'}; {_after_cancel_words(b, fid=fid)}"), ""
    choice = meta.get("keep_fit")
    was_kept = (meta.get("kept_past_expiry") or {}).get("fit_id") == fid
    first_cap = was_kept and keep_mode(b, m) == "first"
    why = (" — your choice for this menu (“Cancel it at expiry as usual”)" if choice is False else
           f" — it was kept {_span(KEEP_FIRST_CAP_S)} past the expiry for its first portfolio, and none came"
           if first_cap else f" — “{KEEP_FIT_LABEL}” was switched off" if was_kept else "")
    rec = meta.get("cancel_refused") if isinstance(meta.get("cancel_refused"), dict) else {}
    if rec.get("fit_id") == fid:
        n = int(rec.get("tries") or 1)
        why += (f" (P34 had refused the cancel {n} time{'s' if n != 1 else ''} since "
                f"{time.strftime('%H:%M UTC', time.gmtime(float(rec.get('first_at') or 0)))})")
    if was_kept:
        text = (f"fit {fid}, kept running past menu #{m['seq']}'s expiry at {exp}, was cancelled{why}: its result "
                f"can no longer be used; {_after_cancel_words(b, fid=fid)}")
    elif rec.get("fit_id") == fid:
        text = (f"menu #{m['seq']} expired at {exp} while P34 was still fitting it — fit {fid} was cancelled{why}: "
                f"its result could no longer be used; {_after_cancel_words(b, fid=fid)}")
    else:
        text = (f"menu #{m['seq']} expired at {exp} while P34 was still fitting it — fit {fid} was cancelled{why}: "
                "its result could no longer be used, and the next menu starts on time")
    advice = "" if was_kept or choice is False or business_keep_mode(b) != "off" else \
        (f" To keep such fits running instead, switch on “{KEEP_FIRST_LABEL}” (10 minutes at most) or "
         f"“{KEEP_FULL_LABEL}” on the Menus tab.")
    return text, advice


def record_cancel_refused(m: dict, fid: str, error: str) -> bool:
    old = ((get(m["id"]) or m).get("meta") or {}).get("cancel_refused")
    old = old if isinstance(old, dict) and old.get("fit_id") == fid else None
    now = time.time()
    _patch_meta(m["id"], {"cancel_refused": {
        "fit_id": fid, "first_at": float(old.get("first_at") or now) if old else now, "last_at": now,
        "tries": int(old.get("tries") or 0) + 1 if old else 1, "error": (error or "no answer")[:300]}})
    events.state(m["business_id"], "menus")
    return old is None


def _refused_text(b: dict, m: dict, rec: dict) -> str:
    n = int(rec.get("tries") or 1)
    return (f"P34 refused to cancel fit {rec['fit_id']} at menu #{m['seq']}'s expiry "
            f"({time.strftime('%H:%M UTC', time.gmtime(float(m['expires_at'])))}) — {n} time{'s' if n != 1 else ''} "
            f"since {time.strftime('%H:%M UTC', time.gmtime(float(rec.get('first_at') or 0)))}, the last: "
            f"{rec.get('error') or 'no answer'}; {CANCEL_RETRY}, and {_fit_wait_words(b, rec['fit_id'])}")


def _fit_wait_words(b: dict, fid: str) -> str:
    from . import schedule
    return schedule.fit_wait_words(b, fid)


def cancel_refused_view(b: dict, m: dict | None = None) -> dict | None:
    m = m if m is not None else current(b["id"])
    rec = ((m or {}).get("meta") or {}).get("cancel_refused")
    if not m or m.get("status") != "fitting" or not isinstance(rec, dict) or not m.get("expires_at"):
        return None
    f = _live_fit(m)
    if not f or f["id"] != rec.get("fit_id") or not cancels_at_expiry(b, m, f):
        return None
    return {**{k: rec.get(k) for k in ("fit_id", "first_at", "last_at", "tries", "error")}, "seq": m["seq"],
            "text": _refused_text(b, m, rec)}


def cancel_refused_words(b: dict, m: dict) -> tuple[str, str]:
    rec = (m.get("meta") or {}).get("cancel_refused") or {}
    fid, n = rec.get("fit_id") or m.get("fit_id") or "?", int(rec.get("tries") or 1)
    exp = time.strftime("%H:%M UTC", time.gmtime(float(m["expires_at"])))
    since = time.strftime("%H:%M UTC", time.gmtime(float(rec.get("first_at") or time.time())))
    event = (f"menu #{m['seq']} expired at {exp} while P34 still fits it; cancelling fit {fid} failed "
             f"({rec.get('error') or 'no answer'}) — {'refused' if n == 1 else f'refused {n} times'} since {since}; "
             f"{CANCEL_RETRY}")
    told = (f"menu #{m['seq']} expired at {exp} while P34 is still fitting it, and P34 refused to cancel fit {fid} "
            f"({rec.get('error') or 'no answer'}): {CANCEL_RETRY}, and {_fit_wait_words(b, fid)}")
    return event, told


def setting_said(b: dict, keep: bool | str) -> str:
    mode = keep if keep in KEEP_MODES else ("full" if keep else "off")
    keep = mode != "off"
    m = current(b["id"])
    f = _live_fit(m) if m and m["status"] == "fitting" else None
    past = bool(f and m["expires_at"] and m["expires_at"] < time.time())
    choice = (m["meta"].get("keep_fit") if m else None) if f else None
    if keep:
        said = ("P34 fits now keep running past their menu's expiry until their first portfolio — 10 minutes at "
                "most — and no new menu starts while one runs" if mode == "first" else
                "P34 fits now keep running past their menu's expiry — no new menu starts while one runs")
        if choice is False:
            said += (f"; not fit {f['id']}: your choice for menu #{m['seq']} (“Cancel it at expiry as usual”) "
                     "cancels it at its expiry")
        return said
    said = "A P34 fit still running at its menu's expiry is cancelled again"
    if not f:
        return said
    if choice is True or choice in ("first", "full"):
        return (said + f"; fit {f['id']} stays kept: your choice for menu #{m['seq']} — its “Cancel it at expiry as "
                       "usual” changes that")
    if past and _team_holds(b, f):
        return said + f"; not fit {f['id']} now: {TEAM_HOLD}"
    if past:
        return said + f"; fit {f['id']}, still running past menu #{m['seq']}'s expiry, is cancelled at the next " \
                      "clean-up (within 10 minutes)"
    return said


SESSION_RE = re.compile(r"(?i)\b(?:sessions?|ticks?)\b")
FIT_MIN_S = 600
TYPICAL_FITS_N = 10
TYPICAL_FITS_WINDOW_S = 7 * 86400
INTERVAL_MIN_S, INTERVAL_MAX_S = 15 * 60, 7 * 86400
RELEASED_LATE = "late — not tradable"


def session_market(b: dict | None) -> bool:
    b = b or {}
    if b.get("market_id") == "t5market":
        return True
    p = b.get("params") or {}
    if isinstance(p, str):
        p = db.jload(p, {}) or {}
    return any(SESSION_RE.search(str(p.get(k) or "")) for k in ("t_unit", "decision_cadence"))


def session_bound(b: dict | None, m: dict) -> bool:
    by = (m.get("meta") or {}).get("expires_by")
    if by in ("event", "period"):
        return True
    return by in ("robot", "data_status") and session_market(b)


def menu_interval_s(b: dict, m: dict) -> float:
    exp = float(m.get("expires_at") or time.time())
    out = None
    try:
        from . import schedule
        doc, source = schedule.effective(b)
        if source == "schedule" and doc:
            a = schedule.next_run(doc, exp - 1)
            c = schedule.next_run(doc, a["at"]) if a else None
            if a and c and c["at"] > a["at"]:
                out = float(c["at"] - a["at"])
    except Exception:
        out = None
    if out is None:
        per = scheduler_scripts.parse_every(b.get("cadence") or "")
        if per and per > 0:
            out = float(per) * 60
    if out is None and m.get("ready_at") and exp - float(m["ready_at"]) >= INTERVAL_MIN_S:
        out = exp - float(m["ready_at"])
    return min(max(out or DEFAULT_VALID_S, INTERVAL_MIN_S), INTERVAL_MAX_S)


TYPICAL_FITS_MIN = 3
ROLES = ("full", "reuse")
REUSE_MIN_S = 120
_ROLE_SQL = ("COALESCE(CASE WHEN json_valid(request) THEN COALESCE(json_extract(request, '$.context.timed_as'), "
             "json_extract(request, '$.context.role')) END, '')")


def _role(role: str | None) -> str:
    return "reuse" if role == "reuse" else "full"


def role_sql(role: str | None) -> str:
    """The SQL condition on a fits row for fits of `role` (the role of fits.request.context — its timed_as when set; full: any other)."""
    return f"{_ROLE_SQL}='reuse'" if _role(role) == "reuse" else f"{_ROLE_SQL}!='reuse'"


def fit_role(f: dict | None) -> str:
    if p34.context_role(f) != "reuse":
        return "full"
    req = (f or {}).get("request")
    req = db.jload(req, {}) if isinstance(req, str) else (req or {})
    ctx = req.get("context") if isinstance(req, dict) else None
    return "full" if isinstance(ctx, dict) and ctx.get("timed_as") == "full" else "reuse"


def floor_s(role: str | None = None) -> float:
    """The least a fit of `role` takes (typical_fit_s's floor): FIT_MIN_S, REUSE_MIN_S for a reuse."""
    return float(REUSE_MIN_S if _role(role) == "reuse" else FIT_MIN_S)


def _late_key(role: str | None) -> str:
    return "fit_late_reuse" if _role(role) == "reuse" else "fit_late"


def first_update_s(row: dict) -> float | None:
    if row.get("api") not in p34.PROGRESSIVE:
        return None
    raw = row.get("updates")
    curve = db.jload(raw, []) if isinstance(raw, str) else (raw or [])
    ats = [float(u["at_s"]) for u in curve if isinstance(u, dict) and u.get("at_s") is not None]
    return min(ats) if ats else None


def first_answer_s(row: dict) -> float | None:
    s = first_update_s(row)
    if s is not None:
        return s
    d = row.get("d")
    return float(d) if d is not None else None


def typical_measures(bid: str, since: float | None = None, role: str | None = None) -> list[tuple[float, bool]]:
    after = time.time() - TYPICAL_FITS_WINDOW_S
    after = max(after, float(since)) if since else after
    out = []
    for r in db.q("SELECT api, updates, COALESCE(changed_at, updated_at) - submitted_at d FROM fits WHERE business_id=? "
                  "AND status='done' AND engine!='local' AND released_at IS NULL AND submitted_at>? "
                  f"AND {role_sql(role)} ORDER BY submitted_at DESC LIMIT ?", (bid, after, TYPICAL_FITS_N)):
        s = first_answer_s(r)
        if s is not None and s >= 0:
            out.append((s, first_update_s(r) is not None))
    return out


def typical_fit_s(bid: str, since: float | None = None, role: str | None = None) -> tuple[float, int]:
    import statistics
    xs = [s for s, _first in typical_measures(bid, since, role)]
    if len(xs) < TYPICAL_FITS_MIN:
        return floor_s(role), 0
    return max(float(statistics.median(xs)), floor_s(role)), len(xs)


SIZE_BAND = 2.0
SIZE_MIN_ROWS = 250_000


def _int_rows(v: Any) -> int | None:
    try:
        n = int(v) if v is not None else None
    except (TypeError, ValueError):
        return None
    return n if n and n > 0 else None


def _sent_rows(row: dict | None) -> int | None:
    """The history rows fit `row`'s request carried (fits.request.sent.history_rows), else None."""
    req = (row or {}).get("request")
    req = db.jload(req, {}) if isinstance(req, str) else (req or {})
    sent = req.get("sent") if isinstance(req, dict) else None
    return _int_rows(sent.get("history_rows")) if isinstance(sent, dict) else None


def _request_rows(b: dict) -> int | None:
    """The history rows the next FULL request of business `b` sends, as last measured (fit_window.sent_size), else None."""
    try:
        from . import fit_window
        return _int_rows((fit_window.sent_size(b) or {}).get("rows"))
    except Exception:
        return None


def size_measures(b: dict, since: float | None = None, now: float | None = None, *,
                  rows: int | None = None, before: float | None = None) -> dict | None:
    import statistics
    try:
        rows = _request_rows(b) if rows is None else _int_rows(rows)
        if rows is None or rows < SIZE_MIN_ROWS:
            return None
        from . import p34_context
        now = now or time.time()
        after = now - TYPICAL_FITS_WINDOW_S
        after = max(after, float(since)) if since else after
        top = float(before) if before is not None else now + 86400
        lo, hi = rows / SIZE_BAND, rows * SIZE_BAND
        timed: list[tuple[float, float, int]] = []
        for r in db.q("SELECT api, updates, COALESCE(changed_at, updated_at) - submitted_at d, submitted_at s, "
                      "CASE WHEN json_valid(request) THEN json_extract(request, '$.sent.history_rows') END hr "
                      "FROM fits WHERE business_id=? AND status='done' AND engine!='local' AND released_at IS NULL "
                      f"AND submitted_at>? AND submitted_at<? AND {role_sql('full')} ORDER BY submitted_at DESC "
                      "LIMIT ?", (b["id"], after, top, 3 * TYPICAL_FITS_N)):
            s, n = first_answer_s(r), _int_rows(r.get("hr"))
            if s is not None and s >= 0 and n:
                timed.append((float(r["s"]), float(s), n))
        for r in db.q("SELECT c.created_at s, c.ready_at - c.created_at d, CASE WHEN json_valid(c.meta) THEN "
                      "json_extract(c.meta, '$.history_rows') END hr, CASE WHEN json_valid(f.request) THEN "
                      "json_extract(f.request, '$.sent.history_rows') END fhr, f.status fs, f.engine fe, "
                      "f.released_at fr FROM p34_contexts c LEFT JOIN fits f ON f.id=c.fit_id WHERE c.business_id=? "
                      "AND c.ready_at IS NOT NULL AND c.origin IN ('fit','plan') AND c.created_at>? AND c.created_at<? "
                      "ORDER BY c.created_at DESC LIMIT ?", (b["id"], after, top, p34_context.KEEP_ROWS)):
            if r.get("fs") == "done" and r.get("fe") != "local" and not r.get("fr"):
                continue
            n = _int_rows(r.get("hr")) or _int_rows(r.get("fhr"))
            if n and r.get("d") is not None and float(r["d"]) >= 0:
                timed.append((float(r["s"]), float(r["d"]), n))
        timed.sort(key=lambda t: -t[0])
        items = [s for _at, s, n in timed if lo <= n <= hi][:TYPICAL_FITS_N]
        need = (float(statistics.median(items)) if len(items) >= TYPICAL_FITS_MIN else max(items)) if items else None
        sizes = [n for _at, _s, n in timed]
        smaller = [s for _at, s, n in timed if n < lo][:TYPICAL_FITS_N]
        return {"rows": rows, "lo": lo, "hi": hi, "items": items, "n": len(items), "need_s": need,
                "ref_rows": int(statistics.median(sizes)) if sizes else None, "max_rows": max(sizes) if sizes else None,
                "smaller_s": float(statistics.median(smaller)) if smaller else None}
    except Exception:
        return None


def full_time(b: dict, since: float | None = None, now: float | None = None) -> dict:
    sz = size_measures(b, since, now)
    if sz and sz["n"]:
        return {"need_s": max(float(sz["need_s"]), FIT_MIN_S), "n": sz["n"], "size": sz}
    t, n = typical_fit_s(b["id"], since, "full")
    return {"need_s": t, "n": n, "size": sz}


def _at_size(rows: Any, sz: dict | None) -> bool:
    """`rows` within size record `sz`'s band."""
    n = _int_rows(rows)
    return bool(sz and n and sz["lo"] <= n <= sz["hi"])


def _sizes_differ(a: Any, c: Any) -> bool:
    """Two histories (their rows) are of another size for a full fit's time: both known, not within SIZE_BAND of each other, and not both under SIZE_MIN_ROWS (where size never decides)."""
    x, y = _int_rows(a), _int_rows(c)
    if not x or not y or (x < SIZE_MIN_ROWS and y < SIZE_MIN_ROWS):
        return False
    return not x / SIZE_BAND <= y <= x * SIZE_BAND


def less_history_helps(ev: dict | None) -> bool:
    sz = (ev or {}).get("size")
    if not sz:
        return False
    s = sz.get("smaller_s")
    return s is None or float(s) < float(ev["need_s"])


def builds_ahead(b: dict) -> bool:
    try:
        from . import fit_burst, p34_context
        return bool(p34_context.uses_v3(b) and p34_context.mode(b) != "fresh" and not fit_burst.limited()
                    and p34_context.fast(b))
    except Exception:
        return False


PROBE_EVERY_S = 86400
PROBE_WORDS = "probe: checking whether P34 is faster again"
LATE_FITS_MIN = 2


def _probe_rec(b: dict | None) -> dict:
    rec = ((b or {}).get("meta") or {}).get("fit_probe")
    return rec if isinstance(rec, dict) else {}


def _evidence_since(b: dict | None, role: str | None = None) -> float | None:
    """When the business's fit-time evidence starts: just before its last probe done in time was sent (fit_need, note_late), else None (the whole TYPICAL_FITS_WINDOW_S)."""
    probe = _probe_rec(b)
    if probe.get("outcome") == "in_time" and probe.get("submitted_at") and _role(probe.get("role")) == _role(role):
        return float(probe["submitted_at"]) - 1
    return None


def late_standing(b: dict, now: float | None = None, since: float | None = None, but: str | None = None,
                  role: str | None = None) -> dict | None:
    key = _late_key(role)
    late = ((b.get("meta") or {}).get(key) if isinstance((b.get("meta") or {}).get(key), dict) else None)
    if not late or (now or time.time()) - float(late.get("at") or 0) > TYPICAL_FITS_WINDOW_S \
            or float(late.get("bound_s") or 0) <= 0 or (since and float(late.get("submitted_at") or 0) < since):
        return None
    if db.q1("SELECT 1 FROM fits WHERE business_id=? AND status='done' AND released_at IS NULL AND engine!='local' "
             f"AND submitted_at>? AND id!=? AND {role_sql(role)} LIMIT 1",
             (b["id"], float(late.get("submitted_at") or 0), but or "")):
        return None
    return late


def late_count(late: dict | None) -> int:
    """How many late fits in a row a late record stands for (meta.fit_late.n — a record from before it was counted: one)."""
    if not late:
        return 0
    try:
        return max(1, int(late.get("n") or 1))
    except (TypeError, ValueError):
        return 1


def fit_need(b: dict, now: float | None = None, role: str | None = None) -> dict:
    now = now or time.time()
    since = _evidence_since(b, role)
    if _role(role) == "full":
        ft = full_time(b, since, now)
        need, n, sz = ft["need_s"], ft["n"], ft["size"]
    else:
        (need, n), sz = typical_fit_s(b["id"], since, role), None
    late = late_standing(b, now, since, role=role)
    if late and not operating(b):
        late = None
    if late and _role(role) == "full" and _int_rows(late.get("rows")) \
            and _sizes_differ(late["rows"], sz["rows"] if sz else _request_rows(b)):
        late = None
    alone = bool(late and sz and not sz["n"] and _at_size(late.get("rows"), sz))
    if late and n and late_count(late) < LATE_FITS_MIN and not alone:
        late = None
    if late and float(late["bound_s"]) + 1 > need:
        return {"need_s": float(late["bound_s"]) + 1, "n": n, "late": late, "size": sz if alone else None}
    return {"need_s": need, "n": n, "late": None, "size": sz if sz and sz["n"] else None}


def need_words(b: dict, role: str | None = None) -> str:
    ev = fit_need(b, role=role)
    if ev["late"]:
        k, had = late_count(ev["late"]), _span(float(ev["late"]["bound_s"]))
        if k >= 2:
            return f"its last {k} P34 fits in a row did not finish in time (the last one had {had})"
        sz = ev.get("size")
        if sz:
            from .fit_window import _short
            ref = f"; its earlier fits were timed on about {_short(sz['ref_rows'])}" if sz.get("ref_rows") else ""
            return (f"its last P34 fit — the first on a history this size (about "
                    f"{_short(ev['late'].get('rows') or sz['rows'])} rows{ref}) — did not finish within the {had} it "
                    "had")
        return f"its last P34 fit did not finish within the {had} it had"
    if ev.get("size"):
        return size_words(ev["size"], ev["need_s"])
    return typical_words(b["id"], ev["need_s"], ev["n"], role)


def size_words(sz: dict, t: float) -> str:
    from .fit_window import _short
    n = int(sz.get("n") or 0)
    how = ("timed once at this size" if n == 1 else f"the longer of the {n} timed at this size" if n == 2 else
           f"the median of the last {n} timed at this size")
    floor = f", at least {_span(FIT_MIN_S)}" if t <= FIT_MIN_S else ""
    return (f"on a history this size (about {_short(sz['rows'])} rows) a full P34 fit of this business takes about "
            f"{_span(t)} to its first answer ({how}{floor})")


def note_late(b: dict, m: dict, f: dict, until: float | None = None) -> None:
    try:
        fr = db.q1("SELECT id, submitted_at, request FROM fits WHERE id=?", (f["id"],)) or f
        role = fit_role(fr)
        sub = float(fr.get("submitted_at") or 0)
        until = float(until or m.get("expires_at") or time.time())
        ready = float(m.get("ready_at") or 0)
        bound = (until - ready) if ready and 0 <= sub - ready <= FIT_MIN_S else (until - sub)
        if not sub or bound <= 0:
            return
        bid, now = b["id"], time.time()
        cur = db.business(bid) or b
        prev = late_standing(cur, now, _evidence_since(cur, role), but=fr["id"], role=role)
        if prev and role == "full" and _sizes_differ(prev.get("rows"), _sent_rows(fr)):
            prev = None
        n = late_count(prev) + (0 if prev and prev.get("fit_id") == fr["id"] else 1)
        db.merge_meta(bid, **{_late_key(role): {"at": now, "fit_id": fr["id"], "submitted_at": sub, "bound_s": bound,
                                                "n": n, "rows": _sent_rows(fr)}})
        probe = _probe_rec(db.business(bid) or b)
        if probe.get("fit_id") == fr["id"]:
            db.merge_meta(bid, fit_probe={**probe, "outcome": "late", "ended_at": now})
            events.emit("supervisor", f"the probe fit {fr['id']} did not finish within the {_span(bound)} it had — P34 "
                                      "is still slower than this market's menus last; the next probe is in a day",
                        business_id=bid)
    except Exception as e:
        events.emit("error", f"the late fit {f.get('id')} was not recorded: {e}", business_id=b.get("id"))


def first_at_size(b: dict, fid: str) -> bool:
    try:
        fr = db.q1("SELECT id, submitted_at, request FROM fits WHERE id=?", (fid,))
        rows = _sent_rows(fr)
        if not fr or not rows or rows < SIZE_MIN_ROWS or fit_role(fr) != "full":
            return False
        sub = float(fr.get("submitted_at") or 0)
        sz = size_measures(b, _evidence_since(b, "full"), sub, rows=rows, before=sub)
        return bool(sz and not sz["n"] and sz["max_rows"] and sz["max_rows"] * SIZE_BAND < rows)
    except Exception:
        return False


def is_probe(m: dict | None) -> bool:
    return bool(isinstance(((m or {}).get("meta") or {}).get("probe"), dict))


def probe_due(b: dict, now: float | None = None) -> bool:
    meta = b.get("meta") or {}
    clock = float(meta.get("fit_probe_clock") or 0)
    if not clock:
        return False
    last = float(_probe_rec(b).get("at") or 0)
    return (now or time.time()) - max(clock, last) >= PROBE_EVERY_S


def mark_probe(b: dict, m: dict, why: str) -> None:
    """Menu `m` is this business's probe (menus.meta.probe; meta.fit_probe {at, menu_id, outcome assembling|sent})."""
    now = time.time()
    _patch_meta(m["id"], {"probe": {"at": now, "why": why[:300]}})
    db.merge_meta(b["id"], fit_probe={"at": now, "menu_id": m["id"], "outcome": "assembling", "why": why[:300]})
    events.emit("supervisor", f"menu #{m['seq']} is a {PROBE_WORDS} — {why}", business_id=b["id"])


def probe_result(b: dict, f: dict) -> bool:
    """orchestrator.on_fit_terminal: the probe's fit finished."""
    rec = _probe_rec(b)
    if not rec or rec.get("fit_id") != f["id"] or rec.get("outcome") not in ("sent", "assembling"):
        return False
    now = time.time()
    m = db.q1("SELECT expires_at FROM menus WHERE id=?", (rec.get("menu_id"),)) if rec.get("menu_id") else None
    landed = float(f.get("changed_at") or f.get("updated_at") or now)
    if f.get("status") == "done" and not f.get("released_at") and m and m.get("expires_at") \
            and landed > float(m["expires_at"]):
        db.merge_meta(b["id"], fit_probe={**rec, "outcome": "late", "ended_at": now})
        return False
    if f.get("status") == "done" and not f.get("released_at"):
        db.merge_meta(b["id"], fit_probe={**rec, "outcome": "in_time", "ended_at": now}, fit_probe_clock=None,
                      assembly_skip=None, **{_late_key(rec.get("role")): None})
        text = (f"the probe fit {f['id']} finished in time — P34 is faster again: this business's scheduled menus "
                "are assembled and fitted again")
        events.emit("supervisor", text, business_id=b["id"])
        db.notify(b["id"], "info", f"“{b['name']}”: {text}.")
        for panel in ("schedule", "menus", "business"):
            events.state(b["id"], panel)
        return True
    if f.get("status") == "failed" and f.get("error_code") != "fit_canceled":
        db.merge_meta(b["id"], fit_probe={**rec, "outcome": "failed", "ended_at": now})
    return False


def _span(s: float) -> str:
    s = max(0.0, float(s))
    if s < 5400:
        return f"{max(1, int(round(s / 60)))} min"
    if s < 2 * 86400:
        return f"{s / 3600:.1f} h".replace(".0 h", " h")
    return f"{s / 86400:.1f} days".replace(".0 days", " days")


def typical_words(bid: str, t: float | None = None, n: int | None = None, role: str | None = None) -> str:
    if t is None or n is None:
        t, n = typical_fit_s(bid, role=role)
    if _role(role) == "reuse":
        if not n:
            return f"a P34 fit that reuses its kept context takes at least {_span(t)}"
        floor = f", at least {_span(REUSE_MIN_S)}" if t <= REUSE_MIN_S else ""
        return (f"P34's first answer to a fit that reuses its kept context comes after about {_span(t)} (the median of "
                f"its last {n} such fit{'s' if n != 1 else ''}{floor})")
    if not n:
        return f"a P34 fit takes at least {_span(t)}"
    floor = f", at least {_span(FIT_MIN_S)}" if t <= FIT_MIN_S else ""
    if any(first for _s, first in typical_measures(bid)):
        return (f"P34's first answer for this business comes after about {_span(t)} (the median of its last {n} "
                f"fit{'s' if n != 1 else ''}{floor})")
    return f"this business's fits take about {_span(t)} (the median of its last {n} done fit{'s' if n != 1 else ''}" \
           f"{floor})"


CUT_NOTICE_S = 12 * 3600
CUT_WINDOW_S = 7 * 86400
CUT_WORDS = ("menu #{seq} reached its {when} before P34 finished its full calculation: the app used P34's latest "
             "answer (update {upd}: {what}) — the deeper updates P34 was still calculating were not waited for, so "
             "P34 is not used fully")
CUT_ADVICE = "lengthen the menus' validity or slow the schedule"


def cut_short(b: dict, m: dict, f: dict, *, by: str = "use_by", notify: bool = True) -> bool:
    try:
        st = p34.v2_state(f)
        steps, has = p34.ready(f)
        upd = int(st.get("update") or 0) or steps
        if (f.get("api") not in p34.PROGRESSIVE or upd < 1 or st.get("status") == "final"
                or st.get("more_expected") is False):
            return False
        from . import calc_budget
        now, bid = time.time(), b["id"]
        sel = int(st.get("n_selected") or 0)
        at = calc_budget.use_by(m) if by == "use_by" else m.get("expires_at")
        text = CUT_WORDS.format(seq=m["seq"], when=f"use-by ({_utc(at)})" if by == "use_by" else
                                f"expiry ({_utc(at)})", upd=upd,
                                what=f"{sel} trade{'s' if sel != 1 else ''}" if sel else
                                "the portfolio P34 issues from the steps ready" if steps and has else
                                "nothing selected")
        _patch_meta(m["id"], {"cut_short": {"at": now, "fit_id": f["id"], "update": upd, "selected": sel, "by": by}})
        events.emit("supervisor", f"{text} — {CUT_ADVICE}", business_id=bid)
        with db._write_lock:
            cur = db.business(bid) or b
            rec = (cur.get("meta") or {}).get("fit_cut")
            rec = rec if isinstance(rec, dict) else {}
            n = int(rec.get("n") or 0) + 1
            last = float(rec.get("notified_at") or 0)
            tell = notify and now - last >= CUT_NOTICE_S
            db.merge_meta(bid, fit_cut={"n": 0 if tell else n, "total": int(rec.get("total") or 0) + 1, "at": now,
                                        "menu": m["seq"], "notified_at": now if tell else last})
        if tell:
            more = f" ({n} menus cut short since the last notice)" if n > 1 else ""
            db.notify(bid, "warn", f"“{b['name']}”: {text}{more}. To use P34 fully: {CUT_ADVICE}.")
        events.state(bid, "menus")
        return True
    except Exception as e:
        events.emit("error", f"the warning for menu #{m.get('seq')} cut short of P34's calculation failed: {e}",
                    business_id=b.get("id"))
        return False


def cut_view(b: dict, now: float | None = None) -> str | None:
    now = now or time.time()
    rows = db.q("SELECT seq, json_extract(meta, '$.cut_short.at') at FROM menus WHERE business_id=? AND json_valid(meta) "
                "AND json_extract(meta, '$.cut_short.at')>? ORDER BY seq DESC", (b["id"], now - CUT_WINDOW_S))
    if not rows:
        return None
    n = len(rows)
    return (f"{n} menu{'s' if n != 1 else ''} in the last {CUT_WINDOW_S // 86400} days (the latest #{rows[0]['seq']}, "
            f"{_utc(rows[0]['at'])}) reached {'their' if n != 1 else 'its'} use-by before P34 finished its full "
            f"calculation — the app used P34's latest answer, so P34 is not used fully: {CUT_ADVICE}.")


def too_late_to_send(b: dict, m: dict | None, now: float | None = None, role: str | None = None) -> str | None:
    """Why no fit is sent for menu `m` now: less time is left before its expiry than this business's fits take (typical_fit_s) — its result could only land after it."""
    if not m or not m.get("expires_at"):
        return None
    now = now or time.time()
    left = float(m["expires_at"]) - now
    if left >= fit_need(b, now, role)["need_s"]:
        return None
    return (f"only {_span(left)} was left before its expiry at "
            f"{time.strftime('%H:%M UTC', time.gmtime(float(m['expires_at'])))}, and {need_words(b, role)}")


VALIDITY_MENUS_N, VALIDITY_MENUS_MIN = 5, 3
SKIP_WHY = ("this market's P34 fits take {fit}, longer than its menus stay valid ({valid}) — lengthen the validity "
            "or slow the schedule")
SKIP_WHY_SIZE = ("this market's full P34 fits on a history this size (about {rows} rows) take {fit}, longer than its "
                 "menus stay valid ({valid}) — lengthen the validity, slow the schedule, or send P34 less history "
                 "(“Data used for the fit” on the Data tab)")
SKIP_WHY_SIZE_SAME = ("this market's full P34 fits on a history this size (about {rows} rows) take {fit}, longer than "
                      "its menus stay valid ({valid}) — lengthen the validity or slow the schedule (its fits on less "
                      "history took as long)")
SKIP_LANE = "Skipped since {since}: {why}"
SKIP_SHOWN_S = 36 * 3600


def validity_estimate(b: dict, now: float | None = None) -> tuple[float, int] | None:
    now = now or time.time()
    since = now - TYPICAL_FITS_WINDOW_S
    v = db.q1("SELECT MAX(created_at) t FROM schedule_versions WHERE business_id=?", (b["id"],))
    if v and v.get("t"):
        since = max(since, float(v["t"]))
    rows = db.q("SELECT expires_at - ready_at d FROM menus WHERE business_id=? AND ready_at IS NOT NULL AND "
                "expires_at IS NOT NULL AND ready_at>? AND COALESCE(json_extract(CASE WHEN json_valid(meta) THEN meta "
                "END, '$.expires_by'), '')!='late_fit' ORDER BY ready_at DESC LIMIT ?",
                (b["id"], since, VALIDITY_MENUS_N))
    xs = [max(0.0, float(r["d"])) for r in rows if r["d"] is not None]
    return (max(xs), len(xs)) if len(xs) >= VALIDITY_MENUS_MIN else None


def assembly_skip(b: dict, now: float | None = None, role: str | None = None) -> dict | None:
    if role is None:
        try:
            from . import p34_context
            role = p34_context.expected_role(b, now)
        except Exception:
            role = "full"
    ev = fit_need(b, now, role)
    need, n = ev["need_s"], ev["n"]
    if not n and not ev["late"]:
        return None
    est = validity_estimate(b, now)
    if not est or est[0] >= need:
        return None
    k = late_count(ev["late"])
    sz = ev.get("size")
    fit = (f"over {_span(need - 1)}" + (f" (its last {k} fits in a row)" if k >= 2 else "") if ev["late"]
           else f"~{_span(need)}" + (" to their first answer"
                                     if sz or any(x for _s, x in typical_measures(b["id"], role=role)) else ""))
    out = {"why": SKIP_WHY.format(fit=fit, valid=_span(est[0])), "typical_s": need, "fits": n,
           "valid_s": est[0], "menus": est[1]}
    if sz:
        from .fit_window import _short
        out["why"] = (SKIP_WHY_SIZE if less_history_helps(ev) else SKIP_WHY_SIZE_SAME).format(
            rows=_short(sz["rows"]), fit=fit, valid=_span(est[0]))
        if builds_ahead(b):
            out["ahead"] = True
    return out


def skip_view(b: dict, now: float | None = None) -> dict | None:
    rec = (b.get("meta") or {}).get("assembly_skip")
    now = now or time.time()
    if not isinstance(rec, dict) or not rec.get("at") or now - float(rec["at"]) > SKIP_SHOWN_S:
        return None
    if rec.get("kind") == "no_data":
        from . import no_data_hold
        if not no_data_hold.holding(b, now):
            return None
    since = float(rec.get("since") or rec["at"])
    probe = _probe_rec(b)
    probing = bool(rec.get("probe_menu") and probe.get("menu_id") == rec["probe_menu"]
                   and probe.get("outcome") in ("assembling", "sent"))
    line = (f"{PROBE_WORDS[0].upper()}{PROBE_WORDS[1:]} (menus skipped since {_utc(since)}: {rec.get('why') or ''})"
            if probing else SKIP_LANE.format(since=_utc(since), why=rec.get("why") or ""))
    return {"line": line, "why": rec.get("why") or "", "since": since, "at": float(rec["at"]),
            "skipped": int(rec.get("n") or 1), "probe": probing, "kind": rec.get("kind") or ""}


def hold_limit(b: dict, m: dict, f: dict) -> tuple[float, str]:
    exp = float(m["expires_at"])
    at = time.strftime("%H:%M UTC", time.gmtime(exp))
    if keep_mode(b, m) == "warmup":
        from . import warmup
        end = warmup.until(b, m, f)
        return end, (f"its warm-up ran {_span(end - float(f.get('submitted_at') or end))} without an answer from a "
                     "model that can score menus")
    if keep_mode(b, m) == "first":
        return exp + KEEP_FIRST_CAP_S, (f"it was kept {_span(KEEP_FIRST_CAP_S)} past the menu's expiry ({at}) for its "
                                        "first portfolio, and none came")
    need = fit_need(b, role=fit_role(f if "request" in f else db.q1("SELECT request FROM fits WHERE id=?",
                                                                       (f["id"],))))["need_s"]
    rec = (m.get("meta") or {}).get("fit_sent")
    if isinstance(rec, dict) and rec.get("fit_id") == f["id"]:
        left = rec.get("left_s")
    else:
        left = exp - float(f["submitted_at"]) if f.get("submitted_at") else None
    if left is not None and float(left) < need:
        return exp, (f"it was sent with only {_span(max(0.0, float(left)))} left before the menu's expiry ({at}), and "
                     f"{need_words(b)} — its result could never be used in time")
    if session_bound(b, m):
        return exp, f"its market session closed at {at}: a result after it cannot be traded"
    iv = menu_interval_s(b, m)
    return exp + iv, f"it was kept one menu interval ({_span(iv)}) past the menu's expiry ({at})"


def release_due(b: dict, m: dict, f: dict, now: float | None = None) -> str | None:
    """Why kept fit `f` of menu `m` no longer holds the business now (hold_limit passed), else None."""
    until, why = hold_limit(b, m, f)
    return why if (now or time.time()) >= until else None


def release_kept(b: dict, m: dict, f: dict, why: str, now: float | None = None) -> bool:
    from . import codex_runner
    now = now or time.time()
    team = _team_holds(db.business(m["business_id"]) or b, f)
    if not codex_runner.claim("UPDATE fits SET released_at=? WHERE id=? AND released_at IS NULL AND status IN "
                              "('grounding','queued','processing')", (now, f["id"])):
        return False
    stop_v2 = (db.q1("SELECT api FROM fits WHERE id=?", (f["id"],)) or {}).get("api") in p34.PROGRESSIVE and not team
    try:
        until = min(hold_limit(b, m, f)[0], now)
    except Exception:
        until = now
    note_late(b, m, f, until)
    exp = _utc(m["expires_at"])
    note = (f"expired at {exp} — its kept fit {f['id']} still runs at P34, but no longer holds the business: {why}; "
            f"its result is recorded, {RELEASED_LATE}")
    _move(m["id"], ("fitting",), "expired", note=note,
          meta={"kept_released": {"fit_id": f["id"], "at": now, "why": why, "action": "released"}})
    bid = m["business_id"]
    text = (f"menu #{m['seq']}'s {'' if team and not keeps_fit(b, m) else 'kept '}fit {f['id']} no longer holds the "
            f"business — {why}; "
            + ("its calculation is stopped (what P34 served is kept)" if stop_v2 else
               f"it finishes at P34{' (the HyperC team can still look at it there)' if team else ''}")
            + f", its result is recorded ({RELEASED_LATE}), and the next menu opens on time")
    events.emit("supervisor", text, business_id=bid)
    db.notify(bid, "info", f"“{b['name']}”: {text}.")
    for panel in ("menus", "fits", "business"):
        events.state(bid, panel)
    if stop_v2:
        try:
            p34.stop(f["id"], by="expiry", why=why)
            from . import orchestrator
            orchestrator._handed(db.business(bid) or b, f["id"])
        except Exception as e:
            events.emit("supervisor", f"stopping the released fit {f['id']} failed ({str(e)[:160] or type(e).__name__})"
                                      " — tried again at the next poll", business_id=bid)
    return True


def end_kept_hold(b: dict, m: dict, now: float | None = None) -> tuple[str, str] | None:
    from . import orchestrator
    f = _live_fit(m)
    fr = db.q1("SELECT id, status, submitted_at, released_at FROM fits WHERE id=?", (f["id"],)) if f else None
    if not fr or fr.get("released_at"):
        return None
    why = release_due(b, m, fr, now)
    if not why:
        return None
    if keep_mode(b, m) == "warmup" and not _team_holds(b, fr):
        from . import warmup
        nf = orchestrator.end_calculation(b, db.q1("SELECT * FROM fits WHERE id=?", (fr["id"],)) or fr, m,
                                          {"op": "stop", "by": warmup.CANCELED_BY, "since": now or time.time(),
                                           "why": why})
        return ("stopped", why) if nf else None
    if (fr["status"] in ("grounding", "queued") or keep_mode(b, m) == "first") and not _team_holds(b, fr) and \
            orchestrator.cancel_expired_fit(b, fr, m, release=why):
        return "cancelled", why
    fr = db.q1("SELECT id, status, submitted_at FROM fits WHERE id=?", (fr["id"],)) or fr
    if fr["status"] in p34.LIVE and release_kept(b, get(m["id"]) or m, fr, why, now):
        return "released", why
    return None



def kept_run_cap_s(b: dict) -> float | None:
    try:
        factor = float(db.get_setting("kept_fit_run_cap_factor", KEPT_RUN_CAP_FACTOR))
    except (TypeError, ValueError):
        factor = KEPT_RUN_CAP_FACTOR
    if factor <= 0:
        return None
    return max(float(KEPT_RUN_CAP_MIN_S), factor * typical_fit_s(b["id"])[0])


def cap_released_fits(now: float | None = None, business_id: str | None = None) -> list[str]:
    from . import attempts, orchestrator
    now = now or time.time()
    only, args = ("AND business_id=? ", (business_id,)) if business_id else ("", ())
    done = []
    for f in db.q(f"SELECT * FROM fits WHERE released_at IS NOT NULL AND engine!='local' AND status IN "
                  f"({','.join('?' * len(p34.LIVE))}) {only}ORDER BY submitted_at", (*p34.LIVE, *args)):
        b = db.business(f["business_id"])
        if not b or b["status"] == "archived" or _team_holds(b, f) or not f.get("submitted_at"):
            continue
        cap = kept_run_cap_s(b)
        ran = now - float(f["submitted_at"])
        if cap is None or ran < cap:
            continue
        fid = f["id"]
        took = orchestrator.claim_fit(fid, finished=False)
        try:
            p34.cancel(fid)
        except Exception as e:
            if took:
                db.update("fits", "id", fid, {"handled_at": None})
            events.emit("supervisor", f"cancelling the released kept fit {fid} failed "
                                      f"({str(getattr(e, 'detail', '') or e)[:160]}) — tried again at the next pass",
                        business_id=b["id"])
            continue
        db.update("fits", "id", fid, {"status": "failed", "error_code": "fit_canceled", "canceled_by": "kept_cap",
                                      "updated_at": now, "changed_at": now})
        ended = db.q1("SELECT * FROM fits WHERE id=?", (fid,)) or f
        for record in (attempts.on_fit_terminal, on_fit_terminal):
            try:
                record(db.business(b["id"]) or b, ended)
            except Exception as e:
                events.emit("error", f"recording the cancelled kept fit {fid}: {e}", business_id=b["id"])
        text = (f"kept fit {fid} was cancelled at P34 — it ran {_span(ran)} since it was sent, past the {_span(cap)} "
                "a kept fit may run on (a multiple of this business's usual fit time); its menu had expired, its "
                "result could only have been recorded, and it held P34's queue meanwhile")
        events.emit("supervisor", text, business_id=b["id"])
        db.notify(b["id"], "info", f"“{b['name']}”: {text}.")
        events.state(b["id"], "fits")
        done.append(fid)
    return done

def kept_live(b: dict | None, m: dict | None, now: float | None = None) -> dict | None:
    if not m or m.get("status") != "fitting" or not m.get("expires_at") or m["expires_at"] >= (now or time.time()):
        return None
    if not keeps_fit(b if b is not None else db.business(m["business_id"]), m):
        return None
    return _live_fit(m)


def _kept_late(b: dict, m: dict, f: dict, now: float) -> bool:
    """on_fit_terminal: fit `f` of the fitting menu `m` lands past the menu's expiry, and the member keeps such fits."""
    return bool(m["status"] == "fitting" and m.get("fit_id") == f["id"] and m["expires_at"] and m["expires_at"] < now
                and keeps_fit(b, m))


def keep_past_expiry(b: dict, m: dict, f: dict, now: float | None = None) -> bool:
    from . import codex_runner
    now = now or time.time()
    rec = {"fit_id": f["id"], "at": now, "expired_at": m["expires_at"]}
    if not codex_runner.claim("UPDATE menus SET meta=json_patch(COALESCE(meta,'{}'), ?), updated_at=? WHERE id=? AND "
                              "status='fitting' AND COALESCE(json_extract(meta, '$.kept_past_expiry.fit_id'), '')!=?",
                              (db.jdump({"kept_past_expiry": rec}), now, m["id"], f["id"])):
        return False
    bid = m["business_id"]
    mode = keep_mode(b, m)
    if mode == "warmup":
        from . import warmup
        text = warmup.WORDS["kept"].format(seq=m["seq"], exp=_utc(m["expires_at"]), fid=f["id"],
                                           until=_utc(warmup.until(b, m, db.q1(
                                               "SELECT id, submitted_at FROM fits WHERE id=?", (f["id"],)) or f)))
        events.emit("supervisor", text, business_id=bid)
        events.state(bid, "menus")
        return True
    by = (f"your setting “{_setting_label(b)}”" if _kept_by(m) == "your setting" else _kept_by(m)) \
        + " on the Menus tab"
    until = (f" until its first portfolio — {_span(KEEP_FIRST_CAP_S)} at most, then it is cancelled"
             if mode == "first" else "")
    text = (f"menu #{m['seq']} expired at {time.strftime('%H:%M UTC', time.gmtime(float(m['expires_at'])))} while P34 "
            f"is still fitting it — fit {f['id']} keeps running{until} ({by}); {_while_kept_words(b, now, f['id'])}")
    events.emit("supervisor", text, business_id=bid)
    by_session = ((m.get("meta") or {}).get("expires_by") in ("robot", "event"))
    db.notify(bid, "info", f"“{b['name']}”: {text}." + (
        f" This menu expired at {EXPIRES_BY[m['meta']['expires_by']]}: {SESSION_LATE}." if by_session else ""))
    events.state(bid, "menus")
    return True


def kept_refusal(b: dict, f: dict) -> str | None:
    m = current(b["id"])
    if not m or (kept_live(b, m) or {}).get("id") != f["id"]:
        return None
    if keep_mode(b, m) == "warmup":
        from . import warmup
        return (f"menu #{m['seq']}'s warm-up fit {f['id']} still builds P34's cache past the menu's expiry at "
                f"{_utc(m['expires_at'])} (until {_utc(warmup.until(b, m, f))} at most) — a fresh menu is assembled "
                "on the cache once a model can score menus")
    return (f"the P34 fit of menu #{m['seq']} (fit {f['id']}) is still running past the menu's expiry at "
            f"{time.strftime('%H:%M UTC', time.gmtime(float(m['expires_at'])))} — kept by {_kept_by(m)} on the Menus "
            f"tab; {_while_kept_words(b, fid=f['id'])}")


def late_fit_words(m: dict | None) -> str:
    late = ((m or {}).get("meta") or {}).get("late_fit")
    if not isinstance(late, dict) or late.get("fit_id") != m.get("fit_id"):
        return ""
    by = late.get("old_expires_by")
    return (f" It landed after menu #{m['seq']} expired ({_utc(late.get('old_expires_at'))}): the fit was kept "
            "running, so the robot re-checks every selected item and price on the live market before it builds a "
            "cart." + (f" The menu expired at {EXPIRES_BY[by]}: {SESSION_LATE} (the robot then ends it without a "
                       "trade)." if by in ("robot", "event") else ""))


def _kept_note(m: dict, mode: str = "full") -> str:
    until = (f" until its first portfolio ({_span(KEEP_FIRST_CAP_S)} past the expiry at most, then the app cancels it)"
             if mode == "first" else "")
    return (f"Menu #{m['seq']} expired at {_utc(m['expires_at'])} while P34 is still fitting it. The member keeps such "
            f"fits: it keeps running{until}, and no new menu starts while it runs. When its result lands you re-check "
            "every selected key and price on the live market before the cart — never build a cart from this menu's "
            "old prices.")


def _late_note(m: dict) -> str | None:
    """The robot's words for a menu fitted from a kept fit's late result (meta.late_fit): None for any other."""
    late = (m.get("meta") or {}).get("late_fit")
    if not isinstance(late, dict) or late.get("fit_id") != m.get("fit_id"):
        return None
    return (f"LATE RESULT: menu #{m['seq']}'s prices expired at {_utc(late.get('old_expires_at'))} while P34 was still "
            "fitting it; the member keeps such fits, so its selection may still be used — with care. Before you "
            "build a cart, re-check every selected key on the LIVE market: leave out the ones that are gone or whose "
            "price no longer keeps the profit, and give the cart a fresh `--valid-until` (the live session's close). "
            "Only keys P34 selected go into the cart: never put another key (a live session's offer P34 never saw) "
            "in place of a gone one — `hcb trade propose` refuses it. A key of a market session that has closed "
            "never comes back (t5market's offer keys belong to one tick): if the selection's session has closed, or "
            "nothing is left, `hcb menu no-trade --reason …`.")


LATE_CART_ERRORS = 20


def late_cart_errors(b: dict, fit: Any, lines: Any) -> list[str]:
    from . import attempts
    m = current(b["id"])
    late = ((m or {}).get("meta") or {}).get("late_fit")
    if not m or not isinstance(late, dict) or late.get("fit_id") != m.get("fit_id") or not isinstance(lines, list):
        return []
    if fit not in (None, "") and fit != m["fit_id"]:
        return []
    sel = attempts._selection(m["fit_id"]) or {}
    rows = sel.get("rows") or []
    keys = {str(r["key"]) for r in rows if r.get("key") not in (None, "")}
    if not keys or int(sel.get("n_selected") or 0) > len(rows):
        return []
    bad = [(i, str(ln["key"])) for i, ln in enumerate(lines) if isinstance(ln, dict)
           and ln.get("key") not in (None, "") and str(ln["key"]) not in keys]
    errs = [f"lines[{i}].key: “{k}” is not in P34's selection (fit {m['fit_id']}) — menu #{m['seq']} is a late "
            "result: only the keys P34 selected go into its cart, re-checked on the live market; never one in place "
            "of a gone key. Drop the line — or `hcb menu no-trade --reason …` if nothing is left"
            for i, k in bad[:LATE_CART_ERRORS]]
    if len(bad) > LATE_CART_ERRORS:
        errs.append(f"… and {len(bad) - LATE_CART_ERRORS} more lines whose key P34 did not select")
    return errs


def robot_expiry_note(b: dict, m: dict | None) -> str | None:
    if not m or m["status"] in CLOSED:
        return None
    now = time.time()
    past = bool(m["expires_at"] and m["expires_at"] < now)
    if not past and m["status"] in ("fitted", "proposed") and _late_note(m):
        return _late_note(m)
    keep = keeps_fit(b, m)
    hold = not keep and _team_holds(b, _live_fit(m) or {"id": m.get("fit_id") or ""})
    if keep_mode(b, m) == "warmup" and m["status"] == "fitting":
        from . import warmup
        f = _live_fit(m) or {"id": m.get("fit_id"), "submitted_at": (warmup.mark_of(m) or {}).get("at")}
        fr = db.q1("SELECT id, submitted_at FROM fits WHERE id=?", (f["id"],)) or f
        return (warmup.WORDS["robot_kept"].format(seq=m["seq"], exp=_utc(m["expires_at"]),
                                                  until=_utc(warmup.until(b, m, fr))) if past else
                warmup.WORDS["robot_ready"].format(exp=_utc(m["expires_at"])))
    if past and m["status"] == "fitting":
        return _kept_note(m, keep_mode(b, m)) if keep else (
            f"Menu #{m['seq']} expired at {_utc(m['expires_at'])} while P34 is still fitting it: "
            + ("the HyperC team is looking at this fit, so the app leaves it running — but its result can no longer "
               "be used: never build a cart from this menu." if hold else
               "the app cancels the fit (its result can no longer be used)."
               + (" P34 refused the cancel so far; the app tries again every 10 minutes — never build a cart from "
                  "this menu." if cancel_refused_view(b, m) else "")))
    if past or m["status"] in ("fitted", "proposed"):
        return None
    at = f" ({_utc(m['expires_at'])})" if m["expires_at"] else ""
    if keep and keep_mode(b, m) == "first":
        return (f"If P34 has not served this menu's first portfolio by its expiry{at}, the fit keeps running until it "
                f"does — {_span(KEEP_FIRST_CAP_S)} past the expiry at most, then the app cancels it (the member keeps "
                "such fits until their first portfolio: `hcb whoami` keep_fits_mode); that portfolio comes to "
                "Execute, where you re-check every selected key and price on the live market before the cart.")
    if keep and session_bound(b, m):
        return (f"If P34 is still fitting this menu at its expiry{at} — its market session's close — the fit no "
                "longer holds the business then, although the member keeps fits past the expiry: one P34 has not "
                f"started is cancelled, one that runs finishes and its result is only recorded ({RELEASED_LATE}); "
                "the next menu opens on time.")
    return (f"If P34 is still fitting this menu at its expiry{at}, the fit keeps running — the member keeps such "
            "fits (`hcb whoami`: keep_fits_past_expiry) — and no new menu starts while it runs; a late result comes "
            "to Execute, where you re-check every selected key and price on the live market before the cart." if keep
            else f"If P34 is still fitting this menu at its expiry{at}, its result can no longer be used (the HyperC "
                 "team is looking at this fit, so the app leaves it running)." if hold else
            f"If P34 is still fitting this menu at its expiry{at}, the app cancels the fit: its result could no longer "
            "be used, and the next menu starts on time (should P34 refuse the cancel, the app tries again every 10 "
            "minutes and the scheduled menu waits for the fit to end).")


def expired_for_fit(m: dict | None, now: float | None = None) -> bool:
    return bool(m and m.get("expires_at") and float(m["expires_at"]) <= (now or time.time())
                and _refittable(m) and not result_waits(m))


def send_by(m: dict | None) -> float | None:
    return float(m["expires_at"]) if m and m.get("expires_at") and _refittable(m) and not result_waits(m) else None


def result_waits(m: dict | None) -> dict | None:
    if not m or m.get("status") != "fitting" or not m.get("fit_id"):
        return None
    f = db.q1("SELECT id, status, handled_at FROM fits WHERE id=?", (m["fit_id"],))
    return f if f and f["status"] == "done" and not f["handled_at"] else None


def result_waits_words(b: dict, m: dict) -> str:
    from . import orchestrator
    when = ("when the robot's run ends" if orchestrator.main_active(b["id"]) else
            "when the pause ends" if (b.get("status") or "") in orchestrator.HELD else "in a moment")
    return f"P34's result for menu #{m['seq']} is in; it is handed on {when} — no new fit is sent meanwhile"


def expired_fit_words(m: dict) -> str:
    """Why no fit is sent for menu `m` (expired_for_fit) — the robot's refusal and the start of the console's line."""
    by = EXPIRES_BY.get((m.get("meta") or {}).get("expires_by"), "its validity")
    return (f"menu #{m['seq']} expired at {_utc(m['expires_at'])} ({by}) — a P34 fit sent now could no longer be "
            "used (its result would land after the expiry)")


def end_without_portfolio(m: dict, f: dict, why: str) -> bool:
    return _move(m["id"], ("ready", "fitting"), "expired",
                 note=f"ended without a portfolio — P34 fit {f['id']}: {why} before P34 served one",
                 meta={"budget_timeout": {"fit_id": f["id"], "at": time.time(), "why": why[:300]}})


UNSENT_AFTER = {"": "", "validate": " (its /validate ended after the expiry)",
                "request": " (its request waited for memory past the expiry)",
                "short": " (too little time was left before the expiry — too_late_to_send)"}


def expire_unsent(b: dict, m: dict, *, after: str = "", role: str | None = None) -> str:
    by = EXPIRES_BY.get((m.get("meta") or {}).get("expires_by"), "its validity")
    if after == "short":
        why = too_late_to_send(b, m, role=role) or "too little time was left before its expiry"
        note = (f"expires at {_utc(m['expires_at'])} ({by}) — its P34 fit was not sent: {why}; its result could not "
                "have been used")
    else:
        why = ""
        note = (f"expired at {_utc(m['expires_at'])} ({by}) — its P34 fit was not sent{UNSENT_AFTER.get(after, '')}: "
                "its result could no longer be used")
    _move(m["id"], (m["status"],), "expired", note=note,
          meta={"fit_not_sent": {"at": time.time(), "after": after, **({"why": why} if why else {})}})
    return f"menu #{m['seq']} {note}"


def unsent_words(m: dict | None) -> str | None:
    m = get(m["id"]) if m and m.get("id") else None
    if not m or m["status"] != "expired" or not (m.get("meta") or {}).get("fit_not_sent"):
        return None
    return f"Menu #{m['seq']} {m.get('note') or 'expired — its P34 fit was not sent'}"


def expire_due(now: float | None = None, dry: bool = False, business_id: str | None = None) -> list[dict]:
    from . import orchestrator
    now = now or time.time()
    only, args = ("AND business_id=? ", (business_id,)) if business_id else ("", ())
    rows = [_dec(r) for r in db.q("SELECT * FROM menus WHERE status IN ('ready','fitted','proposed') AND expires_at "
                                  f"IS NOT NULL AND expires_at<? {only}ORDER BY business_id, seq", (now, *args))]
    out = [{"business_id": m["business_id"], "id": m["id"], "seq": m["seq"], "status": m["status"],
            "expires_at": m["expires_at"], "why": f"past its expiry ({_utc(m['expires_at'])})"} for m in rows]
    late, kept, released, warm = [], [], [], []
    for m in [_dec(r) for r in db.q("SELECT * FROM menus WHERE status='fitting' AND expires_at IS NOT NULL AND "
                                    f"expires_at<? {only}ORDER BY business_id, seq", (now, *args))]:
        f, b = _live_fit(m), db.business(m["business_id"])
        if not f or not b or b["status"] == "archived":
            continue
        why = orchestrator.escalation_moot(b) if b["status"] == "escalated" else None
        if why:
            if dry:
                b = {**b, "status": "running"}
            elif orchestrator.release_escalation(b, why):
                b = db.business(m["business_id"]) or b
        row = {"business_id": m["business_id"], "id": m["id"], "seq": m["seq"], "status": m["status"],
               "expires_at": m["expires_at"]}
        team = _team_holds(b, f)
        if keeps_fit(b, m):
            fr = db.q1("SELECT id, status, submitted_at FROM fits WHERE id=?", (f["id"],)) or f
            gone = release_due(b, m, fr, now)
            if keep_mode(b, m) == "warmup" and not (gone and team):
                if gone:
                    warm.append((m, fr, b, {**row, "release": gone,
                                            "why": f"past its expiry ({_utc(m['expires_at'])}) — its warm-up fit "
                                                   f"{f['id']} ends: {gone}"}))
                else:
                    kept.append((m, f, b, {**row, "kept": True,
                                           "why": f"past its expiry ({_utc(m['expires_at'])}) while its warm-up fit "
                                                  f"{f['id']} builds P34's cache"}))
                continue
            first = keep_mode(b, m) == "first"
            if gone and (fr["status"] in ("grounding", "queued") or first) and not team:
                late.append((m, f, b, {**row, "release": gone,
                                       "why": f"past its expiry ({_utc(m['expires_at'])}) while P34 still fits it — "
                                              f"fit {f['id']}, kept "
                                              + ("until its first portfolio" if first else "but not started at P34")
                                              + f", is cancelled: {gone}"}))
                continue
            if gone:
                released.append((m, fr, b, {**row, "why": f"past its expiry ({_utc(m['expires_at'])}) — fit {f['id']} "
                                                          f"runs on at P34 but no longer holds the business: {gone}",
                                            "release": gone}))
                continue
            why = (f"past its expiry ({_utc(m['expires_at'])}) while P34 still fits it — fit {f['id']} keeps running "
                   f"(kept by {_kept_by(m)})")
            kept.append((m, f, b, {**row, "kept": True, "why": why}))
        elif cancels_at_expiry(b, m, f):
            late.append((m, f, b, {**row, "why": f"past its expiry ({_utc(m['expires_at'])}) while P34 still fits it "
                                                 f"— fit {f['id']} is cancelled"}))
        elif team:
            fr = db.q1("SELECT id, status, submitted_at FROM fits WHERE id=?", (f["id"],)) or f
            gone = release_due(b, m, fr, now)
            if gone:
                released.append((m, fr, b, {**row, "why": f"past its expiry ({_utc(m['expires_at'])}) — fit {f['id']} "
                                                          f"(the HyperC team's) runs on at P34 but no longer holds the "
                                                          f"business: {gone}", "release": gone}))
    if dry:
        return (out + [row for *_x, row in late] + [row for *_x, row in released] + [row for *_x, row in warm]
                + [row for *_x, row in kept])
    done = []
    for m, row in zip(rows, out):
        by = EXPIRES_BY.get(m["meta"].get("expires_by"), "its validity")
        if not _move(m["id"], (m["status"],), "expired", note=f"expired at {_utc(m['expires_at'])} ({by})"):
            continue
        done.append(row)
        bid = m["business_id"]
        events.emit("supervisor", f"menu #{m['seq']} expired — its prices are no longer valid", business_id=bid)
        b = db.business(bid)
        why = orchestrator.escalation_moot(b) if b and b["status"] == "escalated" else None
        if why and orchestrator.release_escalation(b, why):
            b = db.business(bid)
        if (b and b["stage"] == "fit" and b["status"] != "escalated" and operating(b) and not current(bid)
                and not _business_live_fit(bid)):
            from . import portfolio_review
            why = portfolio_review.expired_words(b, m) or f"menu #{m['seq']} expired before P34 could fit it"
            orchestrator.set_stage(bid, "monitor", why)
            orchestrator.idle(db.business(bid) or b, why)
    for m, f, b, row in late:
        if orchestrator.cancel_expired_fit(b, f, m, release=row.get("release")):
            done.append(row)
        elif row.get("release"):
            fr = db.q1("SELECT id, status, submitted_at FROM fits WHERE id=?", (f["id"],)) or f
            if fr["status"] in p34.LIVE and release_kept(b, get(m["id"]) or m, fr, row["release"], now):
                done.append(row)
    for m, f, b, row in released:
        if release_kept(b, m, f, row["release"], now):
            done.append(row)
    for m, f, b, row in warm:
        if end_kept_hold(b, get(m["id"]) or m, now):
            done.append(row)
    for m, f, b, _row in kept:
        keep_past_expiry(b, m, f, now)
    return done



def _put(path: pathlib.Path, text: str) -> None:
    """Write when the content changed, atomically: a robot may be reading the file."""
    data = text.encode()
    try:
        with path.open("rb") as fh:
            if fh.read(len(data) + 1) == data:
                return
    except OSError:
        pass
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.", suffix=".tmp")
    try:
        with os.fdopen(fd, "wb") as fh:
            fh.write(data)
        os.chmod(tmp, 0o644)
        os.replace(tmp, path)
    except BaseException:
        pathlib.Path(tmp).unlink(missing_ok=True)
        raise


def _head(path: pathlib.Path, n: int) -> str:
    """The start of a robot-written text file (a runbook may grow without bound: never read it whole)."""
    try:
        if not path.is_file():
            return ""
        with path.open("rb") as fh:
            return fh.read(n).decode("utf-8", errors="replace")
    except OSError:
        return ""


def _menu_dir(b: dict, m: dict) -> pathlib.Path:
    return pathlib.Path(b["folder"]) / m["folder"]


def write_files(b: dict) -> None:
    try:
        folder = pathlib.Path(b["folder"])
        if not folder.is_dir():
            return
        root = folder / RUNS_DIR
        root.mkdir(exist_ok=True)
        _put(root / "INSTRUCTIONS.md", _instructions_md(b))
        if not (root / "RUNBOOK.md").exists():
            _put(root / "RUNBOOK.md", RUNBOOK_TEMPLATE)
        _write_history(b)
        m = current(b["id"])
        if m:
            _write_menu_md(b, m)
    except OSError as e:
        events.emit("error", f"writing {RUNS_DIR}/ failed: {e}", business_id=b.get("id"))


def _instructions_md(b: dict) -> str:
    text = (b.get("menu_instructions") or "").strip()
    return (f"<!-- {prompts.GENERATED} from the member's menu instructions (Menus tab) — this copy is rewritten -->\n"
            "# The member's instructions for assembling a menu\n\n"
            "They win over RUNBOOK.md where the two disagree.\n\n"
            + (text if text else "(none yet — the member has not written any)") + "\n")


def _write_history(b: dict) -> None:
    try:
        folder = pathlib.Path(b["folder"])
        if folder.is_dir():
            _put(folder / RUNS_DIR / "HISTORY.md", _history_md(b))
    except OSError as e:
        events.emit("error", f"writing {RUNS_DIR}/HISTORY.md failed: {e}", business_id=b.get("id"))


def _history_md(b: dict) -> str:
    from . import attempts
    ms = [_dec(r) for r in db.q("SELECT * FROM menus WHERE business_id=? ORDER BY seq DESC LIMIT ?",
                                (b["id"], HISTORY_MENUS))]
    head = (f"<!-- {prompts.GENERATED}; rewritten by the app — keep your own notes in RUNBOOK.md or a menu's "
            "NOTES.md -->\n# The last menus of this business (newest first)\n\n"
            "Written by the app after every change of a menu. Use it to repeat what worked and to avoid what failed; "
            "the current menu's details are in its folder's MENU.md.\n")
    if not ms:
        return head + "\nNo menu yet.\n"
    ids = [m["id"] for m in ms]
    marks = ",".join("?" for _ in ids)
    by_menu: dict[str, list[str]] = {}
    for a in db.q(f"SELECT a.*, f.status fstatus, f.error_code ferror, f.canceled_by fcanceled_by, "
                  f"f.result IS NOT NULL fp34_reported FROM fit_attempts a LEFT JOIN fits f "
                  f"ON f.id=a.fit_id WHERE a.menu_id IN ({marks}) ORDER BY a.seq DESC", ids):
        by_menu.setdefault(a["menu_id"], []).append(attempts.short_line(a))
    trades = {t["id"]: t for t in db.q(f"SELECT id, status FROM trades WHERE menu_id IN ({marks})", ids)}
    out = [head]
    for m in ms:
        c = m["counts"]
        lines = [f"\n## {_label(m)}{' (current)' if m['status'] in OPEN else ''} — {m['trigger_label']}",
                 f"- Opened {_utc(m['created_at'])}" + (f" · ready {_utc(m['ready_at'])}" if m["ready_at"] else "")
                 + (f" · closed {_utc(m['closed_at'])}" if m["closed_at"] else "") + f" · folder `{m['folder']}/`"]
        if c.get("at"):
            lines.append(f"- {_n(c.get('keys'))} offers, {_n(c.get('rows'))} rows; {_n(c.get('excluded_keys') or 0)} "
                         "held items left out of the cart")
        if m["steps_back"]:
            steps = "; ".join(s.get("why", "") for s in (m["meta"].get("steps") or [])[-3:])
            lines.append(f"- Stepped back {m['steps_back']}×" + (f": {steps}" if steps else ""))
        if by_menu.get(m["id"]):
            lines.append("- Fit attempts: " + "; ".join(by_menu[m["id"]][:5]))
        if m["trade_id"] and m["trade_id"] in trades:
            lines.append(f"- Portfolio #{m['trade_id']} — {trades[m['trade_id']]['status']}")
        if m["error"]:
            lines.append(f"- Error: {m['error'][:500]}")
        if m["note"]:
            lines.append(f"- Note: {m['note'][:500]}")
        out.append("\n".join(lines) + "\n")
    return "".join(out)


def _write_menu_md(b: dict, m: dict) -> None:
    try:
        folder = pathlib.Path(b["folder"])
        if folder.is_dir() and m.get("folder"):
            _put(_menu_dir(b, m) / "MENU.md", _menu_md(m))
    except OSError as e:
        events.emit("error", f"writing {m.get('folder')}/MENU.md failed: {e}", business_id=b.get("id"))


def _menu_md(m: dict) -> str:
    c, valid = m["counts"], _passed_at(m)
    ph_lines = []
    for k in ("build", *PHASES):
        seg = m["phases"].get(k)
        if isinstance(seg, dict) and seg.get("started_at"):
            end = seg.get("ended_at")
            ph_lines.append(f"- {STEP_TITLES.get(k, k)}: {_utc(seg['started_at'])}"
                            + (f" → {_utc(end)} ({_dur(end - seg['started_at'])})" if end else
                               f" → passed {_utc(valid)}" if valid and k == "validate" else " → running")
                            + (f", {_n(seg['rows'])} rows" if seg.get("rows") is not None else "")
                            + (f" — {seg['note']}" if seg.get("note") else ""))
    instr = (m.get("instructions") or "").strip()
    return (f"<!-- {prompts.GENERATED}; rewritten by the app — keep your notes in NOTES.md in this folder -->\n"
            f"# {_label(m)}\n\n"
            f"- Opened {_utc(m['created_at'])} — {m['trigger_label']}\n"
            f"- Status: {m['status']}" + (f" (phase {m['phase']})" if m["status"] == "assembling" else "")
            + (f" · stepped back {m['steps_back']}×" if m["steps_back"] else "") + "\n"
            + (f"- Valid until {_utc(m['expires_at'])}\n" if m["expires_at"] else "")
            + (f"- {_n(c.get('keys'))} offers, {_n(c.get('rows'))} rows; {_n(c.get('excluded_keys') or 0)} held items "
               "left out of the cart\n" if c.get("at") else "")
            + (f"- Error: {m['error']}\n" if m["error"] else "") + (f"- Note: {m['note']}\n" if m["note"] else "")
            + "\n## How to assemble it\n"
            "1. Follow `../RUNBOOK.md` (yours — keep it current) and `../INSTRUCTIONS.md` (the member's — they win).\n"
            "2. Rebuild data/current_menu.* from fresh data. `hcb menu phase match|assemble --rows N` as you go "
            "(optional).\n"
            "3. Keep items we already hold IN the menu (POSITIONS.md); they are left out of the cart, not the menu.\n"
            "4. `hcb p34 validate` until ok (exit 75: it waited for memory on the shared host — temporary, not a "
            "P34 outage: run it again, never fail the menu over it); read FIT_ATTEMPTS.md and choose the fit: "
            "`hcb menu ready --model M --why W`; then `hcb done`.\n"
            "5. Dead ends stay local: `hcb menu fail --reason …` when it cannot be assembled this time; "
            "`hcb menu reassemble --reason …` to step back after a fit; `hcb menu no-trade --reason …` when "
            "nothing is worth proposing.\n"
            + ("\n## Phases\n" + "\n".join(ph_lines) + "\n" if ph_lines else "")
            + "\n## The member's instructions when it opened\n\n"
            + (instr if instr else "(none)") + "\n")



def _n(v: Any) -> str:
    if v is None:
        return "?"
    try:
        f = float(v)
    except (TypeError, ValueError):
        return str(v)
    return f"{int(f):,}" if f == int(f) else f"{f:,.2f}"


def _dur(s: float | None) -> str:
    s = max(0.0, float(s or 0))
    if s < 90:
        return f"{int(round(s))} s"
    if s < 5400:
        return f"{int(round(s / 60))} min"
    if s < 2 * 86400:
        return f"{s / 3600:.1f}".rstrip("0").rstrip(".") + " h"
    return f"{int(round(s / 86400))} days"


def _utc(ts: float | None) -> str:
    return time.strftime("%Y-%m-%d %H:%M UTC", time.gmtime(float(ts))) if ts else "?"


def _when(ts: float, tz: str) -> str:
    try:
        z = ZoneInfo(tz or "UTC")
    except Exception:
        z = ZoneInfo("UTC")
    return dt.datetime.fromtimestamp(float(ts), z).strftime("%a %H:%M %Z")


def _tz(b: dict | None) -> str:
    """The schedule's timezone (absolute times are shown in it), else UTC."""
    if not b:
        return "UTC"
    try:
        from . import schedule
        doc, _src = schedule.effective(b)
        name = (doc.get("timezone") or "UTC") if isinstance(doc, dict) else "UTC"
        ZoneInfo(name)
        return name
    except Exception:
        return "UTC"



NO_ID = "—"
ID_WORDS = {"session": "P34 session",
            "session_tip": "P34's session id of this fit — click to copy it (the full id is in its details)",
            "copy_tip": "Copy this id", "open_run": "Open run",
            "open_run_tip": "Open this robot run's thinking in the console",
            "copy_all": "Copy all", "copy_all_tip": "Copy every id and time (in UTC) — for support, an escalation or "
                                                    "P34's and the machine's logs"}


def _stamp(ts: float, tz: str) -> str:
    try:
        z = ZoneInfo(tz or "UTC")
    except Exception:
        z = ZoneInfo("UTC")
    return dt.datetime.fromtimestamp(float(ts), z).strftime("%Y-%m-%d %H:%M %Z")


def ids_view(rows: list[tuple], tz: str, head: str) -> tuple[list[dict], str]:
    out, lines = [], [head]
    for key, label, value, kind, *opt in rows:
        if value is None or value == "":
            if opt and opt[0]:
                continue
            shown = utc = NO_ID
        elif kind == "time":
            try:
                shown = _stamp(float(value), tz)
                utc = time.strftime("%Y-%m-%d %H:%M:%S UTC", time.gmtime(float(value)))
            except (TypeError, ValueError, OverflowError, OSError):
                shown = utc = NO_ID
        else:
            shown = utc = str(value)
        has = shown != NO_ID
        out.append({"key": key, "label": label, "value": shown, "copy": has and kind in ("id", "run"),
                    "run": has and kind == "run"})
        lines.append(f"{label}: {utc}")
    return out, "\n".join(lines)


def _ids(m: dict, b: dict, tz: str, attempts_: list[dict]) -> tuple[list[dict], str]:
    """A menu's ids (detail; the card shows its times already): the menu, its working folder, the run that assembled it, its data version, the fit whose result it used and the run that failed it."""
    meta = m.get("meta") or {}
    rows = [("menu", "Menu", m["id"], "id"), ("folder", "Working folder", m.get("folder"), "id"),
            ("run", "Assembled by run", m.get("run_id"), "run"),
            ("data_version", "Data version", f"v{m['data_version']}" if m.get("data_version") is not None else None,
             "text"),
            ("fit", "Fit used", m.get("fit_id"), "id", True),
            ("failed_run", "Failed by run", meta.get("failed_run"), "run", True)]
    out, text = ids_view(rows, tz, f"Menu #{m['seq']} · {b.get('name') or ''} · business {m['business_id']}")
    _, times = ids_view([("created", "Started", m.get("created_at"), "time"),
                         ("ready", "Ready", m.get("ready_at"), "time", True),
                         ("closed", "Closed", m.get("closed_at"), "time", True)], tz, "")
    sessions = [f"  attempt #{a['seq']}: {a['fit_id'] or NO_ID}" for a in attempts_]
    return out, text + times + ("\nFit attempts (P34 sessions):\n" + "\n".join(sessions) if sessions else "")


def assembly_hold(m: dict, b: dict | None) -> str | None:
    if not b or m.get("status") != "assembling":
        return None
    from . import flags, orchestrator
    st = b.get("status") or ""
    if st != "running":
        return orchestrator.status_refusal(b)
    if b.get("started") and not flags.run_on(b):
        return "RUN is off"
    return None


def _passed_at(m: dict) -> float | None:
    """When the last validate of assembling menu `m` passed — None while it is not at that step, or the last one was refused."""
    if m.get("status") != "assembling" or m.get("phase") != "validate":
        return None
    seg = _dec(m)["phases"].get("validate")
    return float(seg["last_at"]) if isinstance(seg, dict) and seg.get("last_ok") and seg.get("last_at") else None


def _passed_text(at: float) -> str:
    t = time.gmtime(at)
    return "passed " + time.strftime("at %H:%M UTC" if t[:3] == time.gmtime()[:3] else "on %b %-d at %H:%M UTC", t)


def _label(m: dict, hold: str | None = None) -> str:
    st = m["status"]
    word = ("on hold" if hold else "validated" if _passed_at(m) else
            PHASE_WORDS.get(m.get("phase") or "fetch", "assembling")) if st == "assembling" \
        else STATUS_WORDS.get(st, st)
    return f"Menu #{m['seq']} · {word}"


def _counts_text(c: dict) -> str:
    parts = []
    if c.get("keys") is not None:
        parts.append(f"{_n(c['keys'])} offers")
    elif c.get("rows") is not None:
        parts.append(f"{_n(c['rows'])} rows")
    if c.get("excluded_keys"):
        parts.append(f"{_n(c['excluded_keys'])} held left out")
    return f" ({', '.join(parts)})" if parts else ""


def _text(m: dict, hold: str | None = None) -> str:
    st, c = m["status"], m["counts"]
    if st == "assembling" and hold:
        return f"On hold at “{PHASE_TEXT.get(m.get('phase') or 'fetch', 'building the menu')}” — {hold}"
    if st == "assembling":
        at = _passed_at(m)
        t = "Being assembled: " + (f"P34's check {_passed_text(at)}, waiting for the robot to finish" if at else
                                   PHASE_TEXT.get(m.get("phase") or "fetch", "building the menu"))
        return t + (f" · stepped back {m['steps_back']}× ({m['note'][:120]})" if m["steps_back"] and m["note"] else "")
    if st == "failed":
        return f"Failed: {m['error'] or 'no reason given'}"
    if st == "no_trade" and (m.get("meta") or {}).get("no_fit"):
        return f"No trade, no P34 fit: {m['note'] or 'no fit was worth sending'}"
    if st == "no_trade":
        return f"No trade: {m['note'] or 'nothing worth proposing'}"
    if st == "superseded":
        return f"Replaced: {m['note'] or 'a newer menu started'}"
    if st == "expired":
        return f"Expired — {m['note']}" if m["note"] else "Expired before it could be used"
    base = (f"Assembled in {_dur(m['ready_at'] - m['created_at'])}" if m["ready_at"] else "Assembled") + _counts_text(c)
    late = (m.get("meta") or {}).get("late_fit")
    if isinstance(late, dict) and late.get("fit_id") == m.get("fit_id") and st in ("fitted", "proposed", "executed"):
        base += (f" · P34's result landed after the first expiry ({_utc(late.get('old_expires_at'))}) — the fit was "
                 "kept")
    if st in ("proposed", "executed") and m["trade_id"]:
        return base + f" · portfolio #{m['trade_id']} " + ("proposed" if st == "proposed" else "placed")
    return base


def _expires_label(m: dict, tz: str) -> str:
    if not m["expires_at"] or (m["status"] in CLOSED and m["status"] != "expired"):
        return ""
    past = m["status"] == "expired" or m["expires_at"] < time.time()
    kept = past and m["status"] == "fitting" and kept_live(None, m)
    refused = past and m["status"] == "fitting" and not kept and \
        ((m.get("meta") or {}).get("cancel_refused") or {}).get("fit_id") == m.get("fit_id") and \
        cancels_at_expiry(db.business(m["business_id"]), m, {"id": m.get("fit_id") or ""})
    from . import warmup
    return ("expired " if past else "expires ") + _when(m["expires_at"], tz) + (
        " — its warm-up fit keeps building P34's cache; a fresh menu is assembled on it" if kept
        and warmup.is_warmup(m) else
        f" — its P34 fit keeps running ({_kept_by(m)})" if kept else
        " — P34 refused to cancel its fit; the app tries again every 10 minutes" if refused else "")


def view(m: dict, *, tz: str | None = None, questions: int | None = None, b: dict | None = None) -> dict:
    m = _dec(m)
    if b is None and (tz is None or m["status"] == "assembling"):
        b = db.business(m["business_id"])
    if tz is None:
        tz = _tz(b)
    if questions is None:
        questions = db.q1("SELECT COUNT(*) n FROM tasks WHERE business_id=? AND ref=? AND list='question' "
                          "AND status='open'", (m["business_id"], f"menu:{m['id']}"))["n"]
    c = m["counts"]
    hold = assembly_hold(m, b)
    return {"id": m["id"], "seq": m["seq"], "status": m["status"], "open": m["status"] in OPEN, "phase": m["phase"],
            "label": _label(m, hold), "text": _text(m, hold),
            "state": "waiting" if hold else STATES.get(m["status"], "idle"),
            "trigger_label": m["trigger_label"], "created_at": m["created_at"], "ready_at": m["ready_at"],
            "closed_at": m["closed_at"], "expires_at": m["expires_at"], "expires_label": _expires_label(m, tz),
            "counts": {"rows": c.get("rows"), "keys": c.get("keys"), "excluded_keys": c.get("excluded_keys"),
                       "excluded_rows": c.get("excluded_rows")},
            "steps_back": m["steps_back"], "error": m["error"], "note": m["note"], "fit_id": m["fit_id"],
            "trade_id": m["trade_id"], "questions_open": int(questions or 0)}


def _est_label(sec: float | None, est: dict | None, *, active: bool = False) -> str:
    e = (est or {}).get("seconds")
    word = "usually" if (est or {}).get("source") == "measured" else "planned"
    if sec is None:
        return f"{word} {_dur(e)}" if e else ""
    return _dur(sec) + (" so far" if active else "") + (f" ({word} {_dur(e)})" if e else "")


def _build_estimate(est: dict) -> dict | None:
    if isinstance(est.get("build"), dict):
        return est["build"]
    parts = [est.get(k) for k in ROBOT_PHASES if isinstance(est.get(k), dict) and est[k].get("seconds")]
    if not parts:
        return None
    srcs = {p.get("source") for p in parts}
    return {"seconds": sum(float(p["seconds"]) for p in parts),
            "source": "measured" if srcs == {"measured"} else "schedule"}


def _steps(b: dict, m: dict) -> list[dict]:
    try:
        from . import schedule
        est = schedule.estimates(b) or {}
    except Exception:
        est = {}
    est = est if isinstance(est, dict) else {}
    now = time.time()
    ph, st, valid = m["phases"], m["status"], _passed_at(m)
    unstamped = not any(isinstance(s, dict) and s.get("by") == "robot" for s in ph.values())
    if "build" in ph or (m["ready_at"] and unstamped):
        ids = ["build", *[k for k in ROBOT_PHASES if isinstance(ph.get(k), dict)], "validate"]
    else:
        ids = list(PHASES)
    out = []
    for k in ids:
        seg = ph.get(k) if isinstance(ph.get(k), dict) else {}
        start, end = seg.get("started_at"), seg.get("ended_at")
        e = _build_estimate(est) if k == "build" else est.get(k)
        e = e if isinstance(e, dict) else None
        passed = ""
        if start and end:
            state, sec = "done", end - start
        elif k == "validate" and start and valid:
            state, end, sec = "done", valid, None
            passed = _passed_text(valid) + ("" if assembly_hold(m, b) else ", waiting for the robot to finish")
        elif start and st == "assembling" and m["phase"] == k:
            state, sec = "active", now - start
        elif start:
            state = "failed" if st == "failed" else "stopped" if st == "assembling" else "done"
            end = end or m["ready_at"] or m["closed_at"]
            sec = (end - start) if end else None
        else:
            state, sec = ("todo" if st == "assembling" else "skipped"), None
        label = passed or (state if state in ("failed", "skipped") else
                           _est_label(sec, e, active=state == "active"))
        out.append({"id": k, "title": STEP_TITLES[k], "state": state, "started_at": start, "ended_at": end,
                    "seconds": round(sec) if sec is not None else None, "estimate_s": (e or {}).get("seconds"),
                    "estimate_source": (e or {}).get("source"), "label": label})
    e = est.get("fit") if isinstance(est.get("fit"), dict) else None
    f = db.q1("SELECT id, status, submitted_at, updated_at, changed_at, error_code FROM fits WHERE id=?",
              (m["fit_id"],)) if m["fit_id"] else None
    if f:
        live = f["status"] in p34.LIVE
        end = None if live else (f.get("changed_at") or f.get("updated_at"))
        sec = (now if live else end) - f["submitted_at"]
        state = "active" if live else "done" if f["status"] == "done" else "failed"
        label = _est_label(sec, e, active=live) if state != "failed" else \
            "failed" + (f" ({f['error_code']})" if f.get("error_code") else "")
        out.append({"id": "fit", "title": STEP_TITLES["fit"], "state": state, "started_at": f["submitted_at"],
                    "ended_at": end, "seconds": round(sec), "estimate_s": (e or {}).get("seconds"),
                    "estimate_source": (e or {}).get("source"), "label": label})
    else:
        out.append({"id": "fit", "title": STEP_TITLES["fit"], "state": "todo" if st in OPEN else "skipped",
                    "started_at": None, "ended_at": None, "seconds": None, "estimate_s": (e or {}).get("seconds"),
                    "estimate_source": (e or {}).get("source"),
                    "label": _est_label(None, e) if st in OPEN else "skipped"})
    t = db.q1("SELECT id, status, created_at, committed_at FROM trades WHERE id=?", (m["trade_id"],)) \
        if m["trade_id"] else None
    if t:
        placed = t["status"] in PLACED
        waiting = t["status"] in ("proposed", "cart_ready")
        out.append({"id": "portfolio", "title": STEP_TITLES["portfolio"],
                    "state": "done" if placed else "active" if waiting else "skipped",
                    "started_at": t["created_at"], "ended_at": t["committed_at"],
                    "seconds": round(t["committed_at"] - t["created_at"]) if t["committed_at"] else None,
                    "estimate_s": None, "estimate_source": None,
                    "label": f"Portfolio #{t['id']} · " + ("placed" if placed else "waiting for you to place it"
                                                           if waiting else t["status"])})
    else:
        out.append({"id": "portfolio", "title": STEP_TITLES["portfolio"],
                    "state": "todo" if st in OPEN else "skipped", "started_at": None, "ended_at": None,
                    "seconds": None, "estimate_s": None, "estimate_source": None,
                    "label": "" if st in OPEN else ("no trade" if st == "no_trade" else "skipped")})
    return out


def _held(b: dict, m: dict) -> dict:
    """The holds right now."""
    try:
        from . import ledger
        return {str(k): h for k, h in (ledger.held(b) or {}).items()}
    except Exception:
        return {str(e.get("key")): e for e in m["excluded"] if isinstance(e, dict)}


def _excluded_now(m: dict, held: dict) -> list[dict]:
    out = []
    for e in m["excluded"]:
        if not isinstance(e, dict):
            continue
        k = str(e.get("key"))
        if k not in held:
            continue
        row = _hold_row(k, {**e, **(held.get(k) or {})})
        row["release_confirm"] = (f"Release “{k[:40]}{'…' if len(k) > 40 else ''}”? Only when you no longer hold it "
                                  "— the robot may put it in the next cart.")
        out.append(row)
    return out


def _excluded_label(m: dict, n: int) -> str:
    if not m["counts"].get("at"):
        return ("Checking which items you already hold…" if m["ready_at"] else
                "Held items are checked when the menu is ready.")
    if n:
        return f"{n} item{'s' if n != 1 else ''} left out of the cart — you already hold {'them' if n != 1 else 'it'}"
    return "Nothing left out of the cart — you hold none of this menu's items"


def _questions(m: dict, b: dict | None = None) -> list[dict]:
    """The menu's questions, open ones first — each with where it comes from and what it holds up (task_views)."""
    from . import task_views
    rows = db.q("SELECT * FROM tasks WHERE business_id=? AND ref=? AND list='question' ORDER BY CASE status WHEN "
                "'open' THEN 0 ELSE 1 END, created_at DESC LIMIT 20", (m["business_id"], f"menu:{m['id']}"))
    return task_views.decorate(rows, businesses={b["id"]: b} if b and b.get("name") else None)


def _safe_dir(b: dict, m: dict) -> pathlib.Path | None:
    if not b.get("folder") or not m.get("folder"):
        return None
    try:
        root = pathlib.Path(b["folder"]).resolve()
        d = _menu_dir(b, m).resolve()
        d.relative_to(root)
    except (OSError, ValueError, RuntimeError):
        return None
    return d if d.is_dir() else None


def _files(b: dict, m: dict) -> list[dict]:
    """The robot's working folder of the menu: its regular files (stat only, no reading)."""
    try:
        d = _safe_dir(b, m)
        if d is None:
            return []
        out = []
        for p in sorted(d.iterdir(), key=lambda q: q.name)[:200]:
            if p.is_file() and not p.is_symlink() and not p.name.startswith("."):
                st = p.stat()
                out.append({"name": p.name, "bytes": st.st_size, "modified": st.st_mtime})
        return out
    except OSError:
        return []


def _selection_view(m: dict, held: dict) -> dict | None:
    """The latest done attempt of the menu: its selected rows with the held ones flagged, and what is left for the cart."""
    from . import attempts
    a = db.q1("SELECT a.id, a.fit_id FROM fit_attempts a JOIN fits f ON f.id=a.fit_id WHERE a.menu_id=? AND "
              "f.status='done' ORDER BY a.seq DESC LIMIT 1", (m["id"],))
    sel = attempts._selection(a["fit_id"]) if a else None
    if not sel:
        return None
    cart = attempts.in_cart(sel, held)
    rows = []
    for r in sel["rows"][:500]:
        h = held.get(str(r["key"]))
        rows.append({"key": r["key"], "qty": r.get("qty"), "profit": r.get("profit"), "held": bool(h),
                     "held_label": ((h or {}).get("label") or "Held") if h else ""})
    return {"attempt_id": a["id"], "n_rows": sel["n_rows"], "n_selected": sel["n_selected"],
            "predicted_profit_sum": sel["predicted_profit_sum"], "in_cart": cart, "rows": rows,
            "prediction_notice": predictions.safe_notice(a["fit_id"])}


def _refittable(m: dict) -> bool:
    return m["status"] in ("ready", "fitted") or (m["status"] == "fitting" and not _live_fit(m))


def _actions(m: dict) -> list[dict]:
    from . import cleanup, orchestrator, safety
    cur = current(m["business_id"])
    if not cur or cur["id"] != m["id"]:
        return []
    out = []
    live = _business_live_fit(m["business_id"])
    busy = orchestrator.main_active(m["business_id"])
    if m["status"] in ("ready", "fitting", "fitted", "proposed"):
        cap = int(cleanup.setting("menu_steps_back_max"))
        refusal = (f"fit {live['id']} is still running — wait for it or cancel it" if live else
                   "a robot run is active — wait for it to end (or stop it), then step back" if busy else
                   f"menu #{m['seq']} was already stepped back {m['steps_back']} times (the limit is {cap}, in "
                   "Settings) — assemble a new menu instead" if int(m["steps_back"] or 0) >= cap else None)
        out.append({"op": "reassemble", "label": "Step back: re-assemble this menu",
                    "tip": "The robot rebuilds this menu from fresh data; the fit attempts so far stay recorded.",
                    "confirm": f"Step back menu #{m['seq']}? A robot run starts now and re-assembles it.",
                    "refusal": refusal})
    if _refittable(m):
        refusal = (f"fit {live['id']} is still running — wait for it or cancel it" if live else
                   "a robot run is active — wait for it to end, then fit again" if busy else None)
        from . import risk
        out.append({"op": "fit", "label": "Fit this menu again",
                    "confidence": risk.confidence_view(db.business(m["business_id"]) or {})["cc"],
                    "tip": "Another P34 fit of this menu, with your chosen model and the active Risk setting.",
                    "confirm": safety.fit_again_confirm(safety.cache_offered(m["business_id"])),
                    "refusal": refusal})
    own = _live_fit(m) if m["status"] == "fitting" else None
    from . import warmup
    if own and not warmup.is_warmup(m, own["id"]):
        out.extend(_keep_actions(db.business(m["business_id"]) or {}, m, own))
    return out


def _keep_actions(b: dict, m: dict, f: dict) -> list[dict]:
    mode = keep_mode(b, m)
    first = _keep_action(b, m, f)
    when = f" ({_when(m['expires_at'], _tz(b))})" if m["expires_at"] else ""
    if mode == "first":
        other = {"op": "keep_fit", "keep": "full", "label": "Keep it until P34 has nothing more to add",
                 "refusal": None,
                 "tip": (f"Fit {f['id']} keeps calculating past menu #{m['seq']}'s expiry{when} until P34 has nothing "
                         "more to add — each further update is charged — only for this menu."),
                 "confirm": (f"Keep fit {f['id']} calculating past menu #{m['seq']}'s expiry{when} until P34 has "
                             "nothing more to add? Each further update is charged; no new menu starts while it holds "
                             "the business.")}
    else:
        other = {"op": "keep_fit", "keep": "first", "label": "Keep it until its first portfolio", "refusal": None,
                 "tip": (f"If fit {f['id']} has no portfolio yet at menu #{m['seq']}'s expiry{when}, it keeps running "
                         "until its first one — 10 minutes past the expiry at most — only for this menu."),
                 "confirm": (f"Keep fit {f['id']} past menu #{m['seq']}'s expiry{when} until its first portfolio? It is "
                             "cancelled anyway when none came 10 minutes after the expiry.")}
    return [first, other]


def _keep_action(b: dict, m: dict, f: dict) -> dict:
    """The member's choice for this menu's running fit at its expiry (POST /api/menus/{mid}/keep-fit): the opposite of what happens now."""
    past = bool(m["expires_at"] and m["expires_at"] < time.time())
    when = f" ({_when(m['expires_at'], _tz(b))})" if m["expires_at"] else ""
    if keeps_fit(b, m):
        hold = _team_holds(b, f)
        tip = (f"The menu has expired, but {TEAM_HOLD}" if past and hold else
               "The app cancels this fit at its next clean-up (within 10 minutes): the menu has expired" if past else
               f"If P34 is still fitting this menu at its expiry{when}, its result can no longer be used — but "
               f"{TEAM_HOLD}" if hold else
               f"If P34 is still fitting this menu at its expiry{when}, the app cancels the fit and the next menu "
               "starts on time")
        return {"op": "keep_fit", "keep": False, "label": "Cancel it at expiry as usual", "refusal": None,
                "tip": tip + " — only for this menu.",
                "confirm": (f"Stop keeping fit {f['id']}? Menu #{m['seq']} has expired, but {TEAM_HOLD}."
                            if past and hold else
                            f"Stop keeping fit {f['id']}? Menu #{m['seq']} has expired: the app cancels the fit within "
                            "10 minutes and a new menu can start." if past else
                            f"Cancel fit {f['id']} if it is still running at menu #{m['seq']}'s expiry{when}?"
                            + (f" Not while {TEAM_LOOKS}." if hold else ""))}
    return {"op": "keep_fit", "keep": True, "label": "Keep this fit running", "refusal": None,
            "tip": (f"Fit {f['id']} keeps running past menu #{m['seq']}'s expiry{when}: no new menu starts while it "
                    "runs (a scheduled menu that comes due waits for it and starts once it ends), and its result is "
                    "used after the robot re-checks it on the live market — only for this menu."),
            "confirm": (f"Keep fit {f['id']} running past menu #{m['seq']}'s expiry{when}? No new menu starts while "
                        "it runs (a scheduled menu that comes due waits for it and starts once it ends, unless the "
                        "next one is due or too near by then); you can still cancel "
                        "it in the P34 fit panel.")}


def detail(m: dict) -> dict:
    from . import attempts
    m = _dec(m)
    b = db.business(m["business_id"]) or {"id": m["business_id"], "folder": "", "meta": {}, "stage": ""}
    tz = _tz(b)
    v = view(m, tz=tz, b=b)
    held = _held(b, m)
    excluded = _excluded_now(m, held)
    rows = db.q("SELECT * FROM fit_attempts WHERE menu_id=? ORDER BY seq DESC LIMIT 50", (m["id"],))
    active, _old = attempts.split(m["business_id"])
    att = attempts.views(rows, held=held, active_ids={a["id"] for a in active}, tz=tz)
    id_list, copy_text = _ids(m, b, tz, att)
    portfolio = None
    if m["trade_id"]:
        try:
            from . import portfolio as pf
            r = pf.ref(m["trade_id"])
        except Exception:
            r = None
        if not r:
            t = db.q1("SELECT id, status FROM trades WHERE id=?", (m["trade_id"],))
            r = {"id": t["id"], "label": f"Portfolio #{t['id']}", "status": t["status"]} if t else None
        portfolio = {"id": r["id"], "label": r.get("label") or f"Portfolio #{r['id']}", "status": r.get("status")} \
            if r else None
    from . import business_repair
    for attempt in att:
        business_repair.historical(m["business_id"], attempt)
    return {**v, "submission_events": business_repair.for_menu(m), "steps": _steps(b, m), "excluded": excluded, "excluded_label": _excluded_label(m, len(excluded)),
            "attempts": att,
            "attempts_label": attempts.window_label(active) if rows else "No fit attempts on this menu yet.",
            "selection": _selection_view(m, held), "portfolio": portfolio, "questions": _questions(m, b),
            "files": _files(b, m), "actions": _actions(m), "ids": id_list, "copy_text": copy_text,
            "id_words": ID_WORDS, "empty": None}


SETUP_STAGES = ("define", "discover", "collect")


def _new_refusal(b: dict) -> str | None:
    from . import orchestrator
    if b.get("stage") in SETUP_STAGES:
        return (f"the business is at “{prompts.STAGE_TITLES.get(b['stage'], b['stage'])}” — the first menu is "
                "assembled once data collection is done")
    try:
        return orchestrator.cycle_refusal(b)
    except Exception as e:
        return str(e) or "a new menu cannot start now"


def _retry_s(b: dict, refusal: str | None) -> int | None:
    """A refusal that ends by itself within seconds (the supervisor deciding on the last run, a run that just ended): when the page should ask again — nothing is signalled when it ends."""
    from . import orchestrator
    try:
        return orchestrator.cycle_retry_s(b, refusal) if refusal else None
    except Exception:
        return None


OLDER_MENUS = {"label": "Show older menus", "tip": "The {n} menus before these, newest first"}


def listing(b: dict, limit: int = 30, offset: int = 0) -> dict:
    bid = b["id"]
    limit = max(1, min(int(limit or 30), 200))
    offset = max(0, int(offset or 0))
    tz = _tz(b)
    qs = {r["ref"]: r["n"] for r in db.q("SELECT ref, COUNT(*) n FROM tasks WHERE business_id=? AND list='question' "
                                         "AND status='open' AND ref LIKE 'menu:%' GROUP BY ref", (bid,))}
    ms = [_dec(r) for r in db.q("SELECT * FROM menus WHERE business_id=? ORDER BY seq DESC LIMIT ? OFFSET ?",
                                (bid, limit, offset))]
    views = [view(m, tz=tz, questions=qs.get(f"menu:{m['id']}", 0), b=b) for m in ms]
    cur = next((v for v in views if v["open"]), None)
    if cur is None and offset:
        om = current(bid)
        cur = view(om, tz=tz, questions=qs.get(f"menu:{om['id']}", 0), b=b) if om else None
    rb = pathlib.Path(b["folder"]) / RUNS_DIR / "RUNBOOK.md"
    rb_text = _head(rb, RUNBOOK_SHOWN)
    total = db.q1("SELECT COUNT(*) n FROM menus WHERE business_id=?", (bid,))["n"]
    refusal = _new_refusal(b)
    so_far = f"{total} menu{'s' if total != 1 else ''} so far"
    label = f"{cur['label']} · {so_far}" if cur else f"No menu open · {so_far}" if total else "No menus yet"
    empty = None if total else {
        "label": "No menus yet",
        "text": "A new menu is assembled at the next scheduled run — or press “Assemble a new menu now”."
        if operating(b) else
        "The first menu is assembled when the business reaches “First menu”, after data collection; once it "
        "operates, a new menu is assembled at every scheduled run."}
    more = max(0, total - offset - len(views))
    older = {"offset": offset + len(views), "label": OLDER_MENUS["label"],
             "tip": OLDER_MENUS["tip"].format(n=f"{min(more, limit):,}")} if more else None
    from . import history_menus, menu_items
    return {"current": cur, "menus": views, "total": total, "offset": offset, "older": older,
            "views": history_menus.views(),
            "items": {k: menu_items.WORDS[w] for k, w in (("label", "label"), ("tip", "tip"),
                                                          ("summary", "summary_closed"))},
            "instructions": b.get("menu_instructions") or "",
            "runbook": {"exists": rb.is_file(), "text": rb_text}, "label": label, "empty": empty,
            "fit_past_expiry": keep_fit_view(b),
            "actions": [{"op": "new", "label": "Assemble a new menu now",
                         "tip": "A robot run assembles a fresh menu now, outside the schedule (an open menu is "
                                "replaced).", "refusal": refusal, "retry_s": _retry_s(b, refusal)}]}


def lane(b: dict) -> dict:
    """This object's lane on the workflow map (SQL only, at most 2 queries: the newest menu with the count, and whether setup is done)."""
    base = {"id": "menus", "title": "Menu", "tab": "menus", "numbers": []}
    m = _dec(db.q1("SELECT m.*, (SELECT COUNT(*) FROM menus WHERE business_id=?) n_menus FROM menus m "
                   "WHERE m.business_id=? ORDER BY m.seq DESC LIMIT 1", (b["id"], b["id"])))
    if not operating(b):
        return {**base, "state": "off", "label": "starts after setup",
                "text": f"First menu: {_label(m, assembly_hold(m, b))}" if m else
                "The first menu is assembled after data collection."}
    if not m:
        return {**base, "state": "idle", "label": "No menu yet", "text": "The next scheduled run assembles one."}
    nums = [{"label": "menus", "value": f"{m['n_menus']:,}"}]
    if m["status"] in OPEN:
        ex = m["counts"].get("excluded_keys")
        if ex:
            nums.append({"label": "held left out", "value": f"{ex:,}"})
        hold = assembly_hold(m, b)
        return {**base, "state": "waiting" if hold else STATES.get(m["status"], "working"),
                "label": _label(m, hold), "text": _text(m, hold), "numbers": nums}
    skip = skip_view(b)
    if skip:
        held = skip["kind"] == "no_data"
        return {**base, "state": "idle" if held else "attention", "label": "One menu a day" if held else
                "Menus skipped", "text": skip["line"][:300], "numbers": nums}
    return {**base, "state": "attention" if m["status"] == "failed" else "idle", "label": _label(m),
            "text": "Waiting for the next menu — " + _text(m)[:160], "numbers": nums}



def _biz(bid: str) -> dict:
    b = db.business(bid)
    if not b:
        raise HTTPException(404, "unknown business")
    return b


def _menu(mid: str) -> tuple[dict, dict]:
    m = get(mid)
    if not m:
        raise HTTPException(404, "unknown menu")
    return m, _biz(m["business_id"])


def _body(body: Any, allowed: set[str]) -> tuple[dict, list[str]]:
    if body is None:
        return {}, []
    if not isinstance(body, dict):
        return {}, ["the body must be a JSON object"]
    return body, [f"unknown field {k!r} (allowed: {', '.join(sorted(allowed))})" for k in body if k not in allowed]


def _limit(v: Any, default: int, most: int = 200) -> int:
    try:
        return max(1, min(int(float(v)), most))
    except (TypeError, ValueError, OverflowError):
        return default


@router.get("/api/businesses/{bid}/menus")
def menus_list(bid: str, limit: str = "30", offset: str = "0"):
    try:
        off = max(0, int(float(offset)))
    except (TypeError, ValueError, OverflowError):
        off = 0
    return listing(_biz(bid), _limit(limit, 30), off)


@router.get("/api/menus/{mid}")
def menu_detail(mid: str):
    m, _b = _menu(mid)
    return detail(m)


@router.get("/api/menus/{mid}/file")
def menu_file(mid: str, name: str = ""):
    m, b = _menu(mid)
    errs = []
    if not name:
        errs.append("name: the file's name, e.g. NOTES.md")
    elif "/" in name or "\\" in name or ".." in name or name.startswith(".") or "\x00" in name:
        errs.append("name: a file of this menu's folder (no /, no ..)")
    if errs:
        raise HTTPException(422, {"errors": errs})
    files = {f["name"]: f for f in _files(b, m)}
    d = _safe_dir(b, m)
    p = (d / name).resolve() if d is not None and name in files else None
    if p is None or p.parent != d:
        raise HTTPException(404, f"no file {name} in menu #{m['seq']}'s folder")
    if files[name]["bytes"] > FILE_MAX:
        raise HTTPException(422, {"errors": [f"{name} is larger than {FILE_MAX // 1000} KB — open it in the business "
                                             "folder"]})
    try:
        with os.fdopen(os.open(p, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0)), "rb") as fh:
            data = fh.read(FILE_MAX + 1)
    except OSError:
        raise HTTPException(404, f"no file {name} in menu #{m['seq']}'s folder") from None
    if len(data) > FILE_MAX:
        raise HTTPException(422, {"errors": [f"{name} is larger than {FILE_MAX // 1000} KB — open it in the business "
                                             "folder"]})
    if b"\x00" in data:
        raise HTTPException(422, {"errors": [f"{name} is not a text file"]})
    return {"name": name, "text": data.decode("utf-8", errors="replace"), "bytes": len(data),
            "modified": files[name]["modified"]}


@router.put("/api/businesses/{bid}/menu-instructions")
def put_instructions(bid: str, body: Any = Body(None)):
    b = _biz(bid)
    body, errs = _body(body, {"text"})
    text = body.get("text")
    if not isinstance(text, str):
        errs.append("text: the instructions as text (may be empty)")
    elif len(text) > INSTRUCTIONS_MAX:
        errs.append(f"text: at most {INSTRUCTIONS_MAX:,} characters (it has {len(text):,})")
    if errs:
        raise HTTPException(422, {"errors": errs})
    text = text.strip()
    if text == (b.get("menu_instructions") or ""):
        return {"ok": True, "stored": "unchanged", "instructions": text}
    db.update_business(bid, menu_instructions=text)
    events.emit("user", "the member changed the menu instructions" + ("" if text else " (cleared them)"),
                business_id=bid)
    write_files(db.business(bid))
    events.state(bid, "menus")
    return {"ok": True, "stored": "applied", "instructions": text}


@router.put("/api/businesses/{bid}/menu-settings")
def put_settings(bid: str, body: Any = Body(None), request: Request = None):
    from . import caller
    b = _biz(bid)
    body, errs = _body(body, {"keep_fits_past_expiry", "keep_fits_mode"})
    if "keep_fits_mode" in body:
        mode = body.get("keep_fits_mode")
        if mode not in KEEP_MODES:
            errs.append("keep_fits_mode: off, first (until its first portfolio, 10 minutes at most) or full (until P34 "
                        "has nothing more to add)")
    else:
        keep = body.get("keep_fits_past_expiry")
        if not isinstance(keep, bool):
            errs.append("keep_fits_past_expiry: true or false")
        mode = "full" if keep is True else "off"
    if errs:
        raise HTTPException(422, {"errors": errs})
    if mode == business_keep_mode(b):
        return {"ok": True, "stored": "unchanged", "fit_past_expiry": keep_fit_view(b), "said": "Unchanged"}
    before = business_keep_mode(b)
    db.update_business(bid, keep_fits_mode=mode, keep_expired_fits=0 if mode == "off" else 1)
    said = setting_said(db.business(bid) or b, mode)
    who = caller.label(request)
    label = KEEP_FIT_LABEL if "keep_fits_mode" not in body else _keep_label(mode if mode != "off" else before)
    if before == "off" or mode == "off":
        events.emit("user", f"{who} switched “{label}” {'on' if mode != 'off' else 'off'}", business_id=bid)
    else:
        events.emit("user", f"{who} switched “{_keep_label(mode)}” on (instead of “{_keep_label(before)}”)",
                    business_id=bid)
    events.state(bid, "menus")
    return {"ok": True, "stored": "applied", "fit_past_expiry": keep_fit_view(db.business(bid) or b), "said": said}


@router.post("/api/menus/{mid}/keep-fit")
def post_keep_fit(mid: str, body: Any = Body(None)):
    """The member's choice for this menu's running fit (meta.keep_fit): keep it running past the menu's expiry, or let the app cancel it there as usual."""
    m, b = _menu(mid)
    body, errs = _body(body, {"keep"})
    keep = body.get("keep")
    if keep is True:
        keep = "full"
    if not (keep is False or keep in ("first", "full")):
        errs.append("keep: \"first\" (keep this fit running until its first portfolio, 10 minutes past the expiry at "
                    "most), \"full\" or true (until P34 has nothing more to add) or false (cancel it at expiry as usual)")
    if errs:
        raise HTTPException(422, {"errors": errs})
    cur = current(b["id"])
    f = _live_fit(cur) if cur and cur["id"] == m["id"] and cur["status"] == "fitting" else None
    if not f:
        raise HTTPException(409, f"menu #{m['seq']} has no P34 fit running — this choice is for the fit of the "
                                 "current menu while it runs (the Menus tab's setting covers the next ones)")
    had = cur["meta"].get("keep_fit")
    if ("full" if had is True else had) == keep and isinstance(had, (bool, str)) and (had is False) == (keep is False):
        return {"ok": True, "stored": "unchanged", "menu": view(cur), "said": "Unchanged"}
    _patch_meta(m["id"], {"keep_fit": keep})
    past = bool(cur["expires_at"] and cur["expires_at"] < time.time())
    hold = _team_holds(b, f)
    said = (f"Fit {f['id']} keeps running past menu #{m['seq']}'s expiry until its first portfolio (10 minutes at "
            "most)" if keep == "first" else
            f"Fit {f['id']} keeps running past menu #{m['seq']}'s expiry" if keep else
            f"Fit {f['id']} is cancelled at menu #{m['seq']}'s expiry as usual"
            + (f" — not now: {TEAM_HOLD}" if hold else " — at the next clean-up: the menu has expired" if past else ""))
    events.emit("user", f"the member's choice for menu #{m['seq']}: {said[0].lower()}{said[1:]}", business_id=b["id"])
    events.state(b["id"], "menus")
    return {"ok": True, "stored": "applied", "menu": view(get(m["id"])), "said": said}


@router.post("/api/menus/{mid}/reassemble")
def post_reassemble(mid: str, body: Any = Body(None)):
    m, b = _menu(mid)
    body, errs = _body(body, {"reason"})
    reason = body.get("reason")
    if reason is not None and not isinstance(reason, str):
        errs.append("reason: text")
    elif reason and len(reason) > 2000:
        errs.append("reason: at most 2,000 characters")
    if errs:
        raise HTTPException(422, {"errors": errs})
    from . import flags
    off = flags.run_refusal(b)
    if off:
        raise HTTPException(409, off)
    cur = current(b["id"])
    if not cur or cur["id"] != m["id"]:
        raise HTTPException(409, f"menu #{m['seq']} is {STATUS_WORDS.get(m['status'], m['status'])} — assemble a new "
                                 "menu instead")
    try:
        return reassemble(b, (reason or "").strip() or "the member asked to re-assemble it", who="member")
    except MenuRefused as e:
        raise HTTPException(409, str(e))


@router.post("/api/businesses/{bid}/menus/new")
def post_new(bid: str, body: Any = Body(None)):
    from . import orchestrator
    b = _biz(bid)
    body, errs = _body(body, {"steer"})
    steer = body.get("steer")
    if steer is not None and not isinstance(steer, str):
        errs.append("steer: text for the robot (optional)")
    elif steer and len(steer) > 4000:
        errs.append("steer: at most 4,000 characters")
    if errs:
        raise HTTPException(422, {"errors": errs})
    if b.get("stage") in SETUP_STAGES:
        raise HTTPException(409, _new_refusal(b))
    refusal = orchestrator.start_cycle(b, (steer or "").strip() or None, trigger="member", label="Assembled on request")
    if refusal:
        raise HTTPException(409, refusal)
    c = current(bid)
    return {"ok": True, "current": view(c) if c else None}


@router.post("/api/menus/{mid}/fit")
def post_fit(mid: str, body: Any = Body(None), request: Request = None):
    from . import applicability, caller, orchestrator
    m, b = _menu(mid)
    if request is not None and caller.of(request)["agent"]:
        why = applicability.agent_fit_refusal(b)
        if why:
            raise HTTPException(403, why)
    body, errs = _body(body, {"model", "confidence_correction"})
    model, cc = body.get("model"), body.get("confidence_correction")
    if model in ("", None):
        model = None
    elif not isinstance(model, str) or not MODEL_RE.match(model):
        errs.append("model: a P34 model id (letters, digits, . _ : / -), or leave it out for the default")
    if cc in ("", None):
        cc = None
    elif isinstance(cc, bool) or not isinstance(cc, (int, float)) or not math.isfinite(cc) or not -1 <= cc <= 1:
        errs.append("confidence_correction: a number from -1 to 1 (the selectivity), or leave it out to use Risk")
    if errs:
        raise HTTPException(422, {"errors": errs})
    from . import risk
    cc, conflict = risk.agent_confidence(b, cc)
    if conflict:
        raise HTTPException(409, conflict)
    from . import flags
    off = flags.run_refusal(b)
    if off:
        raise HTTPException(409, off)
    if orchestrator.main_active(b["id"]):
        raise HTTPException(409, "a robot run is active — wait for it to end, then fit again")
    live = _business_live_fit(b["id"])
    if live:
        raise HTTPException(409, f"fit {live['id']} is still running — wait for it or cancel it")
    cur = current(b["id"])
    if not cur or cur["id"] != m["id"] or not _refittable(cur):
        raise HTTPException(409, f"menu #{m['seq']} is {STATUS_WORDS.get(m['status'], m['status'])} — only the current "
                                 "menu, once ready or fitted, can be fitted again")
    if result_waits(cur):
        raise HTTPException(409, result_waits_words(b, cur))
    res = orchestrator.submit_fit(b, manual=True, model=model,
                                  confidence_correction=float(cc) if cc is not None else None)
    if not res or not res.get("session_id"):
        now_b = db.business(b["id"]) or b
        from . import fit_burst
        unsent = unsent_words(m) or fit_burst.unsent_words(now_b)
        if unsent:
            raise HTTPException(409, unsent)
        if now_b.get("stage") == "assemble" and b.get("stage") != "assemble":
            why = "P34 refused the tables — the business went back to “First menu” and a robot run fixes them"
        else:
            why = now_b["meta"].get("fit_error") or now_b.get("status_reason") or "see the console"
        raise HTTPException(409, f"the fit was not submitted: {why}")
    fid = res["session_id"]
    orchestrator.set_stage(b["id"], "fit", "the member asked for another fit", fit_id=fid)
    events.emit("user", f"the member fitted menu #{m['seq']} again" + (f" with {model}" if model else "")
                + (f", selectivity {float(cc):+g}" if cc is not None else ""), business_id=b["id"])
    return {"ok": True, "fit_id": fid, "menu": view(get(m["id"]))}



def _robot_menu(b: dict, ctx: dict | None = None) -> dict | None:
    m = current(b["id"])
    if not m and b["stage"] == "assemble":
        run = _run(ctx or {})
        last = latest(b["id"])
        since = float((run or {}).get("started_at") or (run or {}).get("created_at") or 0)
        if run and last and last["status"] in CLOSED and float(last["closed_at"] or 0) >= since:
            return None
        m = _open(b, "robot", "Opened by the robot at First menu", replace=False)
    return m


def _run(ctx: dict) -> dict | None:
    return db.q1("SELECT * FROM runs WHERE id=?", (ctx["run_id"],)) if ctx.get("run_id") else None


def _repeat(b: dict, status: str, field: str, text: str) -> dict | None:
    m = latest(b["id"])
    if m and m["status"] == status and (m.get(field) or "") == text and time.time() - float(m["closed_at"] or 0) < 3600:
        return m
    return None


def _obj(body: Any) -> dict:
    from .agent_api import Bad
    if body is None:
        return {}
    if not isinstance(body, dict):
        raise Bad("the body must be a JSON object")
    return body


def _cmd_show(ctx: dict, body: dict) -> dict:
    from .agent_api import _b
    b = _b(ctx)
    m = _robot_menu(b, ctx) or latest(b["id"])
    runbook = _head(pathlib.Path(b["folder"]) / RUNS_DIR / "RUNBOOK.md", 20_000)
    tz = _tz(b)
    hist = [_dec(r) for r in db.q("SELECT * FROM menus WHERE business_id=? AND seq<? ORDER BY seq DESC LIMIT ?",
                                  (b["id"], m["seq"] if m else 10 ** 9, HISTORY_MENUS))]
    return {"ok": True, "menu": detail(m) if m else None, "folder": m["folder"] if m else None,
            "instructions": b.get("menu_instructions") or "", "runbook": runbook,
            "history": [{"seq": h["seq"], "status": h["status"], "label": _label(h), "text": _text(h),
                         "created_at": h["created_at"], "expires_label": _expires_label(h, tz)} for h in hist],
            "note": None if m else "There is no menu yet: one opens with the next cycle.",
            "expiry_note": robot_expiry_note(b, m)}


LIST_MAX = 100


def _cmd_list(ctx: dict, body: dict) -> dict:
    from .agent_api import Bad, _b
    b = _b(ctx)
    body = _obj(body)
    n = body.get("n", 20)
    if n is None:
        n = 20
    if isinstance(n, bool) or not isinstance(n, int) or not 1 <= n <= LIST_MAX:
        raise Bad(f"n: a whole number from 1 to {LIST_MAX}")
    out = []
    for m in [_dec(r) for r in db.q("SELECT * FROM menus WHERE business_id=? ORDER BY seq DESC LIMIT ?", (b["id"], n))]:
        out.append({"seq": m["seq"], "id": m["id"], "status": m["status"],
                    "status_label": STATUS_WORDS.get(m["status"], m["status"]), "trigger": m["trigger_label"],
                    "created_at": m["created_at"], "ready_at": m["ready_at"], "expires_at": m["expires_at"],
                    "closed_at": m["closed_at"], "expires_utc": _utc(m["expires_at"]) if m["expires_at"] else None,
                    "fit_id": m["fit_id"], "trade_id": m["trade_id"], "data_version": m["data_version"],
                    "steps_back": m["steps_back"], "note": m["note"], "error": m["error"], "meta": m["meta"]})
    total = (db.q1("SELECT COUNT(*) n FROM menus WHERE business_id=?", (b["id"],)) or {}).get("n") or 0
    return {"ok": True, "menus": out, "total": total,
            "note": None if total <= len(out) else f"the newest {len(out)} of {total} — `--n` lists more"}


def _cmd_phase(ctx: dict, body: dict) -> dict:
    from . import codex_runner
    from .agent_api import Bad, _b, _emit
    b = _b(ctx)
    body = _obj(body)
    phase, rows, note = body.get("phase"), body.get("rows"), body.get("note")
    errs = []
    if phase not in ROBOT_PHASES:
        errs.append("phase: fetch | match | assemble (validate is stamped by `hcb p34 validate`)")
    if rows is not None and (isinstance(rows, bool) or not isinstance(rows, (int, float)) or not math.isfinite(rows)
                             or rows < 0):
        errs.append("rows: a whole number ≥ 0 (rows fetched, matched or in the menu so far)")
    if note is not None and not isinstance(note, str):
        errs.append("note: text")
    if errs:
        raise Bad(errs)
    m = _robot_menu(b, ctx)
    if not m:
        raise Bad("there is no open menu — phases are stamped while a menu is assembled")
    if m["status"] != "assembling":
        raise Bad(f"menu #{m['seq']} is {STATUS_WORDS.get(m['status'], m['status'])} — phases are stamped while it is "
                  "assembled (`hcb menu reassemble --reason …` to step back)")
    note = note.strip()[:500] if note is not None else None
    with db._write_lock:
        m = get(m["id"]) or m
        now = time.time()
        ph = {k: dict(v) for k, v in m["phases"].items() if isinstance(v, dict)}
        seg = ph.get(phase) or {}
        running = m["phase"] == phase and seg.get("by") == "robot" and not seg.get("ended_at")
        if running and (rows is None or seg.get("rows") == int(rows)) and (note is None or seg.get("note") == note):
            return {"ok": True, "stored": "unchanged", "menu": view(m)}
        if not running:
            ph = _close_segments(ph, now)
            seg = {"started_at": now, "by": "robot"}
        if rows is not None:
            seg["rows"] = int(rows)
        if note is not None:
            seg["note"] = note
        ph[phase] = seg
        won = codex_runner.claim("UPDATE menus SET phases=?, phase=?, updated_at=? WHERE id=? AND status='assembling'",
                                 (db.jdump(ph), phase, now, m["id"]))
    if not won:
        raise Bad(f"menu #{m['seq']} changed meanwhile — `hcb menu show`")
    _emit(ctx, "tool", f"menu #{m['seq']}: {PHASE_WORDS[phase]}" + (f" ({int(rows):,} rows)" if rows is not None else "")
          + (f" — {note[:200]}" if note else ""))
    events.state(b["id"], "menus")
    m = get(m["id"])
    _write_menu_md(b, m)
    return {"ok": True, "stored": "applied", "menu": view(m)}


def _cmd_ready(ctx: dict, body: dict) -> dict:
    from .agent_api import Bad, _b, _emit
    from .cleanup import parse_ts
    b = _b(ctx)
    body = _obj(body)
    model, cc, vu, why = body.get("model"), body.get("confidence_correction"), body.get("valid_until"), body.get("why")
    errs = []
    if model not in (None, "") and (not isinstance(model, str) or not MODEL_RE.match(model)):
        errs.append("model: a P34 model id from `hcb p34 models` (letters, digits, . _ : / -)")
    if cc not in (None, "") and (isinstance(cc, bool) or not isinstance(cc, (int, float)) or not math.isfinite(cc)
                                 or not -1 <= cc <= 1):
        errs.append("confidence_correction: a number from -1 to 1 (positive = fewer, surer selections; leave it out "
                    "to use Risk)")
    t = None
    if vu not in (None, ""):
        t = parse_ts(vu)
        if t is None:
            errs.append("valid_until: unix seconds or an ISO 8601 time (when this menu's prices stop being valid)")
        elif t <= time.time():
            errs.append(f"valid_until: {_utc(t)} is in the past")
    if why is not None and not isinstance(why, str):
        errs.append("why: text")
    if errs:
        raise Bad(errs)
    m = _robot_menu(b, ctx)
    if not m:
        raise Bad("there is no open menu to mark ready")
    if m["status"] not in ("assembling", "ready"):
        raise Bad(f"menu #{m['seq']} is {STATUS_WORDS.get(m['status'], m['status'])} — `hcb menu ready` is for a menu "
                  "that was just assembled")
    from . import label_balance
    held = label_balance.ready_refusal(db.business(b["id"]) or b)
    if held:
        raise Bad(held)
    try:
        from . import grouping_check
        held = grouping_check.ready_refusal(db.business(b["id"]) or b)
    except Exception:
        held = None
    if held:
        raise Bad(held)
    from . import orchestrator
    stored = "unchanged"
    has_params = model not in (None, "")
    now_b = db.business(b["id"]) or b
    from . import risk
    cc, conflict = risk.agent_confidence(now_b, None if cc in (None, "") else cc)
    if conflict:
        raise Bad(conflict)
    submits = now_b["stage"] == "assemble" or orchestrator.fit_wait(now_b) is not None
    if has_params and now_b["stage"] == "fit" and not submits:
        raise Bad(f"this stage's P34 fit already ran — the supervisor does not submit another for menu #{m['seq']}: "
                  "resubmit it yourself with `hcb p34 fit --model M`, then `hcb done`")
    if has_params:
        params = {"model": model or None, "why": (why or "").strip()[:2000]}
        old = m["meta"].get("fit_params") or {}
        if {k: old.get(k) for k in params} != params:
            _patch_meta(m["id"], {"fit_params": {**params, "at": time.time(), "run_id": ctx.get("run_id")}})
            stored = "applied"
    if m["status"] == "assembling":
        mark_ready(b, m, valid_until=t)
        stored = "applied"
    elif t and m["expires_at"] != t:
        from . import codex_runner
        if codex_runner.claim("UPDATE menus SET expires_at=?, meta=json_patch(COALESCE(meta,'{}'), ?), updated_at=? "
                              "WHERE id=? AND status='ready'", (t, db.jdump({"expires_by": "robot"}), time.time(),
                                                                m["id"])):
            stored = "applied"
    m = get(m["id"])
    if stored == "applied":
        _emit(ctx, "tool", f"menu #{m['seq']} ready" + (
            f" — fit with {model or 'the default model'}" + (f", selectivity {float(cc):+g}" if cc not in (None, "")
                                                             else "") if has_params else "")
              + (f" ({why.strip()[:200]})" if why else ""))
        events.state(b["id"], "menus")
    return {"ok": True, "stored": stored, "menu": view(m),
            "note": "Now `hcb done --summary …`: the supervisor submits the fit with these parameters." if submits
            else f"Recorded on menu #{m['seq']}.", "expiry_note": robot_expiry_note(db.business(b["id"]) or b, m)}


def _cmd_no_trade(ctx: dict, body: dict) -> dict:
    from .agent_api import Bad, _b, _emit
    b = _b(ctx)
    body = _obj(body)
    reason = body.get("reason")
    if not isinstance(reason, str) or len(reason.strip()) < 10:
        raise Bad("reason: why nothing on this menu is worth proposing (or fitting), for the member (≥10 characters)")
    again = _repeat(b, "no_trade", "note", reason.strip()[:1000])
    if again:
        return {"ok": True, "stored": "unchanged", "menu": view(again),
                "note": f"Already recorded: no portfolio from menu #{again['seq']}. End your run with "
                        "`hcb done --summary …`."}
    try:
        out = no_trade(b, reason, who="robot")
    except MenuRefused as e:
        raise Bad(str(e))
    seq = out["menu"]["seq"]
    no_fit = (get(out["menu"]["id"]) or {}).get("meta", {}).get("no_fit") == "assemble"
    _emit(ctx, "tool", f"menu #{seq}: no trade{', no P34 fit' if no_fit else ''} — {reason.strip()[:300]}")
    return {**out, "note": f"Recorded: no portfolio from menu #{seq}" + (
        " and no P34 fit for it. End your run with `hcb done --summary …`: the business goes back to Operate and the "
        "next scheduled menu runs as planned." if no_fit else ". End your run with `hcb done --summary …`.")}


def _cmd_fail(ctx: dict, body: dict) -> dict:
    from .agent_api import Bad, _b, _emit
    b = _b(ctx)
    body = _obj(body)
    reason = body.get("reason")
    errs = [] if isinstance(reason, str) and len(reason.strip()) >= 10 else [
        "reason: why this menu cannot be assembled this time, for the member (≥10 characters)"]
    from .cleanup import parse_ts
    raw = body.get("retry_at")
    retry_at = parse_ts(raw) if raw not in (None, "") else None
    if raw not in (None, ""):
        if retry_at is None:
            errs.append("retry_at: an ISO 8601 time or unix seconds — when this menu can be assembled again (a site's "
                        "Retry-After, a source that refreshes at a known time)")
        elif retry_at <= time.time():
            errs.append("retry_at: a time in the future")
        elif retry_at > time.time() + MENU_RETRY_MAX_S:
            errs.append(f"retry_at: at most {MENU_RETRY_MAX_S // 3600} h ahead — a failure that lasts longer is not "
                        "temporary: leave --retry-at out (the member decides), or `hcb blocked --reason waiting_data "
                        "--retry-at …` when the business waits for data")
    if errs:
        raise Bad(errs)
    again = _repeat(b, "failed", "error", reason.strip()[:2000])
    if again:
        return {"ok": True, "stored": "unchanged", "menu": view(again),
                "note": f"Already recorded: menu #{again['seq']} failed. End your run with `hcb done --summary …`."}
    _robot_menu(b, ctx)
    try:
        out = fail(b, reason, who="robot", run_id=ctx.get("run_id"), retry_at=retry_at)
    except MenuRefused as e:
        raise Bad(str(e))
    _emit(ctx, "tool", f"menu #{out['menu']['seq']} failed: {reason.strip()[:300]}"
          + (f" (temporary: until {_utc(retry_at)})" if retry_at else ""))
    if operating(b):
        then = (f"the business goes back to Operate and its menus wait until {_utc(retry_at)}, then the schedule goes "
                "on." if retry_at else "the business goes back to Operate and the next scheduled menu tries again.")
    elif retry_at:
        cap = int(db.get_setting("menu_fail_auto_retries", MENU_RETRY_AUTO) or 0)
        then = (f"a new menu is assembled by itself at {_utc(max(retry_at, time.time() + MENU_RETRY_MIN_S))} — "
                f"unless the first menu already failed and retried {cap} times in a row: then the member decides "
                "(Retry / Simplify / Pause).")
    else:
        then = "the member is asked how to go on (Retry / Simplify / Pause)."
    return {**out, "note": "Recorded. End your run with `hcb done --summary …`: " + then}


def _cmd_reassemble(ctx: dict, body: dict) -> dict:
    from .agent_api import Bad, _b, _emit
    b = _b(ctx)
    body = _obj(body)
    reason = body.get("reason")
    if not isinstance(reason, str) or len(reason.strip()) < 10:
        raise Bad("reason: what is wrong with the menu itself (from P34's feedback), ≥10 characters")
    _robot_menu(b, ctx)
    try:
        out = reassemble(b, reason.strip(), who="robot", run=_run(ctx))
    except MenuRefused as e:
        raise Bad(str(e))
    _emit(ctx, "tool", f"menu #{out['menu']['seq']} stepped back: {reason.strip()[:300]}")
    return out
