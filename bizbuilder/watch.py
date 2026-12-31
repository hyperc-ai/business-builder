"""Watching a business from outside — the digest the member's agent polls — and notes for the robot that never interrupt it."""
from __future__ import annotations

import datetime as dt
import hashlib
import os
import pathlib
import re
import stat
import threading
import time
from typing import Any, Callable

from fastapi import APIRouter, Body, HTTPException, Request

from . import caller, db, events, member_tasks, prompts, secretscan
from . import workflow_schema

router = APIRouter()

db.register_schema("""
CREATE TABLE IF NOT EXISTS robot_notes (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  business_id TEXT NOT NULL,
  text TEXT NOT NULL,
  by TEXT NOT NULL DEFAULT 'the member',
  created_at REAL NOT NULL,
  status TEXT NOT NULL DEFAULT 'pending',
  delivered_at REAL,
  delivered_run TEXT,
  delivered_via TEXT NOT NULL DEFAULT '',
  withdrawn_at REAL,
  withdrawn_by TEXT NOT NULL DEFAULT ''
);
CREATE INDEX IF NOT EXISTS robot_notes_business ON robot_notes(business_id, status, id);



CREATE INDEX IF NOT EXISTS watch_tasks_updated ON tasks(business_id, updated_at);
CREATE INDEX IF NOT EXISTS watch_menus_updated ON menus(business_id, updated_at);
CREATE INDEX IF NOT EXISTS watch_trades_updated ON trades(business_id, updated_at);
CREATE INDEX IF NOT EXISTS watch_runs_started ON runs(business_id, started_at) WHERE started_at IS NOT NULL;
CREATE INDEX IF NOT EXISTS watch_runs_ended ON runs(business_id, ended_at) WHERE ended_at IS NOT NULL;
""")


FIRST_WINDOW_S = 24 * 3600
LAG_MS = 30_000
EVENTS_SCAN = 3000
EVENT_TEXT_READ = 1200
CHANGES_MAX = 60
KIND_CAP = 10
TOP_KINDS = ("stage", "question", "answer", "fit", "run_started", "run_ended")
ROW_WINDOW_S = 3 * 86400
RUNS_MAX = 100
TASKS_MAX = 60
FITS_MAX = 20
MENUS_MAX = 20
TRADES_MAX = 20
COLLECTORS_MAX = 30
NOTES_STATUS_MAX = 40
MESSAGE_CLIP = 400
LINE_CLIP = 300
PLAN_CLIP = 600
SUMMARY_CLIP = 600
BODY_CLIP = 800
TASKS_SHOWN = 30
SOURCES_SHOWN = 30
OUTPUT_READ = 2000
OUTPUT_TAIL = 300
DISCOVERY_FILE = "discovery.md"
STATUS_FILE = "status.json"
DISCOVERY_EXCERPT = 2000
STATUS_EXCERPT = 1000
FILE_READ_MAX = 256_000
HEADINGS_SHOWN = 30
SILENT_S = 45 * 60
QUEUED_S = 30 * 60
TAIL_EVENTS = 200
LAST_RUNS_FIRST = 3
LAST_RUNS_MAX = 10
RUN_LAST_SCAN = 400
STEERS_SHOWN = 5
RECENT_RUNS_SCAN = 200
INSTRUCTION_CLIP = 600
DECISIONS_SHOWN = 30
NOTES_SHOWN = 5

NOTE_MAX = 4000
NOTES_PENDING_MAX = 20
NOTES_PER_DAY = 50
NOTES_LISTED = 20
NOTES_PROMPT_CHARS = 12_000
NOTICE_EVERY_S = 600
REMINDER_NOTES = 5
REMINDER_WINDOW_S = 72 * 3600
REMINDER_CLIP = 200
REMINDER_SCAN = 50
RECENT_WINDOW_S = 7 * 86400
RECENT_SHOWN = 20
UNDELIVERED_S = 2 * 3600
REPEND_WINDOW_S = 7 * 86400

CHECK_SOON = 900
CHECK_HALF_HOUR = 1800
CHECK_HOURLY = 3600
CHECK_IDLE = 21600

SETUP_STAGES = ("define", "discover", "collect")
MENU_STAGES = ("assemble", "fit", "execute")
ROBOT_KINDS = ("main", "subtask", "publish")
STEER_TITLES = ("Member instruction", "Agent instruction")
STEER_TITLE = STEER_TITLES[0]
_WHO_MARK = r"(?:The member|The member's agent \(.{1,60}?\)|An agent that did not name itself)"
STEER_MARK_RE = re.compile(_WHO_MARK + r" (?:gives you this instruction(?: on the member's behalf)? — act on it now|gave you this "
                           r"instruction(?: on the member's behalf)? before you stopped — the words above count more: leave out what "
                           r"they take back or change, go on with the rest where you stopped), then continue the stage:\n> ")
COMMENT_MARK_RE = re.compile(_WHO_MARK + r" added this comment(?: on the member's behalf)? — follow it where it does "
                             r"not break the hard rules:\n> ")
STEER_MARK = "The member gives you this instruction — act on it now, then continue the stage:\n> "
COMMENT_MARK = "The member added this comment — follow it where it does not break the hard rules:\n> "
PROMPT_TAIL_MARKS = ("\n\n## ", "\n\nEnd with `hcb done")

RUNTIME_TOOL_RE = re.compile(r"^(?:\(sub-agent\) )?[A-Z][A-Za-z]+: |^[\w-]+\.[\w.-]+ → |^web search: ")
RUN_LIFECYCLE_RE = re.compile(r"^[▶✔✖■↻] ")
STAGE_EVENT_RE = re.compile(r"^stage .+ → ")
ANSWER_EVENT = "answer to “"
ANSWER_EVENT_RE = re.compile(r"^answer (?:from .{1,80}? )?to “")



def _clip(s: Any, n: int) -> str:
    s = " ".join(str(s or "").split()) if n <= LINE_CLIP else str(s or "").strip()
    return s if len(s) <= n else s[: n - 1].rstrip() + "…"


_SCAN = threading.local()


def _scrub(text: Any) -> str:
    from . import secretscan, sizing, vault
    s = str(text or "")
    try:
        s = vault.scrub(s)
    except Exception:
        pass
    values = getattr(_SCAN, "values", None)
    return sizing.mask_cart_links(secretscan.mask(s, values=values if values is not None else
                                                  secretscan.own_values()))


def _scrub_clip(text: Any, n: int) -> str:
    return _clip(_scrub(text), n)


def _utc(ts: Any) -> str | None:
    try:
        return time.strftime("%Y-%m-%d %H:%M UTC", time.gmtime(float(ts))) if ts else None
    except (TypeError, ValueError, OverflowError, OSError):
        return None


def _ago(ts: Any, now: float) -> str:
    try:
        s = max(0.0, now - float(ts))
    except (TypeError, ValueError):
        return "at an unknown time"
    if s < 90:
        return f"{int(s)} s ago"
    if s < 5400:
        return f"{int(s // 60)} min ago"
    if s < 2 * 86400:
        return f"{s / 3600:.1f} h ago"
    return f"{s / 86400:.1f} days ago"


def _dur(s: float) -> str:
    s = max(0.0, float(s))
    return f"{int(s // 60)} min" if s < 5400 else f"{s / 3600:.1f} h"


def _plural(n: int, word: str, many: str | None = None) -> str:
    return f"{n:,} {word if n == 1 else (many or word + 's')}"


def _marks(n: int) -> str:
    return ",".join("?" for _ in range(n))


def _count(sql: str, args: tuple) -> int:
    return int((db.q1(sql, args) or {}).get("n") or 0)


def _biz(bid: str) -> dict:
    b = db.business(bid)
    if not b:
        raise HTTPException(404, "unknown business")
    return b


BY_WORDS = {"agent": "the robot", "supervisor": "the supervisor", "member": "the member",
            "reconcile": "the state review"}


def _by(created_by: str | None) -> str:
    return BY_WORDS.get(created_by or "", created_by or "the robot")



CURSOR_RE = re.compile(r"^v1\.(\d{1,18})\.(\d{10,16})\.([0-9a-f]{8})$")
SINCE_WORDS = {
    "none": "First check: this digest covers the last 24 hours. Pass `cursor` back as `since` next time — the next "
            "digest then starts where this one ended.",
    "garbled": "The `since` you passed is not a cursor this app wrote (pass back the `cursor` of your last digest of "
               "this business, unchanged): this digest covers the last 24 hours.",
    "other": "The `since` you passed is another business's cursor: this digest covers the last 24 hours of this one.",
    "ahead": "The `since` you passed is ahead of this app's records (its data was restored or moved?): this digest "
             "covers the last 24 hours.",
}
CURSOR_KEPT = ("A part of the changes could not be read (`errors`): this digest hands back your own cursor, so the "
               "next call reads the same window again — some changes may then be listed twice.")
CURSOR_NONE = ("A part of the changes could not be read (`errors`): this digest hands back no cursor, so the next call "
               "covers the last 24 hours again.")


def _tag(bid: str) -> str:
    return hashlib.sha1(bid.encode()).hexdigest()[:8]


def make_cursor(bid: str, eid: int, at_ms: int) -> str:
    """The digest's `cursor`: the newest event id it read up to, the end of its tables' window (ms) and whose it is."""
    return f"v1.{int(eid)}.{int(at_ms)}.{_tag(bid)}"


def read_cursor(bid: str, since: str | None, max_eid: int, now_ms: int) -> tuple[int | None, int | None, str]:
    s = (since or "").strip()
    if not s:
        return None, None, "none"
    m = CURSOR_RE.match(s)
    if not m:
        return None, None, "garbled"
    if m.group(3) != _tag(bid):
        return None, None, "other"
    eid, at_ms = int(m.group(1)), int(m.group(2))
    if eid > max_eid or at_ms > now_ms + 60_000:
        return None, None, "ahead"
    return eid, min(at_ms, now_ms), "ok"



def digest(b: dict, summary: dict, since: str | None = None, now: float | None = None) -> dict:
    """GET /api/businesses/{bid}/digest — see the module's doc."""
    from . import secretscan
    _SCAN.values = secretscan.own_values()
    try:
        return _digest(b, summary, since, now)
    finally:
        _SCAN.values = None


def _digest(b: dict, summary: dict, since: str | None, now: float | None) -> dict:
    now_ms = int(round((now if now is not None else time.time()) * 1000))
    now = now_ms / 1000
    upto_ms = now_ms - LAG_MS
    upto = upto_ms / 1000
    bid = b["id"]
    max_eid = _max_event_id()
    eid, since_ms, why = read_cursor(bid, since, max_eid, now_ms)
    first = eid is None
    if first:
        since_ms, eid = now_ms - FIRST_WINDOW_S * 1000, 0
    since_ts = since_ms / 1000
    errors: list[str] = []

    def part(name: str, fn: Callable[[], Any], default: Any) -> Any:
        try:
            return fn()
        except Exception as e:
            errors.append(f"{name}: {type(e).__name__}: {str(e)[:200]}")
            return default

    from . import archive, orchestrator
    active = part("robots", lambda: orchestrator.active_runs(bid), [])
    fit_left = part("state", lambda: archive.fit_left(bid) if archive.archived(b) else None, None)
    out: dict[str, Any] = {
        "business_id": bid, "name": b["name"], "now": now, "now_utc": _utc(now), "cursor": None,
        "since": since_ts, "since_utc": _utc(since_ts), "first": first,
        "since_note": SINCE_WORDS[why] if why != "ok" else
        f"Since your last check, {_utc(since_ts)} ({_ago(since_ts, now)}). Pass `cursor` back as `since` next time.",
        "headline": part("headline", lambda: _scrub(headline(b, summary, active, now, fit_left)), b["name"]),
        "state": part("state", lambda: _state(b, summary, now, fit_left), {}),
    }
    res = part("changes", lambda: _changes(b, eid, max_eid, since_ts, upto, now, first), None)
    changes, scan, failed = res if res is not None else ([], {"read": 0, "cut": False, "from": None}, ["changes"])
    errors += [f for f in failed if f != "changes"]
    out["changes"], out["scan"] = changes, scan
    if failed:
        out["cursor"] = since if why == "ok" else None
        out["cursor_note"] = CURSOR_KEPT if why == "ok" else CURSOR_NONE
    else:
        out["cursor"] = make_cursor(bid, max_eid, upto_ms)
    out["robots"] = part("robots", lambda: _robots(b, active, now), [])
    out["last_runs"] = part("last_runs", lambda: _last_runs(bid, since_ts, upto, first), [])
    tasks = part("questions", lambda: _tasks(b), {"questions": [], "checklist": []})
    out["questions"], out["checklist"] = tasks["questions"], tasks["checklist"]
    if tasks.get("more"):
        out["tasks_more"] = tasks["more"]
    out["data"] = part("data", lambda: _data(b, summary, now), {})
    out["data"].update(part("labels", lambda: _labels(b), dict(NO_LABELS)))
    out["applicability"] = part("applicability", lambda: _applicability(b, now), None)
    out["audit"] = part("audit", lambda: _audit(b), None)
    out["scheme"] = part("scheme", lambda: _scheme(b, now, since_ts, first), None)
    out["instrument"] = part("instrument", lambda: _instrument(b, now, since_ts, first), None)
    out["change"] = part("change", lambda: _change(b, None if first else since_ts), None)
    out["discovery"] = part("discovery", lambda: _discovery(b, since_ts, upto, first), {})
    out["instructions"] = part("instructions", lambda: _instructions(b, now), {})
    out["spend"] = part("spend", lambda: _spend(b, summary, now), {})
    out["attention"] = part("attention", lambda: attention(b, summary, active, out, now, fit_left), [])
    nxt, nwhy = part("next_check", lambda: next_check(b, summary, active, out["attention"], fit_left, d=out,
                                                      since=since_ts, first=first), (CHECK_HALF_HOUR, "the default"))
    out["next_check_s"], out["next_check_why"] = nxt, nwhy
    out["calls"] = calls(bid)
    if errors:
        out["errors"] = errors
    return out


def _max_event_id() -> int:
    r = db.q1("SELECT MAX(id) m FROM events")
    return int((r or {}).get("m") or 0)


def calls(bid: str) -> dict:
    """The API calls an agent watching this business makes next (relative to `<app>/api/`)."""
    return {"digest": f"GET businesses/{bid}/digest?since=<cursor>",
            "note": f"POST businesses/{bid}/notes {{\"text\": \"…\"}}",
            "notes": f"GET businesses/{bid}/notes",
            "steer": f"POST businesses/{bid}/action {{\"action\": \"steer\", \"steer\": \"…\"}}",
            "answer": "POST tasks/<task_id>/answer {\"answer\": \"…\"}",
            "run_events": "GET runs/<run_id>/events?after=<event id>",
            "business": f"GET businesses/{bid}",
            "audit": f"GET businesses/{bid}/audit",
            "audit_watch": f"POST businesses/{bid}/audit/triggers {{\"measure\": \"…\", \"scope\": \"<method id or "
                           "class, when the measure is of one>\", \"when\": \"x2\", \"action\": "
                           "\"review|revision|notice\", \"why\": \"…\"}",
            "audit_unwatch": f"DELETE businesses/{bid}/audit/triggers/<trigger_id>",
            "change": f"POST businesses/{bid}/changes {{\"summary\": \"…\", \"venues\": [{{\"name\": \"…\", "
                      "\"url\": \"https://…\", \"side\": \"buy\", \"action\": \"add\"}]}",
            "changes": f"GET businesses/{bid}/changes",
            "instrument": f"GET businesses/{bid}/instrument"}



def fit_left_words(fid: str) -> str:
    return (f"P34 still runs fit {fid} and charges until it stops — archiving's cancel failed (the state review tries "
            "again)")


def _state(b: dict, s: dict, now: float, fit_left: dict | None = None) -> dict:
    from . import archive, flags, orchestrator
    stages = prompts.STAGES
    n = stages.index(b["stage"]) + 1 if b["stage"] in stages else None
    prog = s.get("progress") or {}
    nxt = s.get("next_menu") or {}
    return {
        "stage": b["stage"], "stage_title": prompts.STAGE_TITLES.get(b["stage"], b["stage"]), "stage_n": n,
        "stages_total": len(stages), "stage_since": orchestrator.stage_entered_at(b) or None,
        "status": b["status"], "status_label": _status_label(b), "status_reason": _scrub(b.get("status_reason")),
        "started": bool(b.get("started")), "archived": archive.archived(b), "data_on": flags.data_on(b),
        "run_on": flags.run_on(b), "autopilot": bool(b.get("autopilot")),
        "switches": (s.get("flags") or {}).get("line"),
        "working": bool(s.get("working")),
        "collecting": s.get("collecting"),
        "progress": {"pct": prog.get("pct"), "message": _scrub_clip(prog.get("message"), LINE_CLIP),
                     "at": prog.get("at")}
        if prog.get("stage") == b["stage"] and prog.get("message") else None,
        "progress_label": s.get("progress_label"),
        "next_menu": nxt.get("label") if isinstance(nxt, dict) else None,
        "robot_idle": s.get("robot_idle_label"),
        "between": {k: (s.get("between") or {}).get(k) for k in ("label", "doing", "at", "scheduled")}
        if s.get("between") else None,
        "attention": {"kind": s.get("attention_kind"), "reason": _scrub(s.get("attention_reason"))}
        if s.get("attention") else None,
        "fit_left": {"id": fit_left["id"], "line": fit_left_words(fit_left["id"]),
                     "cancel": f"POST fits/{fit_left['id']}/cancel"} if fit_left else None,
    }


def _status_label(b: dict) -> str:
    from . import reconcile
    if not b.get("started") and b["status"] != "archived":
        return "Not started"
    return reconcile.STATUS_WORDS.get(b["status"], b["status"])


def headline(b: dict, s: dict, active: list[dict], now: float, fit_left: dict | None = None) -> str:
    """One sentence: where the business stands — its stage, its status and why, what the robot is doing or what it waits for, and the next menu once it operates."""
    from . import archive, flags
    name = b["name"]
    stages = prompts.STAGES
    title = prompts.STAGE_TITLES.get(b["stage"], b["stage"])
    where = f"{title} (stage {stages.index(b['stage']) + 1} of {len(stages)})" if b["stage"] in stages else title
    reason = (b.get("status_reason") or "").strip()
    if archive.archived(b):
        if fit_left:
            return (f"“{name}” is archived at {where}: nothing of it runs but P34 still runs fit {fit_left['id']} — "
                    "archiving's cancel failed and the state review tries again; P34 charges until it stops.")
        return f"“{name}” is archived at {where}: nothing runs for it until the member unarchives it."
    if not b.get("started"):
        return f"“{name}” has not been started yet ({where}): the member starts the robot."
    st = b["status"]
    if st == "paused":
        return (f"“{name}” is {reason or 'switched off'} at {where}: nothing runs until it is resumed — when the member "
                "wants it.")
    main = next((r for r in active if r["kind"] == "main"), None)
    side = [r for r in active if r["kind"] != "main"]
    nxt = (s.get("next_menu") or {}).get("label") if isinstance(s.get("next_menu"), dict) else None
    if st == "needs_user":
        doing = "the robot waits for the member" + (f" — {reason}" if reason else "")
    elif st == "escalated":
        doing = ((s.get("escalation") or {}).get("label") or "it waits for the HyperC team").rstrip(".")
    elif st == "waiting_data":
        nr = (s.get("next_retry") or {}).get("label")
        coll = s.get("collecting")
        doing = ("it waits for usable data" + (f" — {reason}" if reason else "")
                 + (f"; {coll['phrase']}" if coll else "") + (f"; {nr}" if nr else ""))
    elif st in ("budget", "limited", "resources"):
        doing = _status_label(b).lower() + (f" — {reason}" if reason else "")
    elif main:
        prog = (b.get("meta") or {}).get("progress") or {}
        did = (f" — {round(float(prog.get('pct') or 0))}%: {_clip(prog.get('message'), 160)}"
               if prog.get("stage") == b["stage"] and prog.get("message") else "")
        since = main.get("started_at") or main.get("created_at")
        if main["status"] == "running":
            doing = f"the robot works on “{main['title']}”{did}" + (f" (started {_ago(since, now)})" if since else "")
        else:
            from . import orchestrator
            try:
                wait = orchestrator.robot_wait(b["id"], active)
            except Exception:
                wait = None
            doing = (f"“{main['title']}” is queued for the robot"
                     + (f" (since {_ago(wait['since'], now)}): {wait['why']}" if wait else ""))
    elif flags.holding(b):
        doing = "RUN is off: menus and P34 fits wait until the member switches it on"
    elif (s.get("last_fit") or {}).get("status") in ("grounding", "queued", "processing") and b["stage"] == "fit":
        f = s["last_fit"]
        doing = f"P34 fit {f['id']} runs ({f['status']})"
    elif b["stage"] == "monitor" and s.get("robot_idle_label"):
        coll, betw = s.get("collecting"), s.get("between") or {}
        doing = str(s["robot_idle_label"]) + (f"; {coll['phrase']}" if coll and betw else "") \
            + (f"; {betw['watching']}" if betw.get("watching") else "")
        nxt = None
    elif side:
        doing = "a side robot works: " + ", ".join(f"“{r['title']}”" for r in side[:3])
    else:
        doing = "between two steps: the supervisor starts the next one"
    out = f"“{name}” — {where}: {doing}"
    if nxt and b["stage"] == "monitor" and "next menu" not in out:
        out += f"; next menu {nxt}"
    return out + ("" if out.endswith((".", "!", "?")) else ".")



KIND_WORDS = {"robot": "robot messages", "hcb": "hcb calls", "supervisor": "supervisor decisions",
              "system": "system lines", "member": "member actions", "error": "errors",
              "activity": "activity counts", "stage": "stage changes", "run_started": "runs started",
              "run_ended": "runs ended", "question": "question changes", "answer": "answers",
              "checklist": "checklist changes", "fit": "P34 fit changes", "menu": "menu changes",
              "portfolio": "portfolio changes", "collector": "collector failures", "note": "note changes",
              "plan": "plans", "escalation": "escalation lines", "estimate": "estimate changes"}


def _changes(b: dict, after: int, max_eid: int, since: float, upto: float, now: float,
             first: bool) -> tuple[list[dict], dict, list[str]]:
    items: list[dict] = []
    more: list[str] = []
    failed: list[str] = []
    from . import shadow
    sources = (("stage", _stage_changes), ("runs", _run_changes), ("tasks", _task_changes), ("fits", _fit_changes),
               ("menus", _menu_changes), ("portfolios", _portfolio_changes), ("collectors", _collector_changes),
               ("notes", _note_changes), ("estimates", shadow.digest_changes))
    for name, fn in sources:
        try:
            got, extra = fn(b, since, upto)
        except Exception as e:
            failed.append(f"changes ({name}): {type(e).__name__}: {str(e)[:200]}")
            continue
        items += got
        more += extra
    scan: dict[str, Any] = {"read": 0, "cut": False, "from": None}
    try:
        got, scan = _event_changes(b["id"], after, max_eid, since, first)
        items += got
    except Exception as e:
        failed.append(f"changes (events): {type(e).__name__}: {str(e)[:200]}")
    for i, it in enumerate(items):
        it["_n"] = i
    by_kind: dict[str, list[dict]] = {}
    for it in items:
        by_kind.setdefault(it["kind"], []).append(it)
    kept: list[dict] = []
    for kind, its in by_kind.items():
        its.sort(key=lambda it: (-(it["at"] or 0), -it["_n"]))
        if len(its) > KIND_CAP:
            more.append(f"{len(its) - KIND_CAP:,} more {KIND_WORDS.get(kind, kind)} not listed — the newest "
                        f"{KIND_CAP} are.")
            its = its[:KIND_CAP]
        kept += its
    if len(kept) > CHANGES_MAX:
        ranked = sorted(kept, key=lambda it: (0 if it["kind"] in TOP_KINDS else 1, -(it["at"] or 0), it["_n"]))
        kept, dropped = ranked[:CHANGES_MAX], ranked[CHANGES_MAX:]
        by: dict[str, int] = {}
        for it in dropped:
            by[it["kind"]] = by.get(it["kind"], 0) + 1
        kinds = ", ".join(f"{n} {KIND_WORDS.get(k, k)}" for k, n in sorted(by.items(), key=lambda kv: -kv[1]))
        more.append(f"{_plural(len(dropped), 'more change')} not listed ({kinds}) — the stages, questions, answers, "
                    "fits and runs are listed first, then the newest.")
    if scan.get("cut"):
        more.append(f"The robots were busy: only the newest {scan['read']:,} events were read (back to "
                    f"{_utc(scan.get('from'))}) — `GET runs/<run_id>/events?after=<event id>` has a run's full stream.")
    kept.sort(key=lambda it: (it["at"] or 0, it["_n"]))
    out = [{"at": it["at"], "ago": _ago(it["at"], now), "kind": it["kind"], "text": _final(it["text"]),
            "ref": it.get("ref") or {}} for it in kept]
    out += [{"at": now, "ago": _ago(now, now), "kind": "more", "text": t, "ref": {}} for t in more]
    return out, scan, failed


def _later(text: Any, n: int) -> dict:
    """An event's words, masked and cut only if the change is kept (_changes: at most CHANGES_MAX of up to EVENTS_SCAN read) — masked whole, then cut, as _scrub_clip does."""
    return {"raw": text, "n": n}


def _final(text: Any) -> str:
    return _scrub_clip(text["raw"], text["n"]) if isinstance(text, dict) else _scrub(text)


def _item(at: Any, kind: str, text: str, **ref: Any) -> dict:
    return {"at": float(at) if at else None, "kind": kind, "text": text,
            "ref": {k: v for k, v in ref.items() if v not in (None, "")}}


def _in(ts: Any, since: float, upto: float) -> bool:
    try:
        return since < float(ts) <= upto
    except (TypeError, ValueError):
        return False


def _more_rows(n: int, what: str, where: str) -> list[str]:
    """A table's LIMIT was hit: how many more rows of the window there were, and where they are all listed."""
    return [f"{n:,} more {what} in this window than were read — {where} lists them all."] if n > 0 else []


def _stage_changes(b: dict, since: float, upto: float) -> tuple[list[dict], list[str]]:
    out = []
    for st in (b.get("meta") or {}).get("stage_history") or []:
        if isinstance(st, dict) and _in(st.get("at"), since, upto):
            t = f"Stage {prompts.STAGE_TITLES.get(st.get('from'), st.get('from'))} → " \
                f"{prompts.STAGE_TITLES.get(st.get('to'), st.get('to'))}"
            if st.get("why"):
                t += f" ({_clip(st['why'], 200)})"
            out.append(_item(st["at"], "stage", t, fit_id=st.get("fit_id")))
    return out, []


def _private_run(role: Any) -> str:
    from . import registration_run
    return registration_run.run_line(role)


def _robot_words(r: dict) -> str:
    return "main robot" if r["kind"] == "main" else f"side robot: {r['role']}" if r.get("role") else "side robot"


def _run_changes(b: dict, since: float, upto: float) -> tuple[list[dict], list[str]]:
    """Runs started and runs ended in the window — each through its own index (watch_runs_started / _ended)."""
    bid = b["id"]
    k = _marks(len(ROBOT_KINDS))
    out: list[dict] = []
    more: list[str] = []
    for col, kind, what, ran in (("started_at", "run_started", "runs started", " AND pid IS NOT NULL"),
                                 ("ended_at", "run_ended", "runs ended", "")):
        where = f"business_id=? AND {col}>? AND {col}<=? AND kind IN ({k}){ran}"
        rows = db.q(f"SELECT id, kind, role, title, status, signal, signal_reason, substr(summary, 1, 4000) summary, "
                    f"substr(error, 1, 4000) error, started_at, ended_at FROM runs WHERE {where} ORDER BY {col} DESC "
                    "LIMIT ?", (bid, since, upto, *ROBOT_KINDS, RUNS_MAX))
        if len(rows) >= RUNS_MAX:
            more += _more_rows(_count(f"SELECT COUNT(*) n FROM runs WHERE {where}", (bid, since, upto, *ROBOT_KINDS))
                               - len(rows), what, f"`GET runs?business_id={bid}&include_closed=true`")
        for r in rows:
            if kind == "run_started":
                out.append(_item(r["started_at"], kind, f"“{r['title']}” started ({_robot_words(r)})", run_id=r["id"]))
                continue
            t = f"“{r['title']}” ended: {r['status']}"
            if _private_run(r["role"]):
                pass
            elif r["signal"]:
                t += f" — {r['signal']}: {_scrub_clip(r['summary'] or r['signal_reason'], 200)}"
            elif r["status"] == "failed" and r["error"]:
                t += f" — {_scrub_clip(r['error'], 200)}"
            out.append(_item(r["ended_at"], kind, t, run_id=r["id"]))
    return out, more


def _task_changes(b: dict, since: float, upto: float) -> tuple[list[dict], list[str]]:
    """Questions and checklist items written or closed in the window (their updated_at: watch_tasks_updated)."""
    from . import registration
    bid = b["id"]
    rows = db.q("SELECT id, list, title, category, status, substr(answer, 1, 2000) answer, answered_by, created_by, created_at, "
                "updated_at FROM tasks WHERE business_id=? AND updated_at>? AND updated_at<=? AND "
                "list IN ('question','checklist') ORDER BY updated_at DESC LIMIT ?", (bid, since, upto, TASKS_MAX))
    more = _more_rows(_count("SELECT COUNT(*) n FROM tasks WHERE business_id=? AND updated_at>? AND updated_at<=? AND "
                             "list IN ('question','checklist')", (bid, since, upto)) - len(rows),
                      "question and checklist changes", f"`GET businesses/{bid}/tasks`") if len(rows) >= TASKS_MAX else []
    out = []
    for t in rows:
        q = t["list"] == "question"
        what, kind = ("Question", "question") if q else ("Checklist item", "checklist")
        if t["category"] in registration.PART_CATEGORIES:
            t.update(title=registration.WORDS["guest_part"], answer="")
        if _in(t["created_at"], since, upto):
            out.append(_item(t["created_at"], kind, f"{what} #{t['id']} from {_by(t['created_by'])}: "
                                                   f"“{_scrub_clip(t['title'], 200)}”", task_id=t["id"]))
        if t["status"] != "open" and t["updated_at"] != t["created_at"]:
            title = f"{what} #{t['id']} (“{_scrub_clip(t['title'], 120)}”)"
            if q and t["status"] == "answered":
                by = f" by {t['answered_by']}" if t.get("answered_by") else ""
                out.append(_item(t["updated_at"], "answer", f"{title} answered{by}: {_scrub_clip(t['answer'], 200)}",
                                 task_id=t["id"]))
                continue
            done = ("done" if t["status"] == "done" else "put away (dismissed)" if t["status"] == "dismissed"
                    else t["status"])
            out.append(_item(t["updated_at"], kind, f"{title} {done}", task_id=t["id"]))
    return out, more


def _fit_changes(b: dict, since: float, upto: float) -> tuple[list[dict], list[str]]:
    """Fits submitted in the window, and fits that finished in it (submitted at most ROW_WINDOW_S before) — both through fits_business (business_id, submitted_at)."""
    bid = b["id"]
    sub = db.q("SELECT id, engine, submitted_at FROM fits WHERE business_id=? AND submitted_at>? AND submitted_at<=? "
               "ORDER BY submitted_at DESC LIMIT ?", (bid, since, upto, FITS_MAX))
    more = _more_rows(_count("SELECT COUNT(*) n FROM fits WHERE business_id=? AND submitted_at>? AND submitted_at<=?",
                             (bid, since, upto)) - len(sub), "P34 fits submitted",
                      f"`GET businesses/{bid}/fits`") if len(sub) >= FITS_MAX else []
    fin_sql = ("FROM fits WHERE business_id=? AND submitted_at>? AND status IN ('done','failed') AND "
               "COALESCE(changed_at, updated_at)>? AND COALESCE(changed_at, updated_at)<=?")
    fin_args = (bid, since - ROW_WINDOW_S, since, upto)
    fin = db.q("SELECT id, status, error_code, canceled_by, COALESCE(changed_at, updated_at) ended " + fin_sql
               + " ORDER BY submitted_at DESC LIMIT ?", (*fin_args, FITS_MAX))
    if len(fin) >= FITS_MAX:
        more += _more_rows(_count("SELECT COUNT(*) n " + fin_sql, fin_args) - len(fin), "P34 fits finished",
                           f"`GET businesses/{bid}/fits`")
    out = [_item(f["submitted_at"], "fit", f"P34 fit {f['id']} submitted ({f['engine']})", fit_id=f["id"]) for f in sub]
    for f in fin:
        t = f"P34 fit {f['id']} {f['status']}"
        if f["error_code"]:
            t += f" ({f['error_code']})"
        if f["canceled_by"]:
            t += f" — cancelled by {'the member' if f['canceled_by'] == 'member' else f['canceled_by']}"
        out.append(_item(f["ended"], "fit", t, fit_id=f["id"]))
    return out, more


def _menu_changes(b: dict, since: float, upto: float) -> tuple[list[dict], list[str]]:
    """Menus opened or moved in the window (their updated_at: watch_menus_updated)."""
    from . import menus
    bid = b["id"]
    rows = db.q("SELECT id, seq, status, phase, phases, trigger_label, note, error, created_at, updated_at FROM menus "
                "WHERE business_id=? AND updated_at>? AND updated_at<=? ORDER BY updated_at DESC LIMIT ?",
                (bid, since, upto, MENUS_MAX))
    more = _more_rows(_count("SELECT COUNT(*) n FROM menus WHERE business_id=? AND updated_at>? AND updated_at<=?",
                             (bid, since, upto)) - len(rows), "menu changes",
                      f"`GET businesses/{bid}/menus`") if len(rows) >= MENUS_MAX else []
    out = []
    for m in rows:
        if _in(m["created_at"], since, upto):
            out.append(_item(m["created_at"], "menu", f"Menu #{m['seq']} opened"
                             + (f" — {_clip(m['trigger_label'], 120)}" if m["trigger_label"] else ""),
                             menu_id=m["id"], seq=m["seq"]))
        if m["updated_at"] != m["created_at"]:
            t = menus._label(m)
            why = m["error"] or m["note"]
            if why and m["status"] in menus.CLOSED:
                t += f" — {_scrub_clip(why, 200)}"
            out.append(_item(m["updated_at"], "menu", t, menu_id=m["id"], seq=m["seq"]))
    return out, more


def _portfolio_changes(b: dict, since: float, upto: float) -> tuple[list[dict], list[str]]:
    """Portfolios proposed or moved in the window — this business's own, through watch_trades_updated (business_id, updated_at), whatever other businesses proposed meanwhile."""
    from . import portfolio
    bid = b["id"]
    rows = db.q("SELECT id, status, title, meta, committed_at, created_at, updated_at FROM trades WHERE business_id=? "
                "AND updated_at>? AND updated_at<=? ORDER BY updated_at DESC LIMIT ?", (bid, since, upto, TRADES_MAX))
    more = _more_rows(_count("SELECT COUNT(*) n FROM trades WHERE business_id=? AND updated_at>? AND updated_at<=?",
                             (bid, since, upto)) - len(rows), "portfolio changes",
                      f"`GET businesses/{bid}/portfolios`") if len(rows) >= TRADES_MAX else []
    out = []
    for t in rows:
        if _in(t["created_at"], since, upto):
            out.append(_item(t["created_at"], "portfolio", f"Portfolio #{t['id']} proposed"
                             + (f" — {_clip(t['title'], 160)}" if t["title"] else ""), portfolio_id=t["id"]))
        if t["updated_at"] != t["created_at"]:
            out.append(_item(t["updated_at"], "portfolio", f"Portfolio #{t['id']}: {portfolio.status_label(t)}",
                             portfolio_id=t["id"]))
    return out, more


def _collector_changes(b: dict, since: float, upto: float) -> tuple[list[dict], list[str]]:
    bid = b["id"]
    rows = db.q("SELECT id, name, failures, last_exit, last_at FROM collectors WHERE business_id=? AND failures>0 AND "
                "last_at>? AND last_at<=? ORDER BY last_at DESC LIMIT ?", (bid, since, upto, COLLECTORS_MAX))
    more = _more_rows(_count("SELECT COUNT(*) n FROM collectors WHERE business_id=? AND failures>0 AND last_at>? AND "
                             "last_at<=?", (bid, since, upto)) - len(rows), "collector failures",
                      f"`GET businesses/{bid}/collectors`") if len(rows) >= COLLECTORS_MAX else []
    return [_item(c["last_at"], "collector", f"Collector “{c['name']}” failed (exit {c['last_exit']}) — "
                                            f"{_plural(int(c['failures']), 'failure')} in a row", collector_id=c["id"])
            for c in rows], more


def _note_changes(b: dict, since: float, upto: float) -> tuple[list[dict], list[str]]:
    """Notes added, read and withdrawn in the window — the newest NOTES_STATUS_MAX of each status, through (business_id, status, id)."""
    bid = b["id"]
    out: list[dict] = []
    more: list[str] = []
    for st in ("pending", "delivered", "withdrawn"):
        rows = _note_rows(bid, "n.status=?", (st,), NOTES_STATUS_MAX)
        listed = 0
        for n in rows:
            hit = False
            if _in(n["created_at"], since, upto):
                hit = True
                out.append(_item(n["created_at"], "note", f"Note #{n['id']} for the robot from {n['by']}: "
                                                         f"“{_scrub_clip(n['text'], 160)}”", note_id=n["id"]))
            if _in(n["delivered_at"], since, upto):
                hit = True
                out.append(_item(n["delivered_at"], "note", f"Note #{n['id']} {_read_words(n)}", note_id=n["id"],
                                 run_id=n["delivered_run"]))
            if _in(n["withdrawn_at"], since, upto):
                hit = True
                out.append(_item(n["withdrawn_at"], "note",
                                 f"Note #{n['id']} withdrawn by {n['withdrawn_by'] or 'the member'}", note_id=n["id"]))
            listed += hit
        if len(rows) >= NOTES_STATUS_MAX:
            more += _more_rows(_count(
                "SELECT COUNT(*) n FROM robot_notes WHERE business_id=? AND status=? AND ((created_at>? AND "
                "created_at<=?) OR (delivered_at>? AND delivered_at<=?) OR (withdrawn_at>? AND withdrawn_at<=?))",
                (bid, st, since, upto, since, upto, since, upto)) - listed, "note changes",
                f"`GET businesses/{bid}/notes`")
    return out, more


SKIPPED_KINDS = ("usage", "state", "reasoning", "instruction")
_SKIP_SQL = "kind NOT IN (" + ",".join(f"'{k}'" for k in SKIPPED_KINDS) + ")"
FIRST_MARGIN_S = 60


def _event_id_before(ts: float, max_eid: int) -> int:
    lo, hi = 0, max_eid
    target = ts - FIRST_MARGIN_S
    while lo < hi:
        mid = (lo + hi + 1) // 2
        r = db.q1("SELECT id, ts FROM events WHERE id>=? ORDER BY id LIMIT 1", (mid,))
        if r and float(r["ts"]) <= target:
            lo = min(int(r["id"]), hi)
        else:
            hi = mid - 1
    return lo


def _event_changes(bid: str, after: int, max_eid: int, since: float, first: bool) -> tuple[list[dict], dict]:
    if first:
        after = max(after, _event_id_before(since, max_eid))
    rows = db.q("SELECT id, run_id, ts, kind, substr(text, 1, ?) text, "
                "CASE WHEN kind IN ('tool','output','user') THEN data END data FROM events "
                f"WHERE business_id=? AND id>? AND id<=? AND {_SKIP_SQL} ORDER BY id DESC LIMIT ?",
                (EVENT_TEXT_READ, bid, after, max_eid, EVENTS_SCAN))
    cut = False
    if len(rows) >= EVENTS_SCAN:
        older = db.q1(f"SELECT id, ts FROM events WHERE business_id=? AND id>? AND id<? AND {_SKIP_SQL} "
                      "ORDER BY id DESC LIMIT 1", (bid, after, rows[-1]["id"]))
        cut = bool(older) and (not first or float(older["ts"]) > since)
    if first:
        rows = [r for r in rows if float(r["ts"]) > since]
    scan = {"read": len(rows), "cut": cut, "from": rows[-1]["ts"] if rows else None}
    runs = _run_kinds({r["run_id"] for r in rows if r["run_id"]})
    out: list[dict] = []
    counts: dict[str, dict] = {}
    plan = None
    for e in reversed(rows):
        k, text, rid = e["kind"], e["text"] or "", e["run_id"]
        run = runs.get(rid) or {}
        if k in SKIPPED_KINDS:
            continue
        if k not in ("command", "output", "file_change") and _private_run(run.get("role")):
            continue
        if k in ("command", "output", "file_change") or (k == "tool" and not _hcb_tool(e)):
            c = counts.setdefault(rid or "", {"at": e["ts"], "commands": 0, "failed": 0, "files": 0, "tools": 0})
            c["at"] = e["ts"]
            if k == "command":
                c["commands"] += 1
            elif k == "output":
                code = (db.jload(e["data"], {}) or {}).get("exit_code") if e["data"] else None
                c["failed"] += int(isinstance(code, int) and code != 0)
            elif k == "file_change":
                c["files"] += 1
            else:
                c["tools"] += 1
            continue
        if k == "plan":
            plan = e
            continue
        if k == "message":
            out.append(_item(e["ts"], "robot", _later(text, MESSAGE_CLIP), run_id=rid))
        elif k == "tool":
            out.append(_item(e["ts"], "hcb", _later(text, LINE_CLIP), run_id=rid))
        elif k == "supervisor":
            if not STAGE_EVENT_RE.match(text):
                out.append(_item(e["ts"], "supervisor", _later(text, LINE_CLIP), run_id=rid))
        elif k == "system":
            if not RUN_LIFECYCLE_RE.match(text):
                out.append(_item(e["ts"], "system", _later(text, LINE_CLIP), run_id=rid))
        elif k == "user":
            data = db.jload(e["data"], {}) if e["data"] else {}
            if (isinstance(data, dict) and data.get("note")) or run.get("kind") in ROBOT_KINDS \
                    or ANSWER_EVENT_RE.match(text):
                continue
            out.append(_item(e["ts"], "member", _later(text, LINE_CLIP), run_id=rid))
        else:
            out.append(_item(e["ts"], k, _later(text, LINE_CLIP), run_id=rid))
    if plan:
        out.append(_item(plan["ts"], "plan", _scrub_clip(plan["text"], PLAN_CLIP), run_id=plan["run_id"]))
    for rid, c in counts.items():
        t = _activity_words(runs.get(rid), c)
        if t:
            out.append(_item(c["at"], "activity", t, run_id=rid or None))
    return out, scan


def _hcb_tool(e: dict) -> bool:
    """A robot's `hcb` call (agent_api._emit tags them), not one of its runtime's own tools."""
    data = db.jload(e.get("data"), {}) if e.get("data") else {}
    if isinstance(data, dict) and data.get("hcb"):
        return True
    return not RUNTIME_TOOL_RE.match(e.get("text") or "")


def _run_kinds(ids: set[str]) -> dict[str, dict]:
    out: dict[str, dict] = {}
    ids_l = sorted(ids)
    for i in range(0, len(ids_l), 500):
        chunk = ids_l[i:i + 500]
        for r in db.q(f"SELECT id, kind, role, title FROM runs WHERE id IN ({_marks(len(chunk))})", chunk):
            out[r["id"]] = r
    return out


def _activity_words(run: dict | None, c: dict) -> str:
    if (run or {}).get("kind") == "scheduler":
        n = c["commands"]
        return (f"Collectors and monitors ran {_plural(n, 'time')}" + (f" ({c['failed']} failed)" if c["failed"] else "")
                if n else "")
    bits = []
    if c["commands"]:
        bits.append(f"ran {_plural(c['commands'], 'command')}" + (f" ({c['failed']} failed)" if c["failed"] else ""))
    if c["files"]:
        bits.append(f"changed {_plural(c['files'], 'file')}")
    if c["tools"]:
        bits.append(f"made {_plural(c['tools'], 'other tool call')}")
    if not bits:
        return ""
    who = f"“{run['title']}”" if run else "The robot"
    return f"{who}: " + ", ".join(bits)



def _robots(b: dict, active: list[dict], now: float) -> list[dict]:
    from . import codex_runner
    compact = codex_runner.compact_tokens()
    from . import orchestrator
    try:
        wait = orchestrator.robot_wait(b["id"], active)
    except Exception:
        wait = None
    out = []
    for r in sorted(active, key=lambda r: (r["kind"] != "main", r["created_at"])):
        last = db.q1("SELECT kind, text, ts FROM (SELECT kind, substr(text, 1, ?) text, ts, id FROM events WHERE "
                     "run_id=? ORDER BY id DESC LIMIT ?) WHERE kind IN ('plan','message') ORDER BY id DESC LIMIT 1",
                     (EVENT_TEXT_READ, r["id"], RUN_LAST_SCAN))
        tail = db.q1("SELECT id FROM events WHERE run_id=? ORDER BY id DESC LIMIT 1 OFFSET ?", (r["id"], TAIL_EVENTS))
        quiet = now - float(r["last_event_at"] or r["started_at"] or r["created_at"] or now)
        out.append({"run_id": r["id"], "title": r["title"], "kind": r["kind"], "role": r.get("role") or "",
                    "status": r["status"], "created_at": r["created_at"], "started_at": r["started_at"],
                    "runtime": r.get("runtime") or "", "model": r.get("model") or "",
                    "context_label": codex_runner.context_label(r, compact),
                    "last": {"kind": last["kind"], "text": _scrub_clip(last["text"], MESSAGE_CLIP), "at": last["ts"]}
                    if last and not _private_run(r.get("role")) else None,
                    "silent_s": int(quiet) if r["status"] == "running" else None,
                    "queued_s": int(now - float(r["created_at"] or now)) if r["status"] == "queued" else None,
                    "waits": wait["why"] if wait and r["status"] == "queued" else None,
                    "wait_kind": wait["kind"] if wait and r["status"] == "queued" else None,
                    "events_url": f"runs/{r['id']}/events?after=0",
                    "events_tail_url": f"runs/{r['id']}/events?after={int(tail['id']) if tail else 0}"})
    return out


def _last_runs(bid: str, since: float, upto: float, first: bool) -> list[dict]:
    cols = ("id, kind, role, title, status, signal, signal_reason, substr(summary, 1, 4000) summary, "
            "substr(error, 1, 4000) error, started_at, ended_at, cost_usd")
    marks = _marks(len(ROBOT_KINDS))
    if first:
        rows = db.q(f"SELECT {cols} FROM runs WHERE business_id=? AND kind IN ({marks}) AND status NOT IN "
                    "('queued','running') ORDER BY created_at DESC LIMIT ?", (bid, *ROBOT_KINDS, LAST_RUNS_FIRST))
    else:
        rows = db.q(f"SELECT {cols} FROM runs WHERE business_id=? AND ended_at>? AND ended_at<=? AND kind IN "
                    f"({marks}) ORDER BY ended_at DESC LIMIT ?", (bid, since, upto, *ROBOT_KINDS, LAST_RUNS_MAX))
    for r in rows:
        if line := _private_run(r["role"]):
            r.update(summary=line, signal_reason=None, error=line if r["error"] else None)
    return [{"run_id": r["id"], "title": r["title"], "kind": r["kind"], "role": r["role"] or "", "status": r["status"],
             "signal": r["signal"], "signal_reason": _scrub_clip(r["signal_reason"], 200) or None,
             "summary": _scrub_clip(r["summary"], SUMMARY_CLIP) or None,
             "error": _scrub_clip(r["error"], LINE_CLIP) if r["status"] == "failed" and r["error"] else None,
             "started_at": r["started_at"], "ended_at": r["ended_at"], "cost": round(float(r["cost_usd"] or 0), 4),
             "events_url": f"runs/{r['id']}/events?after=0"} for r in rows]


AMOUNT_RE = re.compile(r"[$€£]\s?\d[\d.,]*|\b\d[\d.,]*\s?[$€£]"
                       r"|\b\d[\d.,]*\s?(?:USD|EUR|GBP|euros?|dollars?|credits?)\b|\b(?:USD|EUR|GBP)\s?\d[\d.,]*",
                       re.I)
_OBJ = r"(?:the|a|an|this|that|these|those|my|our|its|their|it|them|more|some|all|now|for|\d+|[$€£])"
SPEND_RE = re.compile(
    r"\b(?:buy|buys|buying|purchas(?:e|es|ing)|pay|pays|paying|fund|funds|funding|deposit|deposits|depositing)\s+"
    + _OBJ + r"(?![\w])"
    r"|\bpaid (?:plans?|tiers?|versions?|subscriptions?|accounts?|apis?|access|feeds?|data|services?|options?|seats?|"
    r"licen[cs]es?)\b"
    r"|\bsubscri(?:be|bes|bed|bing|ptions?)\b|\btop(?:s|ped|ping)?[ -]up\b"
    r"|\b(?:plac(?:e|es|ed|ing)|commit(?:s|ted|ting)?) (?:(?:a|an|the|this|that|these|those|my|our|its|\d+) )?"
    r"(?:\w+ )?(?:orders?|bids?|trades?)\b"
    r"|\border(?:ing)? (?:the|these|those|it|them|all|\d+)\b"
    r"|\bs(?:ell|ells|elling|old) (?:(?:the|a|an|this|that|these|those|my|our|its|all) )?(?:\w+ )?positions?\b", re.I)
_SPEND_TAIL = re.compile(r"\s+(?:the|a|an|this|that|these|those|my|our|its|their|it|them|more|some|all|now|for|"
                         r"\d+|[$€£])$", re.I)
COSTS_RE = re.compile(r"[$€£]|\b(?:credits?|charged?|charges|charging|budgets?|capital|prices?|pricing|costs?|costing|"
                      r"spend|spends|spending|spent|risks?|risking|position[- ]sizes?|leverage[ds]?|stakes?|limits?|"
                      r"fees?|pay|pays|paying|payments?|paid|funds?|funding|funded|deposits?|withdrawals?|payouts?|"
                      r"wallets?|buy|buying|purchases?|subscriptions?|money|cash|invest|investing|investments?)\b",
                      re.I)
MONEY_CATEGORIES = {"robot_stuck": "the senior robot's offer (it is paid in credits)",
                    "registration": "a registration", "execution": "an execution step (placing orders)",
                    "autopilot_consent": "whether the robot may pay carts in its browser (the member's consent)",
                    "fit_submission": "whether to send a P34 fit again that P34 may already be billing",
                    "prediction_recalculation": "a new menu and paid P34 recalculation of an earlier prediction",
                    "test_trade": "the offer of a test trade (one trade of the member's money, their yes every time)",
                    "exit": "whether the exit service that changes prices and sells on the venue runs again"}
EXIT_ACT_TRIGGER = ("whether a sale the exit service sent went through on the venue (the member's money: only they can "
                    "say what the venue shows)")
ANSWER_BY = {
    "credential": ("member", "The member's: a credential — they save it on the Passwords & Keys page; never answer it with a "
                             "value"),
    "money": ("member", "The member's: it spends money (an amount, a payment, a purchase, a subscription, an order) or "
                        "is about a portfolio, a menu, a registration, an execution step or the senior robot's paid "
                        "offer — ask them; never decide an amount, a payment or a paid step yourself"),
    "handoff": ("member", "The member's: the robot handed them the browser — they finish the step there and give it "
                          "back"),
    "session": ("member", "The member's: the robot needs them in its browser for a step only they can do (a login, "
                          "2FA, a CAPTCHA, a consent) — they press “Start the browser session” in the app when they "
                          "are at the screen and have a few minutes; tell them, never answer it"),
    "runtime": ("member", "The member's: the robots' agent cannot run — they fix its sign-in or plan on the Agents "
                          "page, or choose another agent"),
    "robot_model": ("member", "The member's: the business's robot model needs a paid plan — they choose another robot "
                              "model (its Settings tab) or their plan; it decides what the robots cost"),
    "market_update": ("member", "The member's: whether to merge a new version of the business's market — merging runs a "
                                "side robot (robot tokens) and changes its kit and data; tell them, never answer it"),
    "p34_context_mode": ("member", "The member's: whether P34 fits keep sending the whole history at every menu (their "
                                   "switch “Always send full fits”) — tell them, never answer it"),
    "costs": ("member_or_agent", "Yours with care: it mentions prices or costs — answer only what the member already "
                                 "decided (their answers, the description, instructions.decisions); a new decision, "
                                 "and any amount or paid step, is theirs: ask them"),
    "decision": ("member_or_agent", "Yours to answer with only what the member already decided (their answers, the "
                                    "description, instructions.decisions) — a new decision is theirs: ask them"),
    "line_item": ("member", "The member's: the robot's proposed decision line item changes what every menu decides — "
                            "they apply it or keep theirs (this question's options, or the Market tab); never answer "
                            "it yourself"),
    "description": ("member", "The member's: the robot's proposed business description is what P34 compiles the "
                              "economics from — they apply it or keep the current one (this question's options, or "
                              "the Market tab); never answer it yourself"),
    "instrument": ("member", "The member's: the business's instrument — whether the robot re-picks a route HyperC's "
                             "models do not support yet (a rebuild of the market, or keeping it), or how a "
                             "discrepancy between the business and its instrument ends (the instrument changes to "
                             "match the business, or the business is rebuilt to follow it); tell them, never answer "
                             "it"),
    "competition": ("member", "The member's: how the business deals with competition — the mode its outcomes and "
                              "repricer follow, or a relabel with the share its own trades measured"),
    "cost_structure": ("member", "The member's: how a discrepancy between the business and its cost structure ends — the "
                                 "table changes to match the business, the business is rebuilt to follow it (the menus "
                                 "re-assembled before the next fit), or both stay; tell them, never answer it"),
    "risk": ("member", "The member's: how much risk the business takes — which outcomes P34 learns from, how sure the "
                       "model must be, how much is bought; tell them, never answer it"),
    "process": ("member", "The member's: how the business carries out its trades — a partner, its terms, a first "
                          "message, a payment; tell them, never answer it"),
    "investigation": ("member", "The member's: how the business goes on after P34 found no profitable trade — waiting, "
                                "buying data, a variant, pausing; tell them, never answer it"),
    "applicability": ("member", "The member's: a decision about the business's design or risk — a failing P34 "
                                "applicability check (going ahead anyway, or what to change) — tell them; never "
                                "answer or accept it yourself"),
    "outcome_choice": ("member_or_agent", "Yours or the member's: what P34 is sent of the outcomes the app's audit found "
                                          "a problem with (keep them, leave a method blank, fit from the split on, or "
                                          "have the robot rework it; the one the app recommends is marked) — "
                                          "answer only with what the member already decided; a new decision is "
                                          "theirs: ask them. The member is told of your answer"),
    "label_issue": ("member", "The member's: whether a senior review's finding about the outcomes is accepted as it "
                              "stands — only they accept it, by its number; tell them, never answer it"),
    "ugs_health": ("member", "The member's: their own service is failing its health check — they restart it, ask "
                             "the service builder to fix it, or stop it (Services page); tell them, never answer it"),
    "member_task": ("member", "The member's: {what} — only they decide it, on this task; tell them, never answer it"),
    "browser_link": ("member", "The member's: whether to install Browser Link on their own computer (free) or use paid "
                               "browsing for the sites that block HyperC's browsers — tell them, never answer it, and "
                               "never connect a computer"),
    "access": ("member", "The member's: how the robots reach a site that blocks HyperC's browsers — their own computer "
                         "(free, Browser Link) or a paid route — tell them, never answer it"),
}
MONEY_CATEGORIES["ugs_trust"] = "whether the business may use another member's service (its calls charge the member's " \
                                "wallet)"


ANSWER_REFUSED = ("This question is the member's — {why} — tell the member; they answer it in the app. You answer only "
                  "the questions that are yours (the digest's `answer_by`), with what the member already decided.")
_REFUSED_WHY = {"credential": "a credential ({trigger}): they save it on the Passwords & Keys page, never as a typed answer",
                "money": "{trigger}",
                "handoff": "the robot handed them the browser: they finish the step there and give it back",
                "session": "the robot waits for them in its browser: they start the session in the app when they are "
                           "at the screen",
                "runtime": "the robots' agent cannot run: they fix it in Settings → Agents or choose another",
                "applicability": "{trigger}: only they decide whether P34 fits this business anyway, or what changes",
                "market_update": "{trigger}: only they decide whether to merge it, put it off or skip it",
                "p34_context_mode": "{trigger}: only they switch it on or off",
                "label_issue": "{trigger}",
                "browser_link": "{trigger}: only they install it on their computer, or choose paid browsing",
                "access": "{trigger}: only they choose their own computer or a paid route"}


CART_RE = re.compile(r"\b(?:carts?|baskets?|portfolios?)\b", re.I)
_TRADE_DATA = (r"(?<!past )(?<!executed )(?<!historical )(?<!observed )(?<!previous )(?<!zero )(?<!recent )"
               r"(?<!realized )(?<!realised )(?<!filled )(?<!no )(?<!no-)(?<!no_)")
_TRADE_OBJ = (r"(?:(?:the|this|that|these|those|its|our|my|today's|tonight's|menu\s*#?\d+'s|P34's|all|both|\d+)\s+)*"
              r"(?:[\w-]+\s+)?" + _TRADE_DATA +
              r"(?:trades?|carts?|orders?(?:\s+sheets?)?|picks|selections?|portfolios?)\b(?![-\w])"
              r"(?!\s+(?:columns?|tables?|history|tape|data|feeds?|logs?|counts?|rows?|volumes?|prices?|costs?|times?|"
              r"fields?|features?|windows?)\b)")
TRADE_ACTION_RE = re.compile(
    r"\b(?:place|skip|approve|size|execute|propose|build|fund|cancel|confirm|submit|commit|buy|trim|split|cap|reduce|"
    r"increase|drop\s+\d+\s+\w+\s+from|go\s+ahead\s+with|proceed\s+with|go\s+into|put\s+into|add\s+to|"
    r"remove\s+from|go\s+with|pay\s+for)\b[^.?!;]{0,30}?" + _TRADE_OBJ
    + r"|\b(?:execute|skip|place|trade)\s+(?:this\s+|the\s+)?menu\b", re.I)
_DECIDE = r"(?:execute|trade|place|buy)"
DECISION_RE = re.compile(
    r"^\W*(?:execute|trade|place|buy|proceed|go\s+ahead)\b"
    r"|\b(?:should|shall|can|may)\s+I\s+(?:go\s+ahead\s+and\s+)?" + _DECIDE + r"\b"
    r"|\bdo\s+you\s+want\s+me\s+to\s+" + _DECIDE + r"\b"
    r"|\b" + _DECIDE + r"\s+(?:it|them|now|anyway|all)\b"
    r"|\b(?:" + _DECIDE + r"|go\s+ahead|proceed)\b[^.?!]{0,40}\bor\s+(?:skip|wait)\b"
    r"|\bwhich\b[^.?!]{0,40}\bshould\s+I\s+(?:execute|trade|buy)\b", re.I)
GO_AHEAD_RE = re.compile(r"\b(?:go\s+ahead|proceed|place\s+(?:it|them)|do\s+it|buy\s+(?:it|them))\b", re.I)
TRADE_NOUN_RE = re.compile(r"\b" + _TRADE_DATA + r"(?:trades?|carts?|orders?|picks|portfolios?)\b(?![-\w])"
                           r"(?!\s+(?:columns?|tables?|history|tape|data|feeds?|logs?|counts?)\b)", re.I)
TRADE_SPEND_RE = re.compile(
    r"\b(?:buy|buys|buying|fund|funds|funding|deposit|deposits|depositing)\s+" + _OBJ + r"(?![\w])"
    r"|\btop(?:s|ped|ping)?[ -]up\b"
    r"|\bs(?:ell|ells|elling|old) (?:(?:the|a|an|this|that|these|those|my|our|its|all|\d+) )?(?:\w+ )?positions?\b",
    re.I)
_SENTENCE_END = re.compile(r"(?<=[.!?])(?<!e\.g\.)(?<!i\.e\.)(?<!vs\.)(?<!approx\.)(?<!etc\.)(?<!cf\.)(?<!\bno\.)"
                           r"\s+(?=[A-Z0-9“\"'(])")
PAID_FIT_RE = re.compile(r"\bfit (?:it |this (?:menu )?|the menu )?now\b|\bpaid (?:P34 )?fits?\b", re.I)


def asked_sentences(title: str) -> list[str]:
    text = re.sub(r"(?<![.!?:])[ \t]*\n\s*", " ", title.strip())
    parts = [x[:x.rindex("?") + 1] for x in _SENTENCE_END.split(text) if "?" in x]
    return parts or [text]


def asked_sentence(title: str) -> str:
    """The first sentence the question asks (asked_sentences)."""
    return asked_sentences(title)[0]


def first_sentence(text: Any) -> str:
    s = re.sub(r"(?<![.!?:])[ \t]*\n\s*", " ", str(text or "").strip())
    return " ".join(_SENTENCE_END.split(s, 1)[0].split("\n", 1)[0].split())


def _trade_action(parts: list[str], context: str) -> str | None:
    for part in parts:
        if m := TRADE_ACTION_RE.search(part):
            return " ".join(m.group(0).split())[:60]
        if (m := DECISION_RE.search(part)) and not ("trade" in m.group(0).lower() and re.search(r"\bmarkets?\b", part,
                                                                                              re.I)):
            return " ".join(m.group(0).split())[:60]
        if (m := GO_AHEAD_RE.search(part)) and TRADE_NOUN_RE.search(context):
            return " ".join(m.group(0).split())
    return None


def menu_trade_trigger(t: dict) -> str:
    holds = t.get("holds") or ""
    if holds == "trade":
        return "the robot said its answer holds the menu's trade — placing it is the member's money"
    if holds in ("robot", "nothing"):
        return ""
    opts = t.get("options") or []
    if isinstance(opts, str):
        opts = db.jload(opts, []) or []
    opts = [str(o) for o in opts if isinstance(o, (str, int, float))]
    title = str(t.get("title") or "")
    said = " ".join([title, *opts])
    word = (m.group(0).lower() if (m := CART_RE.search(said)) else
            _trade_action([*asked_sentences(title), *opts], said))
    if word:
        return f"it is about the menu's trade (“{word}”) — placing it is the member's money"
    if m := AMOUNT_RE.search(said):
        return f"it names an amount: {m.group(0).strip()}"
    if m := TRADE_SPEND_RE.search(said):
        return f"it asks to spend money on it (“{_SPEND_TAIL.sub('', m.group(0).strip())}”)"
    return ""


def _said(t: dict) -> str:
    opts = t.get("options") or []
    if isinstance(opts, str):
        opts = db.jload(opts, []) or []
    return " ".join([str(t.get("title") or ""), str(t.get("body") or ""), *(str(o) for o in opts)])


MENU_MONEY = "it is about a menu (its picks and its cart are the member's money)"
HOLDS_TRADE = "the robot said its answer holds a trade — placing it is the member's money"


def _options(t: dict) -> list[str]:
    opts = t.get("options") or []
    if isinstance(opts, str):
        opts = db.jload(opts, []) or []
    return [str(o) for o in opts if isinstance(o, (str, int, float))]


def answer_rule(t: dict) -> dict:
    cat = t.get("category") or ""
    ref = str(t.get("ref") or "")
    said = _said(t)
    if t.get("vault_name") or cat == "vault":
        why, trigger = "credential", (f"the Vault entry “{t['vault_name']}”" if t.get("vault_name") else "a credential")
    elif cat == "browser_handoff":
        why, trigger = "handoff", "the browser hand-off"
    elif cat == "browser_session":
        why, trigger = "session", "the browser session the robot waits for"
    elif cat == "agent_runtime":
        why, trigger = "runtime", "the robots' agent"
    elif cat == "robot_model":
        why, trigger = "robot_model", "the business's robot model"
    elif cat == "market_update":
        why, trigger = "market_update", "the market's new version (merging it runs a paid side robot)"
    elif cat == "instrument":
        why, trigger = "instrument", ("the business's instrument (a route HyperC does not support yet, or a "
                                       "discrepancy between the business and its instrument)")
    elif cat == "cost_structure":
        why, trigger = "cost_structure", "the business's cost structure (a discrepancy the member resolves)"
    elif cat == "competition":
        why, trigger = "competition", "how the business deals with competition (the share of the market's sales)"
    elif cat == "risk":
        why, trigger = "risk", "the business's risk strategy (how much risk it takes)"
    elif cat == "process":
        why, trigger = "process", "how the business carries out its trades (a partner, its terms, a step)"
    elif cat == "investigation":
        why, trigger = "investigation", "how the business goes on after P34 found no profitable trade"
    elif cat == "line_item_proposal":
        why, trigger = "line_item", "the robot's proposed decision line item"
    elif cat == "description_proposal":
        why, trigger = "description", "the robot's proposed business description"
    elif cat == "outcome_choice":
        why, trigger = "outcome_choice", "what P34 is sent of the outcomes the app's audit found a problem with"
    elif cat == "p34_context_mode":
        why, trigger = "p34_context_mode", "the member's “Always send full fits” (P34's context cache)"
    elif cat == "ugs_health":
        why, trigger = "ugs_health", "the member's own service failing its health check"
    elif cat in member_tasks.CATEGORIES:
        why, trigger = "member_task", member_tasks.trigger(cat)
    elif cat == "exit" and ref.startswith("exit-act:"):
        why, trigger = "money", f"it is {EXIT_ACT_TRIGGER}"
    elif cat == "browser_link":
        why, trigger = "browser_link", "the offer of Browser Link (a program for the member's own computer)"
    elif cat == "browser_access":
        why, trigger = "access", "how the robots reach a site that blocks HyperC's browsers"
    elif (tid := _cart_of(t)) is not None:
        why, trigger = "money", f"it is about portfolio #{tid}'s cart (placing it is the member's money)"
    elif cat in MONEY_CATEGORIES:
        why, trigger = "money", f"it is {MONEY_CATEGORIES[cat]}"
    elif cat == "outcomes" and (lab := _labels_rule(t)):
        why, trigger = lab
    elif cat == "applicability" and (ap := _applicability_rule(t)):
        why, trigger = ap
    elif ref.startswith("portfolio:"):
        why, trigger = "money", f"it is about portfolio #{ref.split(':', 1)[1]} (placing it is the member's money)"
    elif ref.startswith("menu:") and t.get("holds") not in ("nothing", "robot"):
        why, trigger = "money", MENU_MONEY if t.get("holds") != "trade" else HOLDS_TRADE
    elif ref.startswith("menu:") and (m := CART_RE.search(" ".join([str(t.get("title") or ""), *_options(t)]))):
        why, trigger = "money", f"it is about the menu's {m.group(0).lower()} (placing it is the member's money)"
    elif t.get("holds") == "trade":
        why, trigger = "money", HOLDS_TRADE
    elif m := AMOUNT_RE.search(said):
        why, trigger = "money", f"it names an amount: {m.group(0).strip()}"
    elif m := SPEND_RE.search(said):
        why, trigger = "money", f"it asks to spend money (“{_SPEND_TAIL.sub('', m.group(0).strip())}”)"
    elif m := PAID_FIT_RE.search(said):
        why, trigger = "money", f"it asks for a paid P34 fit (“{m.group(0).strip()}”)"
    elif m := COSTS_RE.search(said):
        why, trigger = "costs", f"it mentions “{m.group(0).strip()}”"
    else:
        why, trigger = "decision", ""
    who, label = ANSWER_BY[why]
    if why == "member_task":
        label = label.format(what=trigger)
    return {"who": who, "why": why, "label": label, "trigger": trigger}


def _labels_rule(t: dict) -> tuple[str, str] | None:
    from . import labels
    return labels.answer_rule_of(t)


def _applicability_rule(t: dict) -> tuple[str, str] | None:
    from . import applicability
    return applicability.answer_rule_of(t)


def answer_by(t: dict) -> tuple[str, str, str]:
    """(who, why, label) for an open question — answer_rule's."""
    r = answer_rule(t)
    return r["who"], r["why"], r["label"]


def _cart_of(t: dict) -> int | None:
    from . import sizing
    return sizing.cart_question_of(t)


def answer_refusal(t: dict) -> str | None:
    r = answer_rule(t)
    if r["who"] != "member":
        return None
    return ANSWER_REFUSED.format(why=_REFUSED_WHY.get(r["why"], "{trigger}").format(trigger=r["trigger"]))


def _tasks(b: dict) -> dict:
    from . import task_views
    rows = db.q("SELECT * FROM tasks WHERE business_id=? AND list IN ('question','checklist') AND status='open' "
                "ORDER BY id DESC LIMIT ?", (b["id"], 4 * TASKS_SHOWN))
    rows = task_views.decorate(rows, businesses={b["id"]: b})
    qs = [t for t in rows if t["list"] == "question"]
    ck = [t for t in rows if t["list"] == "checklist"]
    qs.sort(key=lambda t: (not t.get("blocking"), t["id"]))
    ck.sort(key=lambda t: (not t.get("blocking"), t["id"]))
    questions = []
    for t in qs[:TASKS_SHOWN]:
        rule = answer_rule(t)
        who, why, label = rule["who"], rule["why"], rule["label"]
        no_call = bool(t.get("vault_name")) or answer_refusal(t) is not None
        questions.append({
            "id": t["id"], "title": _scrub(t["title"]), "body": _scrub_clip(t.get("body"), BODY_CLIP),
            "options": [_scrub(o) for o in t.get("options") or []], "created_by": _by(t.get("created_by")),
            "category": t.get("category") or "",
            "vault_name": t.get("vault_name") or None, "created_at": t.get("created_at"),
            "blocking": bool(t.get("blocking")), "wait": t.get("wait") or "", "wait_what": t.get("wait_what") or "",
            "wait_label": _scrub(t.get("wait_label")),
            "source": (t.get("source") or {}).get("label"), "answer_by": who, "answer_by_why": why,
            "answer_by_label": label, "answer_by_trigger": rule["trigger"],
            "answer": None if no_call else f"POST tasks/{t['id']}/answer {{\"answer\": \"…\"}}"
                                           + (" (or one of the options)" if t.get("options") else "")})
    checklist = [{"id": t["id"], "title": _scrub(t["title"]), "category": t.get("category") or "",
                  "created_at": t.get("created_at"), "blocking": bool(t.get("blocking")),
                  "wait_label": _scrub(t.get("wait_label")), "source": (t.get("source") or {}).get("label")}
                 for t in ck[:TASKS_SHOWN]]
    more = {}
    if len(qs) > TASKS_SHOWN or len(ck) > TASKS_SHOWN or len(rows) >= 4 * TASKS_SHOWN:
        more = {"text": f"More open tasks than shown — `GET businesses/{b['id']}/tasks?list=question` and "
                        f"`…?list=checklist` list them all"}
    return {"questions": questions, "checklist": checklist, "more": more.get("text")}



def _data(b: dict, s: dict, now: float) -> dict:
    from . import datastream
    ds = db.q1("SELECT reported, reported_at, measured_at, last_error FROM data_status WHERE business_id=?",
               (b["id"],)) or {}
    rep = db.jload(ds.get("reported"), {}) or {}
    srcs = [x for x in rep.get("sources") or [] if isinstance(x, dict)]
    cols = db.q("SELECT id, name, status, every_minutes, last_at, next_at, last_exit, failures, created_at, mem_held_at, "
                "substr(last_output, -?) tail FROM collectors WHERE business_id=? ORDER BY id LIMIT 100",
                (OUTPUT_READ, b["id"]))
    late = datastream.overdue(b, cols, now)
    failing = [{"id": c["id"], "name": c["name"], "failures": c["failures"], "last_exit": c["last_exit"],
                "last_at": c["last_at"], "output_tail": _scrub(c["tail"])[-OUTPUT_TAIL:]}
               for c in cols if int(c["failures"] or 0) > 0 and c["status"] == "active"]
    metrics = s.get("metrics") or {}
    return {
        "phase": rep.get("phase") or s.get("data_phase"), "summary": _scrub_clip(rep.get("summary"), LINE_CLIP) or None,
        "reported_at": ds.get("reported_at"), "measured_at": ds.get("measured_at"),
        "last_error": _scrub_clip(ds.get("last_error"), LINE_CLIP) or None,
        "sources": [{"name": _scrub_clip(x.get("name"), 120), "kind": x.get("kind"), "status": x.get("status"),
                     "rows": x.get("rows"), "error": _scrub_clip(x.get("error"), 200) or None}
                    for x in srcs[:SOURCES_SHOWN]],
        "sources_more": max(0, len(srcs) - SOURCES_SHOWN),
        "issues": [_scrub_clip(x, 200) for x in (rep.get("issues") or [])[:10] if isinstance(x, str)],
        "next_steps": [_scrub_clip(x, 200) for x in (rep.get("next_steps") or [])[:5] if isinstance(x, str)],
        "rows": {"history": s.get("history_rows"), "labeled": metrics.get("labeled_rows"),
                 "current_menu": s.get("current_rows")},
        "collectors": {"count": len(cols), "active": sum(1 for c in cols if c["status"] == "active"),
                       "paused": sum(1 for c in cols if c["status"] == "paused"), "failing": failing,
                       "overdue": [{"id": cid, "name": o["name"], "label": o["label"]} for cid, o in late.items()]},
    }


NO_LABELS = {"labels": None, "steps": None, "label_issues": None}


def _labels(b: dict) -> dict:
    from . import label_issues, labels
    c = labels.counts(b)
    if c and c.get("label") is not None:
        c = {**c, "label": _scrub_clip(c["label"], LINE_CLIP)}
    return {"labels": c,
            "steps": [{k: (_scrub_clip(s[k], LINE_CLIP) if k in ("label", "line") and s[k] is not None else s[k])
                       for k in ("n", "title", "state", "label", "line") if k in s} for s in labels.steps(b)],
            "label_issues": label_issues.counts(b["id"])}


APPLICABILITY_CLIP = 600


def _applicability(b: dict, now: float) -> dict:
    from . import applicability
    a = applicability.digest(b, now)

    def cut(v: Any, n: int = LINE_CLIP) -> Any:
        return (_scrub_clip(v, n) or None) if isinstance(v, str) else v

    for c in applicability.CHECKS:
        if isinstance(a.get(c), dict):
            a[c] = {k: cut(v) for k, v in a[c].items()}
    a["line"], a["required"] = cut(a.get("line")), cut(a.get("required"), APPLICABILITY_CLIP)
    if isinstance(a.get("gate"), dict):
        a["gate"] = {**a["gate"], "missing": cut(a["gate"].get("missing"), APPLICABILITY_CLIP)}
    if isinstance(a.get("waiting"), dict):
        a["waiting"] = {**a["waiting"], "title": cut(a["waiting"].get("title"), 200)}
    return a


AUDIT_CLIP = 600
PARAGRAPH_CLIP = 1500


def _audit(b: dict) -> dict | None:
    from . import outcome_audit
    a = outcome_audit.digest(b)
    if not isinstance(a, dict):
        return None
    if isinstance(a.get("why"), str):
        a["why"] = _scrub_clip(a["why"], LINE_CLIP)
    a["methods"] = [{**m, "id": _scrub_clip(m.get("id"), 80)} for m in a.get("methods") or []]
    if isinstance(a.get("split"), dict):
        a["split"] = {**a["split"], "menu": _scrub_clip(a["split"].get("menu"), 40)}
    fs = []
    for x in a.get("findings") or []:
        sc = _scrub_clip(x.get("scope"), 80)
        fs.append({**x, "id": f"{x.get('code')}:{sc}", "scope": sc, "text": _scrub_clip(x.get("text"), AUDIT_CLIP),
                   **({"brief": _scrub_clip(x["brief"], AUDIT_CLIP)} if x.get("brief") else {})})
    a["findings"] = fs
    a["watch"] = [{**t, "scope": _scrub_clip(t.get("scope"), 80), "line": _scrub_clip(t.get("line"), LINE_CLIP),
                   "why": _scrub_clip(t.get("why"), LINE_CLIP), "set_by": _scrub_clip(t.get("set_by"), 120)}
                  for t in a.get("watch") or [] if isinstance(t, dict)]
    return a


def _change(b: dict, since: float | None) -> dict | None:
    """The business change (business_change.digest): the waiting or running one with where it stands, and those that ended since the last check — null when the business never had one."""
    from . import business_change
    d = business_change.digest(b, since)
    if not d:
        return None
    for v in [d.get("active"), *(d.get("ended_since") or [])]:
        if v:
            v["summary"] = _scrub(v.get("summary"))
            v["line"] = _scrub(v.get("line"))
    return d


def _scheme(b: dict, now: float, since: float, first: bool) -> dict:
    """The scheme (scheme.digest): its state and line, and its steps only when it changed since the last check — every text scrubbed and cut again here (cart links were masked there)."""
    from . import scheme
    d = scheme.digest(b, now, since=since, first=first)

    def cut(v: Any, n: int = LINE_CLIP) -> Any:
        return (_scrub_clip(v, n) or None) if isinstance(v, str) else v

    d["line"], d["stale"], d["summary"] = cut(d.get("line")), cut(d.get("stale")), cut(d.get("summary"))
    d["warnings"] = [cut(w) for w in d.get("warnings") or []]
    if isinstance(d.get("steps"), list):
        d["steps"] = [{k: cut(v) for k, v in st.items()} for st in d["steps"]]
    return d


INSTRUMENT_WORDS = {
    "line": "{title} — route {route} ({shortname}) — {support}; {who}",
    "chosen": "chosen by {who}",
    "recorded": "recorded by {who}",
    "none_setup": "No instrument recorded yet — the robot chooses it in Discover with the authoring guide (the member "
                  "may choose one first on the Instrument tab)",
    "none_legacy": "No instrument recorded yet — this business started before instruments: the robot records the one "
                   "it already runs (recording never changes the business)",
    "violation": "not supported by HyperC's models yet, and the robot chose it — the member's question decides whether "
                 "the robot re-picks it",
    "kept": "not supported by HyperC's models yet — the member chose to keep it",
    "proposal": "The robot proposes {title} — route {route} ({shortname}) — the member applies it (their own click), "
                "opens it as a draft or dismisses it",
    "draft": "A draft waits: {title} — route {route} ({shortname}), by {who}",
    "draft_open": "A draft waits with no single route chosen yet, by {who}",
    "who": {"robot": "the robot", "member": "the member", "agent": "the member's agent",
            "definition": "the member's market definition", "copied": "a copy of another business"},
}


def _route_words(ins, route: Any) -> dict:
    """{route, shortname, title} of a route (its family's title), or the route as given when it is not one."""
    row = ins.resolve(route) if route else None
    fam = (ins.grammar().family(row["family"]) or {}) if row else {}
    return {"route": row["id"] if row else route, "shortname": row["shortname"] if row else None,
            "title": fam.get("title") or (row or {}).get("family") or route}


def _instrument(b: dict, now: float, since: float, first: bool) -> dict:
    from . import instrument as ins
    W = INSTRUMENT_WORDS
    bid = b["id"]
    cur = ins.current(bid)
    out: dict[str, Any] = {"state": "none", "route": None, "shortname": None, "title": None, "family": None,
                           "base": None, "support": None, "version": None, "chosen_by": None, "at": None,
                           "changed": False, "violation": False}
    if cur:
        rw = _route_words(ins, cur["route"])
        owner = cur.get("chosen_by") in ins.OWNERS
        src = cur.get("chosen_by") if owner else cur.get("source")
        who = (caller.third_person(cur["by"]) if src == "agent" and cur.get("source") == "agent" and cur.get("by")
               else W["who"].get(src, cur.get("by") or ""))
        violation = bool(cur.get("violation")) and not cur.get("accepted_by")
        support = ins.LEVEL_WORDS.get(cur.get("support"), cur.get("support"))
        out.update({"state": "violation" if violation else "current", **rw, "family": cur.get("family"),
                    "base": cur.get("base"), "support": cur.get("support"), "support_label": support,
                    "version": cur.get("seq"), "chosen_by": cur.get("chosen_by"), "at": cur.get("created_at"),
                    "at_utc": _utc(cur.get("created_at")), "violation": violation,
                    "line": _scrub_clip(W["line"].format(
                        **rw, support=support, who=(W["chosen"] if owner else W["recorded"]).format(who=who)),
                        LINE_CLIP)})
        if cur.get("violation"):
            out["violation_line"] = W["violation"] if violation else W["kept"]
        changed = float(cur.get("created_at") or 0) > since
        out["changed"] = changed
        if changed or first:
            out["params"] = dict(cur.get("params") or {})
            out["unbound"] = ins.unbound_terms(cur.get("family") or "", out["params"])
            out["observations"] = dict(cur.get("observations") or {})
            out["preset"] = cur.get("preset") or None
            out["paragraph"] = _scrub_clip(cur.get("paragraph"), PARAGRAPH_CLIP) or None
            out["comment"] = _scrub_clip(cur.get("comment"), LINE_CLIP) or None
            out["why"] = _scrub_clip(cur.get("why"), LINE_CLIP) or None
    else:
        out["line"] = W["none_legacy"] if ins._operating(b) else W["none_setup"]
    cyc = ins.cycle_of(b)
    out["cycle"] = ({"seconds": cyc["seconds"], "words": cyc["words"], "source": cyc["source"]}
                    if cyc.get("seconds") else None)
    p = ins.proposal_of(b)
    if p:
        prw = _route_words(ins, p.get("route"))
        out["proposal"] = {**prw, "why": _scrub_clip(p.get("why"), LINE_CLIP) or None, "at": p.get("at"),
                           "line": _scrub_clip(W["proposal"].format(**prw), LINE_CLIP)}
    else:
        out["proposal"] = None
    d = ins.draft_of(b)
    if d:
        drw = _route_words(ins, d.get("route")) if d.get("route") else {"route": None, "shortname": None, "title": None}
        who = caller.third_person(d.get("by"))
        out["draft"] = {**drw, "by": d.get("by"), "at": d.get("at"),
                        "line": _scrub_clip((W["draft"].format(**drw, who=who) if drw["route"] else
                                             W["draft_open"].format(who=who)), LINE_CLIP)}
    else:
        out["draft"] = None
    ch = ins.change_line(b)
    out["change"] = ({"seq": ch["seq"], "status": ch["status"], "text": _scrub_clip(ch.get("text"), LINE_CLIP),
                      "wait": _scrub_clip(ch.get("wait"), LINE_CLIP) or None} if ch else None)
    return out


FILE_MISSING = {DISCOVERY_FILE: "not written yet — the robot writes it during Discover",
                STATUS_FILE: "not written yet — the robot writes it when it reports the data status"}
NOT_PLAIN = "not a plain file of the business folder — not read"


def _discovery(b: dict, since: float, upto: float, first: bool) -> dict:
    """The robot's discovery notes and its last status report as files: their time and size, whether they changed in the window, and an excerpt only when they did (or on a first digest)."""
    return {"discovery_md": _file_view(b, DISCOVERY_FILE, since, upto, first, DISCOVERY_EXCERPT, headings=True),
            "status_json": _file_view(b, STATUS_FILE, since, upto, first, STATUS_EXCERPT)}


def _open_research(folder: str, name: str) -> tuple[int | None, str]:
    nofollow = getattr(os, "O_NOFOLLOW", 0)
    try:
        dfd = os.open(os.path.join(folder, "research"), os.O_RDONLY | getattr(os, "O_DIRECTORY", 0) | nofollow)
    except FileNotFoundError:
        return None, "missing"
    except OSError:
        return None, "odd"
    try:
        fd = os.open(name, os.O_RDONLY | nofollow | getattr(os, "O_NONBLOCK", 0), dir_fd=dfd)
    except FileNotFoundError:
        return None, "missing"
    except OSError:
        return None, "odd"
    finally:
        os.close(dfd)
    try:
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            os.close(fd)
            return None, "odd"
    except OSError:
        os.close(fd)
        return None, "odd"
    return fd, ""


def _file_view(b: dict, name: str, since: float, upto: float, first: bool, excerpt: int, *,
               headings: bool = False) -> dict:
    rel = f"research/{name}"
    fd, why = _open_research(b["folder"], name)
    if fd is None:
        return {"path": rel, "exists": False, "text": FILE_MISSING[name] if why == "missing" else NOT_PLAIN}
    try:
        st = os.fstat(fd)
        changed = _in(st.st_mtime, since, upto)
        out: dict[str, Any] = {"path": rel, "exists": True, "updated_at": st.st_mtime, "size": st.st_size,
                               "changed": changed}
        if changed or first:
            chunks, size = [], 0
            while size < FILE_READ_MAX:
                chunk = os.read(fd, FILE_READ_MAX - size)
                if not chunk:
                    break
                chunks.append(chunk)
                size += len(chunk)
            text = _scrub(b"".join(chunks).decode("utf-8", "replace"))
            out["excerpt"] = text[:excerpt]
            out["truncated"] = len(text) > excerpt or st.st_size > size
            if headings:
                out["headings"] = [_clip(line, 160) for line in text.splitlines()
                                   if line.startswith("#")][:HEADINGS_SHOWN]
        return out
    finally:
        os.close(fd)



def _instructions(b: dict, now: float) -> dict:
    meta = b.get("meta") or {}
    setup = meta.get("setup") if isinstance(meta.get("setup"), dict) else None
    decisions = [_scrub_clip(d, INSTRUCTION_CLIP) for d in ((setup or {}).get("decisions") or []) if isinstance(d, str)]
    pending = db.q("SELECT * FROM robot_notes WHERE business_id=? AND status='pending' ORDER BY id LIMIT ?",
                   (b["id"], NOTES_PENDING_MAX + 5))
    read = _note_rows(b["id"], "n.status='delivered'", (), NOTES_SHOWN)
    return {
        "decisions": decisions[:DECISIONS_SHOWN],
        "setup": {**{k: setup.get(k) for k in ("by", "at", "key", "definition_file")},
                  "steer": _scrub(setup["steer"]) if setup.get("steer") else setup.get("steer")} if setup else None,
        "steers": steers(b["id"]),
        "notes": {"pending": [_note_brief(n) for n in pending], "read": [_note_brief(n) for n in read],
                  "how": NOTES_HOW},
    }


NOTES_HOW = ("A note is advice for the robot, read once by its next step (or with `hcb notes` while it works) — it never "
             "interrupts it; the robot is told to keep advice meant to last in its memory. A lasting decision belongs "
             "in the description. A steer stops its current step: send one only when it must stop now.")


def _note_brief(n: dict) -> dict:
    return {"id": n["id"], "by": n["by"], "text": _scrub_clip(n["text"], INSTRUCTION_CLIP), "created_at": n["created_at"],
            "status": n["status"], "delivered_at": n.get("delivered_at"), "delivered_run": n.get("delivered_run"),
            "line": _read_words(n) if n["status"] == "delivered" else STATUS_LABELS.get(n["status"], n["status"])}


def steer_text(prompt: str | None) -> tuple[str, str] | None:
    from . import codex_runner, orchestrator
    p = (prompt or "").rpartition(codex_runner.ASKED_NOW)[2]
    for kind, mark in (("steer", STEER_MARK_RE), ("comment", COMMENT_MARK_RE)):
        hit = mark.search(p)
        if not hit:
            continue
        text = orchestrator.without_run_blocks(p[hit.end():])
        ends = [j for j in (text.find(m) for m in PROMPT_TAIL_MARKS) if j >= 0]
        text = text[:min(ends)] if ends else text
        text = text.strip()
        if text:
            return kind, text
    return None


def steers(bid: str) -> list[dict]:
    rows = db.q("SELECT id, title, kind, created_at, meta FROM runs WHERE business_id=? ORDER BY created_at DESC LIMIT ?",
                (bid, RECENT_RUNS_SCAN))
    picks = []
    for r in rows:
        meta = db.jload(r["meta"], {}) or {}
        if meta.get("again"):
            continue
        if r["title"] in STEER_TITLES or meta.get("member") or meta.get("by"):
            picks.append((r, meta))
        if len(picks) >= 3 * STEERS_SHOWN:
            break
    if not picks:
        return []
    ids = [r["id"] for r, _ in picks]
    from . import codex_runner
    texts = {x["id"]: x["p"] for x in db.q(f"SELECT id, substr(prompt, MAX(1, instr(prompt, ?)), 8000) p FROM runs WHERE id "
                                           f"IN ({_marks(len(ids))})", [codex_runner.ASKED_NOW, *ids])}
    out = []
    for r, meta in picks:
        st = steer_text(texts.get(r["id"]))
        if not st:
            continue
        out.append({"at": r["created_at"], "kind": st[0], "by": meta.get("by") or "the member",
                    "text": _scrub_clip(st[1], INSTRUCTION_CLIP), "run_id": r["id"], "title": r["title"]})
        if len(out) >= STEERS_SHOWN:
            break
    return out


def mark_by(run_id: str | None, who: str) -> None:
    if run_id and who:
        db.x("UPDATE runs SET meta=json_set(COALESCE(meta,'{}'), '$.by', ?) WHERE id=?", (who, run_id))



def _spend(b: dict, s: dict, now: float) -> dict:
    from . import account, footprint, safety
    c = footprint.cost(b["id"], now)
    fits_24h = safety.fits_today(b["id"])
    cap = float(safety.setting("daily_llm_usd_per_business") or 0)
    fcap = int(safety.setting("daily_fits_per_business") or 0)
    fa = safety.fit_allowance(b["id"], now)
    unit = "usd" if account.llm_provider() == "byok" else "credits"

    def money(v: float) -> str:
        return f"${v:,.2f}" if unit == "usd" else f"{v:,.2f} credits"
    own = " (on the member's own DeepSeek key)" if unit == "usd" else ""
    label = (f"Robots: {money(c['spend_d1'])} in 24 h, {money(c['spend_d7'])} in 7 days{own}; P34 fits: {fits_24h} in "
             f"24 h, {c['fits_d7']} in 7 days")
    if c["pictures_d7"]:
        label += f"; pictures: ${c['pictures_d7']:,.2f} in 7 days on the member's OpenRouter key"
    return {"robots_24h": round(c["spend_d1"], 4), "robots_7d": round(c["spend_d7"], 4),
            "robots_total": s.get("robots_total"), "pictures_7d": round(c["pictures_d7"], 4), "unit": unit,
            "fits_24h": fits_24h, "fits_7d": c["fits_d7"],
            "daily_cap": cap or None, "daily_fit_cap": fcap or None,
            "fit_allowance": ({"full_fits_left": fa["full_left"],
                               "burst": fa["burst"], "per_day": fa["rate"], "counted_24h": fa["counted_24h"],
                               "next_full_fit_at": (dt.datetime.fromtimestamp(fa["frees_at"], dt.timezone.utc)
                                                    .strftime("%Y-%m-%dT%H:%M:%SZ") if fa["frees_at"] else None),
                               "full_24h": fa["full_24h"], "guard": fa["guard"], "binds": fa["binds"],
                               "reuses": "not limited"} if fa else None),
            "cap_label": (f"The robots stop for the day at {money(cap)} a day for this business" if cap
                          else "No daily robot spending cap for this business") +
                         (f"; {safety.fit_cap_words(fa, to='label', v3=safety.cache_offered(b))}" if fa else ""),
            "label": label}



RUN_OFF_WORDS = ("RUN is off: menus and P34 fits wait until it is switched on — the member's switch (switch it on only "
                 "when they ask you to: `POST businesses/<id>/flags` {\"run\": true}).")
TELL = "Tell the member"


def _act(label: str, call: str | None) -> dict:
    return {"label": label, "call": call}


def _answer_act(t: dict, who: str) -> dict:
    if who == "member" or t.get("vault_name"):
        return _act(TELL, None)
    return _act("Answer it", f"POST tasks/{t['id']}/answer")


def _stall_minutes() -> int:
    try:
        return int(float(db.get_setting("stall_minutes", 15)))
    except (TypeError, ValueError):
        return 15


def limited_words(reason: str, *, v3: bool = True) -> str:
    from . import safety
    if safety.is_fit_cap(reason):
        return (f"Automatic P34 fits wait: {reason.rstrip('.')}. Robots already at work and the collectors go on, but no "
                "new menu or stage robot starts until that time — the schedule's menus meanwhile are skipped; the "
                "business goes on at once when no full automatic fit is next"
                + (" (a fit that reuses the kept context is never held)" if v3 else "")
                + ". “Fit now” fits at once, and the member can raise the allowance in Settings.")
    return ((f"Robots stopped: {reason.rstrip('.')}." if reason else "Robots stopped by a spending limit.")
            + " A spend limit counts the last 24 hours (rolling): the robots go on by themselves once that spend falls "
              "below it — or when the member raises it, or switches the robots back on, in Settings.")


def attention(b: dict, s: dict, active: list[dict], d: dict, now: float, fit_left: dict | None = None) -> list[dict]:
    from . import archive, flags, orchestrator, ram, safety
    bid = b["id"]
    st = b["status"]
    out: list[dict] = []

    def add(kind: str, text: str, who: str, action: dict | None, question: int | None = None) -> None:
        out.append({"kind": kind, "text": _scrub(text), "who": who, "action": action,
                    **({"question_id": question} if question else {})})

    if archive.archived(b):
        if fit_left:
            add("archived", f"Archived: nothing of this business runs — but {fit_left_words(fit_left['id'])}.",
                "either", _act("Cancel it", f"POST fits/{fit_left['id']}/cancel"))
        else:
            add("archived", "Archived: nothing runs for this business (no robot, collector, monitor or P34 fit) and its "
                            "files are kept — only the member unarchives it.", "member", _act(TELL, None))
        return out
    if not b.get("started"):
        add("not_started", "Not started: nothing runs until the member starts the robot.", "member",
            _act(TELL, None))
    questions = d.get("questions") or []
    hand = next((q for q in questions if q.get("category") == "browser_handoff"), None)
    if hand:
        add("handoff", f"The robot handed the member the browser: {_clip(hand['title'], 200)} — they finish it in the "
                       "app's Browser tab and give it back (only they can).", "member", _act(TELL, None), hand["id"])
    waited = orchestrator.waited_question(bid) if st == "needs_user" else None
    if st == "needs_user" and not (waited and waited.get("category") == "browser_handoff"):
        text = "The robot waits for the member" + (f": {_clip(b.get('status_reason'), 240)}"
                                                    if b.get("status_reason") else "")
        if waited:
            who, why, label = answer_by(waited)
            add("needs_user", f"{text} — question #{waited['id']} “{_clip(waited['title'], 160)}”. {label}.",
                "member" if who == "member" else "either", _answer_act(waited, who), waited["id"])
        else:
            add("needs_user", text + ".", "either", _act("Steer the robot", f"POST businesses/{bid}/action"))
    waited_id = (waited or {}).get("id")
    for q in questions:
        if q.get("blocking") and q["id"] != waited_id and q.get("category") != "browser_handoff":
            who = "member" if q["answer_by"] == "member" else "either"
            add("question", f"Question #{q['id']} “{_clip(q['title'], 160)}” — {q['wait_label']}. "
                            f"{q['answer_by_label']}.", who, _answer_act(q, q["answer_by"]), q["id"])
    ck = int((s.get("metrics") or {}).get("checklist_blocking") or 0)
    if ck:
        add("checklist", f"{_plural(ck, 'checklist item')} need{'s' if ck == 1 else ''} the member now "
                         "(registrations, keys, a cart to pay) — only they can do them.", "member",
            _act(TELL, None))
    ready = int((s.get("metrics") or {}).get("trades_ready") or 0)
    if ready:
        add("portfolio", f"{s.get('trades_ready_label') or _plural(ready, 'portfolio')} — placing one is the "
                         "member's (money).", "member", _act(TELL, None))
    if st == "escalated":
        add("escalated", ((s.get("escalation") or {}).get("label") or "Escalated to the HyperC team").rstrip(".")
            + ". Every new menu waits meanwhile; Resume (when the member wants it) sends the robot back to the tables.",
            "either", _act("Resume", f"POST businesses/{bid}/resume"))
    if st == "budget":
        add("budget", "Out of budget: the robots are paused until the wallet is topped up — the member's.", "member",
            _act(TELL, None))
    if st == "limited":
        why = (b.get("status_reason") or "").strip()
        add("limited", limited_words(why, v3=safety.is_fit_cap(why) and safety.cache_offered(b)), "member",
            _act(TELL, None))
    if st == "resources":
        add("resources", "Machine resources ran out: every robot is stopped until resources are freed (the member's "
                         "Resolve or Upgrade).", "member", _act(TELL, None))
    if st == "waiting_data":
        nr = (s.get("next_retry") or {}).get("label")
        add("waiting_data", "Waiting for usable data" + (f": {_clip(b.get('status_reason'), 200)}"
                                                         if b.get("status_reason") else "")
            + (f" — {nr}" if nr else "") + ". A note can tell the robot where better data is.", "either",
            _act("Send the robot a note", f"POST businesses/{bid}/notes"))
    if st == "paused" and b.get("started"):
        why = _clip(b.get("status_reason"), 120)
        add("paused", (why[:1].upper() + why[1:] if why else "Switched off") + ": nothing runs until it is resumed — "
            "when the member wants it.", "either", _act("Resume", f"POST businesses/{bid}/resume"))
    if flags.holding(b) and st == "running":
        add("run_off", RUN_OFF_WORDS, "member", _act(TELL, None))
    coll = (d.get("data") or {}).get("collectors") or {}
    for c in coll.get("failing") or []:
        add("collector", f"Collector “{c['name']}” failed {_plural(int(c['failures']), 'time')} in a row (exit "
                         f"{c['last_exit']}) — the app hands it to a robot for repair after 3; a note can tell the "
                         "robot what you know.", "either", _act("Send the robot a note", f"POST businesses/{bid}/notes"))
    for o in coll.get("overdue") or []:
        add("collector", f"Collector “{o['name']}”: {o['label']}.", "either",
            _act("Read the data", f"GET businesses/{bid}/data"))
    for r in d.get("robots") or []:
        if r["status"] == "queued" and (r.get("queued_s") or 0) > QUEUED_S:
            from . import orchestrator
            kind = r.get("wait_kind")
            tail = (" — it starts in turn; nothing in it needs fixing." if kind in orchestrator.QUEUE_AUTO else
                    " — if it stays queued, the supervisor may be stuck: tell the member." if kind == "next" else ".")
            add("queued", f"“{r['title']}” has waited {_dur(r['queued_s'])} to start"
                          + (f": {r['waits']}" if r.get("waits") else "") + tail, "either", None)
        if r["status"] == "running" and (r.get("silent_s") or 0) > SILENT_S:
            add("silent", f"“{r['title']}” has said nothing for {_dur(r['silent_s'])} while marked running (the "
                          f"supervisor nudges a robot silent for {_stall_minutes()} min) — it may hang on a command.",
                "either", _act("Read what it did last", f"GET {r['events_tail_url']}"))
    if s.get("senior_review"):
        from . import senior
        line = senior.screen_line(b)
        if line and (s["senior_review"] or {}).get("rerun"):
            add("senior_review", line, "member", _act(TELL, None))
        elif line:
            add("senior_review", line, "either", _act("Read the business", f"GET businesses/{bid}"))
    ap = d.get("applicability") if isinstance(d.get("applicability"), dict) else {}
    aq = ap.get("waiting") if isinstance(ap.get("waiting"), dict) else None
    if aq and aq.get("id"):
        chk = ap.get((ap.get("gate") or {}).get("check") or "") or {}
        what = chk.get("line") if chk.get("state") == "fail" and chk.get("line") else "a check fails"
        add("applicability", f"P34 applicability — {what}: the robot asks the member (question #{aq['id']} "
                             f"“{_clip(aq.get('title'), 160)}”) whether to go ahead anyway or what to change — theirs "
                             f"alone (“Go ahead anyway” on the Market tab, or their answer). Tell them which items fail "
                             f"and why (`GET businesses/{bid}/applicability`); a note with what you know helps the "
                             "robot fix it.", "member", _act(TELL, None), aq["id"])
    au = d.get("audit") if isinstance(d.get("audit"), dict) else {}
    serious = [x for x in au.get("findings") or [] if x.get("serious")] if au.get("current") else []
    if serious:
        add("audit", AUDIT_ATTENTION.format(n=len(serious), s="" if len(serious) == 1 else "s",
                                            what=_audit_what(serious[:2])),
            "either", _act("Read the outcome audit", f"GET businesses/{bid}/audit"))
    mine = [w for w in ram.waiting() if w.get("business_id") == bid]
    if mine:
        add("capacity", "Its heavy work waits for memory on this machine: "
            + "; ".join(f"{ram.label(w, bid)} — {_clip(w.get('why'), 200)}" for w in mine[:3])
            + ". The member frees memory (Resolve, or archive a market they are not pursuing) or upgrades.", "member",
            _act(TELL, None))
    return out


AUDIT_ATTENTION = ("The app's outcome audit found {n} serious finding{s} about whether the history's outcomes are right "
                   "— {what} Nothing is held: tell the member, who decides what P34 is sent (research/OUTCOME_AUDIT.md "
                   "has the numbers).")
AUDIT_WHAT_MAX = 200


def _audit_what(serious: list[dict]) -> str:
    from .task_views import clip_words, end_stop, no_stop
    parts = []
    for x in serious:
        t = " ".join(str(x.get("brief") or x.get("text") or "").split())
        m = _AUDIT_TAGS.match(t)
        lead = clip_words(m.group(0).strip(), AUDIT_TAGS_MAX) + " " if m else ""
        parts.append(no_stop(lead + clip_words(t[m.end():] if m else t, AUDIT_WHAT_MAX)))
    return end_stop("; ".join(p for p in parts if p))


_AUDIT_TAGS = re.compile(r"^(?:\[[^\]]*\]\s*)+")
AUDIT_TAGS_MAX = 400

HOLDS = {"stopped": "the robot", "handoff": "the robot (the browser is with the member)",
         "session": "the robot (it waits for the member to start the browser session)", "menu": "{what}'s trade",
         "portfolio": "{what}", "monitoring": "the watching of {what}", "no_next_menu": "the next menu",
         "resources": "every robot on this machine"}
HOLDS_WHAT = {"menu": "a menu", "portfolio": "a portfolio waiting to be placed", "monitoring": "a placed portfolio"}


def _waiting_questions(att: list[dict], d: dict) -> list[dict]:
    """The questions the attention items wait on ({id, created_at, answer_by, wait, holds}), from the digest's own list (one read for one listed beyond it)."""
    listed = {q["id"]: q for q in d.get("questions") or []}
    out = []
    for a in att:
        if a["kind"] == "needs_user" and not a.get("question_id"):
            out.append({"id": None, "created_at": None, "answer_by": "member_or_agent", "wait": "stopped",
                        "holds": HOLDS["stopped"]})
            continue
        if a["kind"] not in ("needs_user", "question", "handoff") or not a.get("question_id"):
            continue
        q = listed.get(a["question_id"])
        if q is None:
            t = db.q1("SELECT * FROM tasks WHERE id=?", (a["question_id"],)) or {}
            q = {"id": a["question_id"], "created_at": t.get("created_at"), "answer_by": answer_rule(t)["who"]
                 if t else "member_or_agent", "wait": "stopped" if a["kind"] == "needs_user" else ""}
        wait = "stopped" if a["kind"] == "needs_user" else "handoff" if a["kind"] == "handoff" else q.get("wait") or ""
        what = q.get("wait_what") or HOLDS_WHAT.get(wait, "")
        if what.startswith(("Menu", "Portfolio")):
            what = what[0].lower() + what[1:]
        out.append({"id": q["id"], "created_at": q.get("created_at"), "answer_by": q.get("answer_by"), "wait": wait,
                    "holds": HOLDS.get(wait, "nothing the robot needs now").format(what=what)})
    return out


def next_check(b: dict, s: dict, active: list[dict], att: list[dict], fit_left: dict | None = None, *,
               d: dict | None = None, since: float | None = None, first: bool = True) -> tuple[int, str]:
    """(seconds, why): when the next digest is worth it."""
    from . import archive
    if archive.archived(b):
        if fit_left:
            return CHECK_HALF_HOUR, (f"Archived, but P34 still runs fit {fit_left['id']} and charges until it stops — "
                                     "every 30 min until it does.")
        return CHECK_IDLE, "Archived: nothing runs — every 6 hours is enough, in case the member unarchives it."
    if not b.get("started"):
        return CHECK_IDLE, "Not started: nothing runs until the member starts it — every 6 hours is enough."
    if b["status"] == "paused":
        return CHECK_IDLE, "Switched off: nothing runs until it is resumed — every 6 hours is enough."
    waiting = _waiting_questions(att, d or {})
    if waiting:
        holds = []
        for q in waiting:
            if q["holds"] not in holds:
                holds.append(q["holds"])
        ids = [f"#{q['id']}" for q in waiting if q["id"]]
        held = " and ".join(holds)
        if not ids:
            return CHECK_SOON, "The robot waits for the member — check again soon (every 15 min) until it goes on."
        what = f"question{'s' if len(ids) > 1 else ''} {', '.join(ids)}"
        reported = not first and since is not None and all(
            q["id"] and q["created_at"] is not None and float(q["created_at"]) <= since for q in waiting)
        if not (reported and all(q["answer_by"] == "member" for q in waiting)):
            return CHECK_SOON, (f"Open {what} hold{'s' if len(ids) == 1 else ''} {held} up — check again soon (every "
                                "15 min) until answered.")
        robot = any(q["wait"] in ("stopped", "handoff", "session") for q in waiting)
        verb = "holds" if len(ids) == 1 else "hold"
        secs, why = ((CHECK_HALF_HOUR, f"Only the member can answer {what} (already reported), which {verb} {held} "
                                       "up — every 30 min until they do.") if robot else
                     (CHECK_HOURLY, f"Only the member can answer {what} (already reported), which {verb} {held} up — "
                                    "hourly until they do."))
        base, base_why = _standing_check(b, s, active)
        return (secs, why) if secs <= base else (base, f"{base_why} (Only the member can answer {what}, already "
                                                       "reported.)")
    return _standing_check(b, s, active)


def _standing_check(b: dict, s: dict, active: list[dict]) -> tuple[int, str]:
    """next_check's seconds for where the business stands when no question decides it."""
    title = prompts.STAGE_TITLES.get(b["stage"], b["stage"])
    main = [r for r in active if r["kind"] == "main" and r["status"] == "running"]
    robots = [r for r in active if r["status"] == "running"]
    if robots and b["stage"] in SETUP_STAGES:
        return CHECK_SOON, f"A robot works on {title}: setup moves fast — every 15 min while it does."
    if b["status"] in ("waiting_data", "budget", "limited", "resources", "escalated"):
        return CHECK_HOURLY, f"It waits ({_status_label(b).lower()}): hourly is enough."
    if b["stage"] == "collect":
        return CHECK_HALF_HOUR, "Collecting data with no robot working: every 30 min."
    if b["stage"] in MENU_STAGES:
        if main or robots:
            return CHECK_HALF_HOUR, f"A robot works on {title}: a menu takes a while — every 30 min."
        if (s.get("last_fit") or {}).get("status") in ("grounding", "queued", "processing"):
            return CHECK_HALF_HOUR, "P34 fits the menu: every 30 min until its result is in."
        return CHECK_HALF_HOUR, f"At {title} between two steps: every 30 min."
    if b["stage"] == "monitor":
        return CHECK_HOURLY, "Operating normally: hourly."
    return CHECK_HALF_HOUR, f"At {title}: every 30 min."



STATUS_LABELS = {"pending": "Waiting for the robot", "delivered": "Read by the robot", "withdrawn": "Withdrawn"}
SECRET_REFUSAL = ("Never send secrets: the member enters them in the Vault (main menu → Passwords & Keys) — this note {what}. "
                  "Name the vault entry instead (e.g. “use the vault entry t5-api”).")
CONTROL_RE = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")
LINE_BREAK_RE = re.compile(r"\r\n|[\r  \x85]")
CARD_WORDS = {
    "title": "Notes for the robot",
    "about": ("Advice the robot reads at the start of its next step — a note never interrupts its work (an "
              "instruction does: it stops the current step). The robot weighs a note against the description, your "
              "answers and its hard rules, and keeps advice meant to last in its memory; a lasting decision belongs in "
              "the description. Your own agent can add notes too."),
    "placeholder": "Advice for the robot — e.g. “Prefer the market's own API to scraping for prices.”",
    "add": "Add note",
    "add_tip": "The robot reads it at the start of its next step — nothing it does now is stopped",
    "withdraw": "Withdraw",
    "withdraw_tip": "Take this note back — the robot has not read it yet",
    "pending_title": "Waiting for the robot",
    "recent_title": "Read or withdrawn",
    "empty": "No notes yet.",
}


ROUTED_WORDS = {
    "about": ("Advice for the robot — a note never interrupts its work: a robot at work is told one waits and reads it "
              "at its next step; when no robot works, it starts and acts on your note now (an instruction stops the "
              "current step). The robot weighs a note against the description, your answers and its hard rules, and "
              "keeps advice meant to last in its memory; a lasting decision belongs in the description. Your own agent "
              "can add notes too (its notes wait for the robot's next step)."),
    "add_tip": "No robot at work: the robot acts on it now. A robot at work is never stopped — it reads it at its next "
               "step",
}


def card_words() -> dict:
    """The Robots tab's Notes card words — the routed ones while the answer router is on."""
    from . import answer_router
    return {**CARD_WORDS, **ROUTED_WORDS} if answer_router.enabled() else CARD_WORDS


def secret_finding(text: str) -> str | None:
    hits = secretscan.find(text)
    return secretscan.words(hits[0]) if hits else None


def _read_words(n: dict) -> str:
    """How the robot read a delivered note."""
    title = n.get("run_title")
    run = f"“{title}”" if title else "its run"
    if n.get("delivered_via") == "hcb":
        return f"read by the robot with `hcb notes` during {run}"
    return f"read by the robot at the start of {run}"


def note_view(n: dict) -> dict:
    """A note as the member, their agent and the Robots tab read it."""
    line = {"pending": "the robot reads it at the start of its next step",
            "withdrawn": f"withdrawn by {n.get('withdrawn_by') or 'the member'} before the robot read it"}.get(
        n["status"]) or _read_words(n)
    at = {"delivered": n.get("delivered_at"), "withdrawn": n.get("withdrawn_at")}.get(n["status"]) or n["created_at"]
    return {"id": n["id"], "business_id": n["business_id"], "text": n["text"], "by": n["by"],
            "created_at": n["created_at"], "status": n["status"], "status_label": STATUS_LABELS.get(n["status"]),
            "delivered_at": n.get("delivered_at"), "delivered_run": n.get("delivered_run"),
            "delivered_run_title": n.get("run_title"), "delivered_via": n.get("delivered_via") or None,
            "withdrawn_at": n.get("withdrawn_at"), "at": at,
            "line": f"From {n['by']} — {line}", "can_withdraw": n["status"] == "pending"}


def _note_rows(bid: str, where: str, args: tuple, limit: int) -> list[dict]:
    return db.q("SELECT n.*, r.title run_title FROM robot_notes n LEFT JOIN runs r ON r.id=n.delivered_run "
                f"WHERE n.business_id=? AND {where} ORDER BY n.id DESC LIMIT ?", (bid, *args, limit))


def list_notes(b: dict) -> dict:
    """GET …/notes: every note waiting for the robot and the last NOTES_LISTED read or withdrawn, newest first, with the Robots tab's words and whether a note can be added now."""
    pending = _note_rows(b["id"], "n.status='pending'", (), NOTES_PENDING_MAX + 5)
    done = _note_rows(b["id"], "n.status!='pending'", (), NOTES_LISTED)
    why = add_refusal(b)
    return {"notes": [note_view(n) for n in pending + done], "pending": len(pending),
            "pending_label": f"{len(pending)} waiting for the robot" if pending else "",
            "recent_label": f"{CARD_WORDS['recent_title']} ({len(done)}{'+' if len(done) >= NOTES_LISTED else ''})"
            if done else "",
            "words": card_words(), "can_add": {"ok": not why, "why": why},
            "limits": {"text_max": NOTE_MAX, "pending_max": NOTES_PENDING_MAX, "per_day": NOTES_PER_DAY},
            "how": NOTES_HOW}


def add_refusal(b: dict) -> str | None:
    """Why no note can be added to this business now (None: it can) — the archive's words."""
    from . import archive
    return archive.REFUSED if archive.archived(b) else None


def add_note(b: dict, body: Any, who: str) -> dict:
    if not isinstance(body, dict):
        raise HTTPException(422, {"errors": ["the body must be a JSON object: {\"text\": \"…\"}"]})
    errs = [f"unknown field {k!r} (allowed: text)" for k in body if k != "text"]
    raw = body.get("text")
    text = LINE_BREAK_RE.sub("\n", raw).strip() if isinstance(raw, str) else ""
    if not isinstance(raw, str):
        errs.append("text: required — the note for the robot, 1–4,000 characters of plain text")
    elif not text:
        errs.append("text: the note is empty")
    elif len(text) > NOTE_MAX:
        errs.append(f"text: at most {NOTE_MAX:,} characters (this one has {len(text):,}) — a note is advice, not a "
                    "document: put the details in a file of the business folder and point at it")
    elif CONTROL_RE.search(text):
        errs.append("text: no control characters (line breaks and tabs are fine)")
    else:
        try:
            found = secret_finding(text)
        except Exception:
            found = "something the app could not check"
        if found:
            errs.append(SECRET_REFUSAL.format(what=found))
    if errs:
        raise HTTPException(422, {"errors": errs})
    why = add_refusal(b)
    if why:
        raise HTTPException(409, {"errors": [why]})
    now = time.time()
    with db._write_lock:
        same = db.q1("SELECT id FROM robot_notes WHERE business_id=? AND status='pending' AND text=?", (b["id"], text))
        if same:
            raise HTTPException(409, {"errors": [f"the same note already waits for the robot (#{same['id']})"],
                                      "note_id": same["id"]})
        waiting = db.q1("SELECT COUNT(*) n FROM robot_notes WHERE business_id=? AND status='pending'", (b["id"],))["n"]
        if waiting >= NOTES_PENDING_MAX:
            raise HTTPException(429, {"errors": [
                f"{NOTES_PENDING_MAX} notes already wait for the robot — withdraw one, or wait until it reads them at "
                "the start of its next step"]})
        today = db.q1("SELECT COUNT(*) n FROM (SELECT created_at FROM robot_notes WHERE business_id=? ORDER BY id DESC "
                      "LIMIT ?) WHERE created_at>?", (b["id"], NOTES_PER_DAY, now - 86400))["n"]
        if today >= NOTES_PER_DAY:
            raise HTTPException(429, {"errors": [
                f"{NOTES_PER_DAY} notes were added to this business in the last 24 hours — the most a day; a note "
                "repeated on every check is noise for the robot"]})
        nid = db.insert("robot_notes", {"business_id": b["id"], "text": text, "by": who, "created_at": now,
                                        "status": "pending"})
    events.emit("user", f"Note for the robot from {who}: {text}", business_id=b["id"], data={"note": nid})
    events.state(b["id"], "notes")
    n = _note_rows(b["id"], "n.id=?", (nid,), 1)[0]
    return {"note": note_view(n), "said": f"Note #{nid} saved. " + when_read(b)}


def when_read(b: dict) -> str:
    """When the robot will read a note added now, in a sentence."""
    from . import orchestrator
    main = orchestrator.main_active(b["id"])
    if main and main["status"] == "running" and not main.get("signal") and steer_run(main):
        return (f"The robot carries out an instruction now (“{main['title']}”): a note is not part of it — the robot "
                "reads it at the start of its next step; nothing it does now is stopped.")
    if main and main["status"] == "running" and not main.get("signal"):
        return (f"The robot works on “{main['title']}” now: it is told a note waits and reads it with `hcb notes`, or "
                "at the start of its next step — nothing it does now is stopped.")
    if main and main["status"] == "running":
        return f"The robot is ending “{main['title']}”: its next step reads it."
    if b["status"] == "running" and b.get("started"):
        return "The robot reads it at the start of its next step — no robot works on this business right now."
    return (f"No robot works on this business now ({_status_label(b)}): the robot reads it at the start of its next "
            "step, once one runs again.")


def withdraw(b: dict, nid: int, who: str) -> dict:
    from . import codex_runner
    n = db.q1("SELECT * FROM robot_notes WHERE id=? AND business_id=?", (nid, b["id"]))
    if not n:
        raise HTTPException(404, "no such note for this business")
    if not codex_runner.claim("UPDATE robot_notes SET status='withdrawn', withdrawn_at=?, withdrawn_by=? WHERE id=? "
                              "AND status='pending'", (time.time(), who, nid)):
        cur = _note_rows(b["id"], "n.id=?", (nid,), 1)[0]
        raise HTTPException(409, {"errors": [f"Note #{nid} cannot be withdrawn: it was "
                                             + (_read_words(cur) if cur["status"] == "delivered"
                                                else "withdrawn already") + "."]})
    events.emit("user", f"Note #{nid} for the robot withdrawn by {who}", business_id=b["id"], data={"note": nid})
    events.state(b["id"], "notes")
    return {"note": note_view(_note_rows(b["id"], "n.id=?", (nid,), 1)[0]),
            "said": f"Note #{nid} withdrawn — the robot will not read it."}


def forget(bid: str) -> None:
    """A deleted business's notes go with it (app.delete)."""
    db.x("DELETE FROM robot_notes WHERE business_id=?", (bid,))



def steer_run(run: dict | None) -> bool:
    """A steer's run — the member's or their agent's instruction (orchestrator.run_action marks it: meta.steer): it is shown the notes that wait and uses none up (attach, robot_take, notice)."""
    m = (run or {}).get("meta")
    m = m if isinstance(m, dict) else db.jload(m, {}) or {}
    return bool(isinstance(m, dict) and m.get("steer"))


def _claim(conn, ids: list[int], run_id: str | None, via: str, now: float) -> None:
    conn.execute(f"UPDATE robot_notes SET status='delivered', delivered_at=?, delivered_run=?, delivered_via=? WHERE "
                 f"id IN ({_marks(len(ids))}) AND status='pending'", (now, run_id, via, *ids))


def _budget(rows: list[dict], chars: int | None) -> list[dict]:
    """The oldest notes that fit `chars` (always the first)."""
    take, size = [], 0
    for n in rows:
        if chars is not None and take and size + len(n["text"]) > chars:
            break
        take.append(n)
        size += len(n["text"])
    return take


def _quoted(n: dict) -> str:
    return f"- Note #{n['id']} "


def _earlier(bid: str, run_id: str, now: float) -> list[dict]:
    """The notes earlier steps read in the last REMINDER_WINDOW_S (at most REMINDER_NOTES, newest first) — for a fresh conversation's reminder."""
    return db.q("SELECT * FROM (SELECT * FROM robot_notes WHERE business_id=? AND status='delivered' ORDER BY id DESC "
                "LIMIT ?) WHERE delivered_at>? AND COALESCE(delivered_run,'')!=? ORDER BY id DESC LIMIT ?",
                (bid, REMINDER_SCAN, now - REMINDER_WINDOW_S, run_id, REMINDER_NOTES))


def _shut(bid: str, run_id: str | None) -> bool:
    """Another agent has the business's browser now: this run would be refused it."""
    try:
        from . import registration_run
        return bool(registration_run.locked(bid, run_id))
    except Exception:
        return False


def browser_heard(run_id: str | None, refused: bool) -> None:
    if not run_id:
        return
    try:
        r = db.q1("SELECT json_extract(meta, '$.notes_idle') idle, json_extract(meta, '$.notes_shut') shut FROM runs WHERE id=?", (run_id,))
        if not r or not r["idle"] or refused and r["shut"]:
            return
        db.x("UPDATE runs SET meta=json_set(meta, '$.notes_shut', json('true')) WHERE id=?" if refused else
             "UPDATE runs SET meta=json_remove(meta, '$.notes_idle', '$.notes_shut') WHERE id=?", (run_id,))
    except Exception:
        pass


def attach(run: dict, b: dict | None) -> dict:
    """codex_runner._start: a MAIN run's instructions end with the notes waiting for the robot (prompts.notes_block — the oldest first, NOTES_PROMPT_CHARS at most: the rest wait, and the block says so)."""
    try:
        if not b or run.get("kind") != "main":
            return run
        now, shut = time.time(), steer_run(run) and _shut(b["id"], run["id"])
        with db._write_lock:
            cur = db.q1("SELECT status, meta FROM runs WHERE id=?", (run["id"],))
            if not cur or cur["status"] not in ("queued", "running"):
                return run
            rows = db.q("SELECT * FROM robot_notes WHERE business_id=? AND status='pending' ORDER BY id LIMIT ?",
                        (b["id"], NOTES_PENDING_MAX + 5))
            prompt = run.get("prompt") or ""
            quoted = [n for n in rows if _quoted(n) in prompt]
            fresh = [n for n in rows if _quoted(n) not in prompt]
            take = _budget(fresh, NOTES_PROMPT_CHARS)
            left = [n["id"] for n in fresh[len(take):]]
            meta = {**(db.jload(run.get("meta"), {}) or {}), **(db.jload(cur["meta"], {}) or {})}
            wait = steer_run({"meta": meta})
            taken = [] if wait else quoted + take
            remind = not run.get("thread_id") and "notes_reminded" not in meta
            earlier = _earlier(b["id"], run["id"], now) if remind else []
            prompt += prompts.notes_block(take, more=len(left),
                                          earlier=[{**n, "text": _clip(n["text"], REMINDER_CLIP)} for n in earlier],
                                          wait=wait)
            mine = {"notes": [*(meta.get("notes") or []), *(n["id"] for n in taken)], "notes_at": now,
                    "notes_more": left,
                    "notes_seen_max": max([int(meta.get("notes_seen_max") or 0), *(n["id"] for n in rows)]),
                    **({"notes_waiting": [n["id"] for n in rows]} if wait else {}),
                    **({"notes_idle": [n["id"] for n in rows if n["id"] not in left], "notes_shut": shut} if wait and rows else {}),
                    **({"notes_reminded": [n["id"] for n in earlier]} if remind else {})}
            meta.update(mine)
            sets = ", ".join(f"'$.{k}', json(?)" for k in mine)
            conn = db.connect()
            try:
                if taken:
                    _claim(conn, [n["id"] for n in taken], run["id"], "run", now)
                conn.execute(f"UPDATE runs SET prompt=?, meta=json_set(COALESCE(meta,'{{}}'), {sets}) WHERE id=?",
                             (prompt, *(db.jdump(v) for v in mine.values()), run["id"]))
                conn.commit()
            except Exception:
                conn.rollback()
                raise
        if taken:
            events.state(b["id"], "notes")
        return {**run, "prompt": prompt, "meta": db.jdump(meta)}
    except Exception as e:
        events.emit("error", f"adding the notes for the robot to the run failed: {e}", run_id=run.get("id"),
                    business_id=run.get("business_id"))
        return run


def release(run_id: str | None) -> int:
    if not run_id:
        return 0
    try:
        row = db.q1("SELECT business_id, meta, pid FROM runs WHERE id=?", (run_id,))
        if not row or row["pid"]:
            return 0
        ids = [i for i in ((db.jload(row["meta"], {}) or {}).get("notes") or []) if isinstance(i, int)]
        if not ids:
            return 0
        with db._write_lock:
            conn = db.connect()
            n = conn.execute(f"UPDATE robot_notes SET status='pending', delivered_at=NULL, delivered_run=NULL, "
                             f"delivered_via='' WHERE id IN ({_marks(len(ids))}) AND status='delivered' AND "
                             f"delivered_run=? AND delivered_via='run'", (*ids, run_id)).rowcount
            conn.commit()
        if n:
            events.state(row["business_id"], "notes")
        return n
    except Exception:
        return 0


ROBOT_NONE = "No new notes from the member or their agent."
ROBOT_SIDE = ("These notes are for the business's main robot: it reads them at the start of its next step. Read them "
              "as context — they stay waiting for it.")
ROBOT_ENDED = ("You ended this step (`hcb done` / `hcb blocked`): these notes stay waiting — your next step's "
               "instructions carry them.")
ROBOT_WAIT = ("You carry out an instruction in this run — these notes are not part of it: they stay waiting, and your "
              "next step's instructions carry them in full. Read them now only as context for the instruction.")
ROBOT_RECENT = ("The notes read in the last 7 days — by you or an earlier step. A look only: nothing is marked. Each is "
                "still the member's advice unless a later note or answer replaced it.")


def _robot_view(n: dict) -> dict:
    return {"id": n["id"], "from": n["by"], "written": _utc(n["created_at"]), "text": n["text"]}


def robot_take(b: dict, run_id: str | None) -> dict:
    run = db.q1("SELECT id, kind, status, signal, business_id, meta FROM runs WHERE id=?",
                (run_id,)) if run_id else None
    main = bool(run and run["kind"] == "main" and run["status"] == "running" and run["business_id"] == b["id"])
    ended = main and bool(run["signal"])
    waits = main and not ended and steer_run(run)
    now, shut = time.time(), waits and _shut(b["id"], run_id)
    with db._write_lock:
        rows = db.q("SELECT * FROM robot_notes WHERE business_id=? AND status='pending' ORDER BY id LIMIT ?",
                    (b["id"], NOTES_PENDING_MAX + 5))
        shown = _budget(rows, NOTES_PROMPT_CHARS)
        take = shown if main and not ended and not waits else []
        if take:
            conn = db.connect()
            try:
                _claim(conn, [n["id"] for n in take], run_id, "hcb", now)
                conn.commit()
            except Exception:
                conn.rollback()
                raise
        if waits and shown:
            meta, ids = db.jload((db.q1("SELECT meta FROM runs WHERE id=?", (run_id,)) or {}).get("meta"), {}) or {}, [n["id"] for n in shown]
            had, more, idle = meta.get("notes_waiting") or [], meta.get("notes_more") or [], meta.get("notes_idle") or []
            new = [i for i in ids if i not in had or i in more]
            if new or idle and bool(meta.get("notes_shut")) != bool(shut):
                db.x("UPDATE runs SET meta=json_set(COALESCE(meta,'{}'), '$.notes_waiting', json(?), '$.notes_more', json(?), "
                     "'$.notes_idle', json(?), '$.notes_shut', json(?)) WHERE id=?",
                     (db.jdump([*had, *(i for i in ids if i not in had)]), db.jdump([i for i in more if i not in ids]),
                      db.jdump([*idle, *(i for i in new if i not in idle)]), db.jdump(bool(shut)), run_id))
    if take:
        events.state(b["id"], "notes")
    more = len(rows) - len(shown)
    tail = (f" {more} more note{' waits' if more == 1 else 's wait'} — run `hcb notes` again." if more and take else "")
    note = (ROBOT_NONE if not shown else (prompts.NOTES_RULE + tail) if take else ROBOT_ENDED if ended else
            ROBOT_WAIT if waits else ROBOT_SIDE)
    return {"notes": [_robot_view(n) for n in shown], "read": bool(take), "more": more, "note": note}


def robot_recent(b: dict) -> dict:
    """`hcb notes --recent`: the notes read in the last RECENT_WINDOW_S, newest first (RECENT_SHOWN and NOTES_PROMPT_CHARS at most) — a look only, nothing is marked."""
    now = time.time()
    rows = db.q("SELECT * FROM (SELECT n.*, r.title run_title FROM robot_notes n LEFT JOIN runs r ON "
                "r.id=n.delivered_run WHERE n.business_id=? AND n.status='delivered' ORDER BY n.id DESC LIMIT ?) WHERE "
                "delivered_at>? ORDER BY id DESC", (b["id"], 2 * RECENT_SHOWN, now - RECENT_WINDOW_S))
    shown = _budget(rows[:RECENT_SHOWN], NOTES_PROMPT_CHARS)
    return {"notes": [{**_robot_view(n), "read": _utc(n["delivered_at"]), "read_by": n.get("run_title")}
                      for n in shown], "read": False, "more": len(rows) - len(shown), "note": ROBOT_RECENT}


_told: dict[str, tuple[int, float]] = {}
_told_lock = threading.Lock()
TOLD_KEEP = 500


def notice(business_id: str | None, run_id: str | None) -> str | None:
    if not business_id or not run_id:
        return None
    try:
        r = db.q1("SELECT COUNT(*) n, MAX(id) m FROM robot_notes WHERE business_id=? AND status='pending'",
                  (business_id,))
        if not r or not r["n"]:
            return None
        newest, now = int(r["m"]), time.time()
        with _told_lock:
            last = _told.get(run_id)
        if last and last[0] >= newest and now - last[1] < NOTICE_EVERY_S:
            return None
        run = db.q1("SELECT kind, signal, json_extract(meta, '$.steer') steer FROM runs WHERE id=?", (run_id,))
        if not run or run["kind"] != "main" or run["signal"] or run["steer"]:
            return None
        with _told_lock:
            _told[run_id] = (newest, now)
            while len(_told) > TOLD_KEEP:
                _told.pop(next(iter(_told)))
        who = [x["who"] or "the member" for x in db.q(
            'SELECT "by" who, MAX(id) m FROM robot_notes WHERE business_id=? AND status=\'pending\' GROUP BY "by" '
            "ORDER BY m DESC LIMIT 4", (business_id,))] or ["the member"]
        return notice_words(int(r["n"]), who)
    except Exception:
        return None


NOTICE_WORDS = {
    "one": "A note from {who} waits for you",
    "many": "{n} notes from {who} wait for you",
    "and": " and ",
}


def notice_words(n: int, who: str | list[str]) -> str:
    names = [who] if isinstance(who, str) else list(dict.fromkeys(who)) or ["the member"]
    by = names[0] if len(names) == 1 else ", ".join(names[:-1]) + NOTICE_WORDS["and"] + names[-1]
    head = NOTICE_WORDS["one"].format(who=by) if n == 1 else NOTICE_WORDS["many"].format(n=n, who=by)
    return (f"{head}: read {'it' if n == 1 else 'them'} with `hcb notes` when you reach a good point — advice, not "
            "orders; nothing stops your current work.")



def undelivered(b: dict, now: float | None = None) -> dict | None:
    now = now or time.time()
    old = db.q("SELECT id, created_at FROM robot_notes WHERE business_id=? AND status='pending' AND created_at<? "
               "ORDER BY id LIMIT 30", (b["id"], now - UNDELIVERED_S))
    if not old:
        return None
    first = min(float(n["created_at"]) for n in old)
    for r in db.q("SELECT id, title, started_at, meta FROM runs WHERE business_id=? AND started_at>? AND kind='main' "
                  "AND pid IS NOT NULL ORDER BY started_at LIMIT 20", (b["id"], first)):
        m = db.jload(r["meta"], {}) or {}
        at = m.get("notes_at")
        seen, left = int(m.get("notes_seen_max") or 0), {*(m.get("notes_more") or []), *(m.get("notes_waiting") or [])}
        late = [n for n in old
                if (at is None and float(r["started_at"]) > float(n["created_at"]))
                or (at is not None and float(at) > float(n["created_at"]) and n["id"] <= seen and n["id"] not in left)]
        if late:
            return {"notes": late, "run": {k: r[k] for k in ("id", "title", "started_at")}}
    return None


def repend_unstarted(b: dict, apply: bool = True, now: float | None = None) -> list[dict]:
    now = now or time.time()
    rows = db.q("SELECT n.id, n.delivered_run run_id, r.title run_title, r.status run_status FROM robot_notes n "
                "JOIN runs r ON r.id=n.delivered_run WHERE n.business_id=? AND n.status='delivered' AND "
                "n.delivered_via='run' AND n.delivered_at>? AND r.pid IS NULL AND r.status IN "
                "('failed','stopped','interrupted') ORDER BY n.id LIMIT 50", (b["id"], now - REPEND_WINDOW_S))
    if rows and apply:
        ids = [r["id"] for r in rows]
        db.x(f"UPDATE robot_notes SET status='pending', delivered_at=NULL, delivered_run=NULL, delivered_via='' "
             f"WHERE id IN ({_marks(len(ids))}) AND status='delivered'", ids)
        events.state(b["id"], "notes")
    return rows


def screen(b: dict, now: float | None = None) -> dict | None:
    """reconcile.screen's `notes`: the notes waiting for the robot (how many, the oldest's age) beside the last main run's start — None when none waits."""
    now = now or time.time()
    r = db.q1("SELECT COUNT(*) n, MIN(created_at) oldest FROM robot_notes WHERE business_id=? AND status='pending'",
              (b["id"],))
    if not r or not r["n"]:
        return None
    last = db.q1("SELECT MAX(started_at) s FROM (SELECT started_at FROM runs WHERE business_id=? AND kind='main' "
                 "ORDER BY created_at DESC LIMIT 20)", (b["id"],)) or {}
    n, oldest, started = int(r["n"]), float(r["oldest"]), last.get("s")
    return {"pending": n, "oldest_pending_ago_s": int(now - oldest),
            "last_main_started_ago_s": int(now - float(started)) if started else None,
            "line": f"{_plural(n, 'note')} wait{'s' if n == 1 else ''} for the robot (the oldest {_ago(oldest, now)}) — "
                    + (f"its last main run started {_ago(started, now)}" if started else "no main run started yet")}



@router.get("/api/businesses/{bid}/notes")
def get_notes(bid: str):
    return list_notes(_biz(bid))


@router.post("/api/businesses/{bid}/notes")
def post_note(bid: str, request: Request, body: Any = Body(default=None)):
    """A note for the robot."""
    who = caller.label(request)
    b = _biz(bid)
    out = add_note(b, body, who)
    from . import answer_router
    if caller.is_member(who) and answer_router.enabled():
        try:
            routed = answer_router.route_text(db.business(bid) or b, out["note"]["text"], who, "note",
                                              note_id=out["note"]["id"])
        except Exception as e:
            events.emit("error", f"routing note #{out['note']['id']} failed: {e}", business_id=bid)
            return out
        out["routed"] = answer_router.reply(routed)
        if routed.get("decision") in ("act_now", "tell_running_robot"):
            out["said"] = answer_router.WORDS["note_said"].format(nid=out["note"]["id"], said=routed["said"])
    return out


@router.post("/api/businesses/{bid}/notes/{nid}/withdraw")
def post_withdraw(bid: str, nid: int, request: Request):
    return withdraw(_biz(bid), nid, caller.label(request))


@router.post("/api/notes/{nid}/withdraw")
def post_withdraw_note(nid: int, request: Request):
    """The same by the note's id alone (the helper's `withdraw NID`)."""
    n = db.q1("SELECT business_id FROM robot_notes WHERE id=?", (nid,))
    if not n:
        raise HTTPException(404, "no such note")
    return withdraw(_biz(n["business_id"]), nid, caller.label(request))
