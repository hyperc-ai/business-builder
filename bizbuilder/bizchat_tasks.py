from __future__ import annotations

import datetime as dt
import logging
import math
import os
import re
import zoneinfo
from typing import Any

from fastapi import APIRouter, Body, HTTPException, Request, Response

from . import bizchat, codex_runner, db, events, llm
from . import bizchat_harness as harness
from .vault import scrub as _scrub

log = logging.getLogger("bizbuilder.bizchat")
router = APIRouter()

KINDS = ("followup", "background")
OPEN = ("scheduled", "running")
TITLE_MAX = 80
BRIEF_MAX = 4000
OPEN_PER_CHAT = 10
OPEN_PER_BUSINESS = 20
AHEAD_MAX_S = 90 * 86400
EVERY_MIN_S = 3600.0
EVERY_MAX_S = 30 * 86400.0
REPEAT_MAX = 30
REPEAT_DEFAULT = 7
SOON_S = 30.0
CHAIN_MAX = 3
CREATED_PER_DAY = 20
JOBS_ENV = "HCB_BIZCHAT_JOBS_CAP"
JOBS_DEFAULT = 2
JOB_RUN_MAX_S = 2 * 3600
JOB_STALL_S = 15 * 60
JOB_RESTARTS_MAX = 1
LIMIT_RETRY_S = 300.0
REPORT_MAX = 12000
RESULT_LINE = 300
LOG_MAX = 20
DONE_SHOWN = 10
OCC_MAX = 60
EST_S = {"followup": 600.0, "background": 1800.0}
TASK_ID_RE = harness.TASK_ID_RE
RUN_ID_RE = re.compile(r"^run_[0-9a-f]{10}$")
WATCH_DEFAULT_S = harness.WATCH_MAX_H * 3600.0
LIVE = ("queued", "running")
FOLLOW_GRACE_S = 45 * 60
FOLLOW_MAX = 20
NO_STORE = {"Cache-Control": "no-store"}

db.register_schema("""
CREATE TABLE IF NOT EXISTS bizchat_tasks (
  id TEXT PRIMARY KEY,
  chat_id TEXT NOT NULL,
  business_id TEXT NOT NULL,
  kind TEXT NOT NULL,
  title TEXT NOT NULL,
  brief TEXT NOT NULL,
  status TEXT NOT NULL,
  due_at REAL,
  slot REAL,
  every_s REAL,
  times INTEGER NOT NULL DEFAULT 1,
  fired INTEGER NOT NULL DEFAULT 0,
  anchor TEXT,
  run_id TEXT,
  restarts INTEGER NOT NULL DEFAULT 0,
  wait TEXT,
  result TEXT,
  log TEXT,
  depth INTEGER NOT NULL DEFAULT 0,
  created_by TEXT NOT NULL,
  created_run TEXT,
  created_at REAL NOT NULL,
  updated_at REAL NOT NULL,
  last_at REAL,
  ended_at REAL
);
CREATE INDEX IF NOT EXISTS bizchat_tasks_due ON bizchat_tasks(status, due_at);
CREATE INDEX IF NOT EXISTS bizchat_tasks_biz ON bizchat_tasks(business_id, status, updated_at);
CREATE INDEX IF NOT EXISTS bizchat_tasks_chat ON bizchat_tasks(chat_id, status);


CREATE TABLE IF NOT EXISTS business_documents (
  task_id TEXT PRIMARY KEY REFERENCES bizchat_tasks(id) ON DELETE CASCADE,
  business_id TEXT NOT NULL,
  kind TEXT NOT NULL,
  name TEXT NOT NULL,
  stage TEXT NOT NULL,
  business_status TEXT NOT NULL,
  headline TEXT,
  content BLOB
);
CREATE INDEX IF NOT EXISTS business_documents_biz ON business_documents(business_id, kind);
""")
db.ensure_column("bizchat_tasks", "watch_run", "TEXT")

WORDS = {
    "followup": "Follow-up", "background": "Background task",
    "scheduled": "Scheduled", "running": "Running", "done": "Done", "failed": "Stopped", "cancelled": "Cancelled",
    "when": "{at} · {rel}",
    "running_since": "Running since {at} · {dur}",
    "ended": "{status} {at}",
    "repeat": "every {every} · {n} of {of} done",
    "by_chat": "Set by the chat", "by_member": "Set by you",
    "anchor_now": "now",
    "anchor_event": "{off}{name}",
    "anchor_menu": "{off}the next menu",
    "anchor_run": "when “{title}” ends",
    "when_run": "{anchor} — at the latest {at} · {rel}",
    "before": "{span} before ", "after": "{span} after ", "at": "at ",
    "wait_cap": "Waiting — another background task of the chat is running.",
    "wait_resources": "Waiting — the machine is short of memory or disk.",
    "wait_why": "Waiting — {why}",
    "bad_kind": "kind: followup (this chat continues by itself at that time) or background (a task of its own runs "
                "beside the chat).",
    "bad_title": "title: one line, at most 80 characters.",
    "bad_brief": "brief: what to do, at most 4,000 characters.",
    "bad_when": "When: give one of `in` (\"90min\", \"3h\", \"1d\"), `at` (an ISO time such as 2026-12-10T09:00:00Z; "
                "without a zone it is the schedule's own), `event` (an event id of the business's schedule, with an "
                "optional `offset` such as \"-30min\") or `next_menu`: true (with an optional `offset`).",
    "followup_when": "A follow-up needs a time: `in`, `at`, `event` or `next_menu` — or `after_run` (a robot run's "
                     "id: it fires when that run ends).",
    "bad_run": "after_run: “{id}” is not a run of this business — GET $APP/api/runs?business_id=$HCB_BUSINESS_ID"
               "&include_closed=true lists them (a queued run too).",
    "run_ended": "That run has ended already ({status}) — look at it now instead.",
    "run_standing": "That run is the business's standing scheduler (collectors and monitors): it never ends — give a "
                    "robot run's id, or a time with `in`.",
    "run_followup_only": "after_run is for a follow-up (\"kind\": \"followup\"), once (no `every`); `in` or `at` "
                         "may give the longest wait (12 hours when neither is given).",
    "past": "That time has passed — give a time at least a minute ahead.",
    "too_far": "At most 90 days ahead.",
    "bad_every": "every: at least 1 hour (\"1h\", \"1d\") and at most 30 days; times: 2 to 30.",
    "no_event": "The business's schedule has no event “{id}” — its events: {ids}.",
    "no_event_soon": "The event “{id}” does not come within 90 days.",
    "no_menu": "No menu is scheduled: the business's schedule has no next menu.",
    "too_many": "This chat has {n} open tasks already — cancel one first (GET $APP/api/chat-agent/tasks).",
    "too_many_biz": "This business has {n} open chat tasks already — cancel one first.",
    "unknown_task": "unknown task",
    "not_open": "This task has ended already.",
    "agent_only": "These routes are the Business chat's own.",
    "job_cannot": "A background task cannot set or cancel tasks — put it in your report: the chat does it.",
    "chat_gone": "This chat was deleted — start a new one.",
    "chain": "This turn was started by a task, not by the member, and that chain of tasks is already 3 long — write "
             "what you would schedule into your answer; the member decides.",
    "per_day": "This chat has set {n} tasks in the last 24 hours — the most a day. Say in your answer what you would "
               "schedule; the member can ask again tomorrow.",
    "line_cancelled": "Cancelled: {title}",
    "line_failed": "Background task stopped: {title} — {why}",
    "why_restart": "the app restarted twice while it worked",
    "why_stall": "nothing happened for 15 minutes",
    "why_cap": "it ran for 2 hours, the most a background task runs",
    "why_budget": "your HyperC balance or plan does not cover it right now",
    "why_upstream": "DeepSeek was busy — it runs again only if you ask",
    "why_limit": "{why}",
    "why_stopped": "it was stopped",
    "why_no_report": "it finished without a report",
    "why_error": "{why}",
    "card_title": "The chat's tasks",
    "card_text": "Follow-ups and background tasks the Business chat set for itself — on the timeline too. A follow-up "
                 "continues the chat at its time; a background task runs beside it (code, its own browser) and "
                 "reports back in the chat.",
    "empty": "Nothing scheduled. Ask the chat to look again later, or to run something in the background.",
    "cancel": "Cancel", "run_now": "Run now", "open_chat": "Open the chat", "earlier": "Earlier",
    "lane": "Chat tasks",
    "lane_fired": "Ran", "lane_done": "Done", "lane_failed": "Stopped", "lane_interrupted": "Interrupted — ran again",
    "cancel_confirm": "Cancel “{title}”? It will not run again.",
}

_wait_said: dict[str, str] = {}


class Bad(Exception):
    pass



def _fail(status: int, detail: Any) -> HTTPException:
    return HTTPException(status, detail, headers=dict(NO_STORE))


def _jl(v: Any, default: Any = None) -> Any:
    return db.jload(v, default) if isinstance(v, str) else (v if v is not None else default)


def task(tid: str | None) -> dict | None:
    return db.q1("SELECT t.*, d.kind AS document_kind, d.name AS document_name, d.stage AS document_stage, "
                 "d.business_status FROM bizchat_tasks t LEFT JOIN business_documents d ON d.task_id=t.id "
                 "WHERE t.id=?", (tid,)) if tid else None


def _one_line(text: Any, n: int) -> str:
    s = " ".join(str(text or "").split())
    return s if len(s) <= n else s[:n - 1].rstrip() + "…"


def jobs_cap() -> int:
    try:
        return max(1, int(os.environ.get(JOBS_ENV, "") or JOBS_DEFAULT))
    except ValueError:
        return JOBS_DEFAULT


def _tz(b: dict) -> zoneinfo.ZoneInfo:
    from . import schedule
    try:
        return schedule._tz(schedule.effective(b)[0])
    except Exception:
        return zoneinfo.ZoneInfo("UTC")


def _fmt(ts: float, tz: zoneinfo.ZoneInfo) -> str:
    from . import schedule
    return schedule._fmt_day(ts, tz)


def _span(s: float) -> str:
    from . import schedule
    return schedule._span(s)


def every_words(s: float) -> str:
    if s >= 86400 and s % (7 * 86400) == 0:
        n = int(s // (7 * 86400))
        return f"{n} week{'s' if n != 1 else ''}"
    if s >= 86400 and s % 86400 == 0:
        n = int(s // 86400)
        return f"{n} day{'s' if n != 1 else ''}"
    return _span(s)


def _rel(ts: float, now: float) -> str:
    from . import schedule
    return schedule._rel(ts, now)


def open_count(bid: str) -> int:
    return int(db.q1("SELECT COUNT(*) AS n FROM bizchat_tasks WHERE business_id=? AND status IN ('scheduled',"
                     "'running')", (bid,))["n"])


def changed(bid: str | None) -> None:
    """Tell the business's open pages: the chat panel's clock (its count) and the Schedule tab (business.js STATE_TABS chat_tasks)."""
    if not bid:
        return
    try:
        events.state(bid, "chat_tasks", business=bid, open=open_count(bid))
    except Exception:
        pass


def _log_add(t: dict, entry: dict) -> str:
    lg = _jl(t.get("log"), []) or []
    lg = [e for e in lg if isinstance(e, dict)][-(LOG_MAX - 1):] + [entry]
    return db.jdump(lg)



def _offset(v: Any) -> float:
    from . import timeline
    if v in (None, "", 0):
        return 0.0
    s = timeline.seconds(v)
    if s is None or abs(s) > 7 * 86400:
        raise Bad(WORDS["bad_when"])
    return float(s)


def _off_words(off: float) -> str:
    if not off:
        return WORDS["at"]
    return (WORDS["before"] if off < 0 else WORDS["after"]).format(span=_span(abs(off)))


def parse_when(body: dict, b: dict, now: float, kind: str) -> tuple[float, str | None]:
    """(due_at, the anchor's words or None) from the body's one of `in`, `at`, `event` (+ `offset`), `next_menu` (+ `offset`); a background task without one starts now."""
    from . import schedule, timeline
    keys = [k for k in ("in", "at", "event", "next_menu") if body.get(k) not in (None, "", False)]
    if len(keys) > 1:
        raise Bad(WORDS["bad_when"])
    if not keys:
        if kind == "background":
            return now, WORDS["anchor_now"]
        raise Bad(WORDS["followup_when"])
    k, anchor = keys[0], None
    if k == "in":
        s = timeline.seconds(body["in"])
        if s is None or s <= 0:
            raise Bad(WORDS["bad_when"])
        due = now + float(s)
    elif k == "at":
        due = _at(body["at"], _tz(b))
    elif k == "event":
        doc = schedule.effective(b)[0] or {}
        evs = {str(e.get("id")): e for e in doc.get("events") or [] if isinstance(e, dict) and e.get("id")}
        eid = str(body["event"])
        if eid not in evs:
            raise Bad(WORDS["no_event"].format(id=_one_line(eid, 40), ids=", ".join(evs) or "none"))
        off = _offset(body.get("offset"))
        occ = [o for o in schedule._event_occ(doc, now - abs(off) - 86400, now + AHEAD_MAX_S)
               if o.get("event_id") == eid and o["at"] + off > now + SOON_S]
        if not occ:
            raise Bad(WORDS["no_event_soon"].format(id=eid))
        due = occ[0]["at"] + off
        anchor = WORDS["anchor_event"].format(off=_off_words(off), name=evs[eid].get("name") or eid)
    else:
        doc = schedule.effective(b)[0]
        off = _offset(body.get("offset"))
        nxt = schedule.next_run(doc, now - min(off, 0.0) + SOON_S)
        if not nxt:
            raise Bad(WORDS["no_menu"])
        due = float(nxt["at"]) + off
        anchor = WORDS["anchor_menu"].format(off=_off_words(off))
    if not math.isfinite(due):
        raise Bad(WORDS["bad_when"])
    if kind == "followup" and due < now + SOON_S:
        raise Bad(WORDS["past"])
    if kind == "background" and due < now - 60:
        raise Bad(WORDS["past"])
    if due > now + AHEAD_MAX_S:
        raise Bad(WORDS["too_far"])
    return max(due, now), anchor


def _at(v: Any, tz: zoneinfo.ZoneInfo) -> float:
    if isinstance(v, bool):
        raise Bad(WORDS["bad_when"])
    if isinstance(v, (int, float)):
        if not math.isfinite(float(v)):
            raise Bad(WORDS["bad_when"])
        return float(v)
    s = str(v or "").strip()
    if not s or len(s) > 40:
        raise Bad(WORDS["bad_when"])
    try:
        d = dt.datetime.fromisoformat(s.replace("Z", "+00:00").replace("z", "+00:00"))
    except ValueError:
        raise Bad(WORDS["bad_when"]) from None
    if d.tzinfo is None:
        d = d.replace(tzinfo=tz)
    return d.timestamp()


def _repeat(body: dict) -> tuple[float | None, int]:
    from . import timeline
    ev = body.get("every")
    if ev in (None, "", 0):
        if body.get("times") not in (None, "", 1):
            raise Bad(WORDS["bad_every"])
        return None, 1
    s = timeline.seconds(ev)
    if s is None or s < EVERY_MIN_S or s > EVERY_MAX_S:
        raise Bad(WORDS["bad_every"])
    n = body.get("times", REPEAT_DEFAULT)
    if isinstance(n, bool) or not isinstance(n, (int, float, str)):
        raise Bad(WORDS["bad_every"])
    try:
        n = int(n)
    except (ValueError, OverflowError):
        raise Bad(WORDS["bad_every"]) from None
    if not 2 <= n <= REPEAT_MAX:
        raise Bad(WORDS["bad_every"])
    return float(s), n


def _next_due(t: dict, now: float) -> float | None:
    """After this occurrence — `t` as it was before it fired (its `fired` not counting it) — the next one, or None when it was the last."""
    every = t.get("every_s")
    if not every or int(t["fired"]) + 1 >= int(t["times"] or 1):
        return None
    d = float(t.get("slot") or t["due_at"] or now) + float(every)
    while d <= now:
        d += float(every)
    return d



def create(c: dict, body: dict, *, by: str, run_id: str | None = None, now: float | None = None,
           document_kind: str | None = None) -> dict:
    """A new task of chat `c` from the agent's body (Bad with the words)."""
    now = float(now if now is not None else db.now())
    body = body if isinstance(body, dict) else {}
    kind = body.get("kind")
    if kind not in KINDS:
        raise Bad(WORDS["bad_kind"])
    title = body.get("title")
    if not isinstance(title, str) or not title.strip() or "\n" in title.strip() or len(title.strip()) > TITLE_MAX:
        raise Bad(WORDS["bad_title"])
    brief = body.get("brief")
    if not isinstance(brief, str) or not brief.strip() or len(brief) > BRIEF_MAX:
        raise Bad(WORDS["bad_brief"])
    b = db.business(c["business_id"])
    if not b:
        raise Bad(WORDS["chat_gone"])
    watch = _watched(body, b, kind)
    if watch and not any(body.get(k) not in (None, "", False) for k in ("in", "at")):
        due = now + WATCH_DEFAULT_S
    else:
        due, anchor = parse_when(body, b, now, kind)
    if watch:
        anchor = WORDS["anchor_run"].format(title=_one_line(_scrub(str(watch.get("title") or watch["id"])), 80))
    every, times = _repeat(body)
    depth = _depth_of(run_id)
    if depth > CHAIN_MAX:
        raise Bad(WORDS["chain"])
    title, brief = _scrub(" ".join(title.split())), _scrub(brief.strip())
    tid = db.new_id("ct")
    with bizchat._tx() as conn:
        def count(sql: str, args: tuple) -> int:
            return int(conn.execute(sql, args).fetchone()[0])
        n = count("SELECT COUNT(*) FROM bizchat_tasks WHERE chat_id=? AND status IN ('scheduled','running')",
                  (c["id"],))
        if n >= OPEN_PER_CHAT:
            raise Bad(WORDS["too_many"].format(n=n))
        nb = count("SELECT COUNT(*) FROM bizchat_tasks WHERE business_id=? AND status IN ('scheduled','running')",
                   (b["id"],))
        if nb >= OPEN_PER_BUSINESS:
            raise Bad(WORDS["too_many_biz"].format(n=nb))
        day = count("SELECT COUNT(*) FROM bizchat_tasks WHERE chat_id=? AND created_at>?", (c["id"], now - 86400))
        if day >= CREATED_PER_DAY:
            raise Bad(WORDS["per_day"].format(n=day))
        if document_kind and count(
                "SELECT COUNT(*) FROM business_documents d JOIN bizchat_tasks t ON t.id=d.task_id "
                "WHERE d.business_id=? AND d.kind=? AND t.status IN ('scheduled','running')", (b["id"], document_kind)):
            raise Bad("The agent is already preparing this document.")
        conn.execute("INSERT INTO bizchat_tasks(id, chat_id, business_id, kind, title, brief, status, due_at, slot, "
                     "every_s, times, fired, anchor, watch_run, depth, created_by, created_run, created_at, updated_at) "
                     "VALUES (?,?,?,?,?,?,'scheduled',?,?,?,?,0,?,?,?,?,?,?,?)",
                     (tid, c["id"], b["id"], kind, title, brief, due, due, every, times, anchor,
                      watch["id"] if watch else None, depth, by, run_id, now, now))
        if document_kind:
            conn.execute("INSERT INTO business_documents(task_id, business_id, kind, name, stage, business_status) "
                         "VALUES (?,?,?,?,?,?)", (tid, b["id"], document_kind, _scrub(b["name"]), b["stage"], b["status"]))
    changed(b["id"])
    if due <= now + 1:
        bizchat._spawn(fire, tid)
    return task(tid)


def _watched(body: dict, b: dict, kind: str) -> dict | None:
    """The robot run a follow-up's `after_run` names — one of this business's (never a chat's: those have no business), not ended yet — or None without one."""
    rid = body.get("after_run")
    if rid in (None, "", False):
        return None
    if kind != "followup" or body.get("every") not in (None, "", 0) or body.get("times") not in (None, "", 1) \
            or any(body.get(k) not in (None, "", False) for k in ("event", "next_menu")):
        raise Bad(WORDS["run_followup_only"])
    if not isinstance(rid, str) or not RUN_ID_RE.match(rid):
        raise Bad(WORDS["bad_run"].format(id=_one_line(rid, 40)))
    r = db.q1("SELECT id, business_id, status, title, kind FROM runs WHERE id=?", (rid,))
    if not r or r.get("business_id") != b["id"]:
        raise Bad(WORDS["bad_run"].format(id=rid))
    if r.get("kind") == "scheduler":
        raise Bad(WORDS["run_standing"])
    if r["status"] not in LIVE:
        raise Bad(WORDS["run_ended"].format(status=r["status"]))
    return r


def _successor(r: dict) -> dict | None:
    """The run that carries on a robot run an app restart interrupted or an error ended: its resume or retry — a side run's names it (parent_run), a main run's is the business's next main run made after it."""
    return db.q1("SELECT id, status, title, kind, business_id, ended_at, created_at FROM runs WHERE business_id=? AND "
                 "id!=? AND created_at>=? AND kind!='scheduler' AND (parent_run=? OR (?='main' AND kind='main')) "
                 "ORDER BY created_at LIMIT 1",
                 (r["business_id"], r["id"], float(r.get("created_at") or 0), r["id"], r.get("kind") or ""))


def _watch_end(t: dict, now: float | None = None) -> dict | None:
    """The watched run of an `after_run` follow-up when its work has ended ({id, status, title}; a run that is gone: status 'gone'), else None — also for a task that watches nothing."""
    rid = t.get("watch_run")
    if not rid or t.get("kind") != "followup":
        return None
    now = float(now if now is not None else db.now())
    r = db.q1("SELECT id, status, title, kind, business_id, ended_at, created_at FROM runs WHERE id=?", (rid,))
    if r is None:
        return {"id": rid, "status": "gone", "title": ""}
    end: dict | None = None
    for _ in range(FOLLOW_MAX):
        if r["status"] in LIVE:
            break
        if r["status"] not in ("interrupted", "failed"):
            end = r
            break
        nxt = _successor(r)
        if nxt is None:
            if now - float(r.get("ended_at") or r.get("created_at") or now) > FOLLOW_GRACE_S:
                end = r
            break
        r = nxt
    else:
        end = None if r["status"] in LIVE else r
    if r["id"] != rid:
        codex_runner.claim("UPDATE bizchat_tasks SET watch_run=?, updated_at=? WHERE id=? AND status='scheduled' AND "
                           "watch_run=?", (r["id"], now, t["id"], rid))
        t["watch_run"] = r["id"]
    return end


def _depth_of(run_id: str | None) -> int:
    run = bizchat._run(run_id) if run_id else None
    cm = harness.chat_meta(run)
    if not run or cm.get("attended", True):
        return 0
    ids = [t for t in cm.get("from_tasks") or [] if isinstance(t, str)][:20]
    rows = db.q(f"SELECT depth FROM bizchat_tasks WHERE id IN ({','.join('?' * len(ids))})", ids) if ids else []
    return 1 + max([int(r["depth"] or 0) for r in rows] or [CHAIN_MAX])


def cancel(t: dict, *, by: str) -> bool:
    """End an open task: scheduled ones never fire again, a running one is stopped (its settle then writes nothing more)."""
    now = db.now()
    with bizchat._lock_of(t["chat_id"]):
        with bizchat._tx() as conn:
            row = conn.execute("SELECT status, run_id FROM bizchat_tasks WHERE id=?", (t["id"],)).fetchone()
            cur = conn.execute("UPDATE bizchat_tasks SET status='cancelled', ended_at=?, updated_at=?, wait=NULL, "
                               "log=? WHERE id=? AND status IN ('scheduled','running')",
                               (now, now, _log_add(t, {"at": now, "status": "cancelled", "by": by}), t["id"]))
            if cur.rowcount == 0 or row is None:
                return False
            was, rid = row[0], row[1]
            conn.execute("UPDATE bizchat_messages SET status='cancelled', updated_at=? WHERE chat_id=? AND role='task' "
                         "AND status='queued' AND json_extract(CASE WHEN json_valid(meta) THEN meta ELSE '{}' END, "
                         "'$.task')=?", (now, t["chat_id"], t["id"]))
            c = bizchat.chat(t["chat_id"])
            if by == "member" and c and c["status"] == "active":
                bizchat._insert_line(conn, t["chat_id"], "task", WORDS["line_cancelled"].format(title=t["title"]),
                                     "done", meta={"task": t["id"], "kind": "cancelled", "title": t["title"]})
    if was == "running" and rid:
        bizchat._mark_stop(rid, "cancel")
        bizchat._spawn(codex_runner.stop, rid, "the chat's task was cancelled")
    bizchat._signal(t["chat_id"])
    changed(t["business_id"])
    return True


def cancel_chat(cid: str) -> int:
    """A chat deleted: its open tasks end (quietly)."""
    n = 0
    for t in db.q("SELECT * FROM bizchat_tasks WHERE chat_id=? AND status IN ('scheduled','running')", (cid,)):
        n += 1 if cancel(t, by="chat") else 0
    return n


def run_now(t: dict) -> bool:
    now = db.now()
    ok = codex_runner.claim("UPDATE bizchat_tasks SET due_at=?, updated_at=? WHERE id=? AND status='scheduled'",
                            (now, now, t["id"]))
    if ok:
        changed(t["business_id"])
        bizchat._spawn(fire, t["id"])
    return ok


def forget(bid: str, cids: list[str]) -> None:
    """A business deleted (bizchat.forget, its runs stopped already): its tasks' rows and the folders of its chats' background runs and code."""
    rows = db.q("SELECT id FROM bizchat_tasks WHERE business_id=?", (bid,))
    db.x("DELETE FROM bizchat_tasks WHERE business_id=?", (bid,))
    for r in rows:
        bizchat._rmtree(harness.job_of(r["id"]))
        bizchat._rmtree(harness.job_home_of(r["id"]))
    for cid in cids:
        bizchat._rmtree(harness.code_of(cid))
        bizchat._rmtree(harness.tasks_code_of(cid))
    _wait_said.clear()


def prune(now: float) -> None:
    """Ended tasks' run folders after KEEP_DAYS; the rows stay (the timeline's past)."""
    cut = now - bizchat.KEEP_DAYS * 86400
    for r in db.q("SELECT id FROM bizchat_tasks WHERE kind='background' AND status NOT IN ('scheduled','running') "
                  "AND COALESCE(ended_at, updated_at)<?", (cut,)):
        bizchat._rmtree(harness.job_of(r["id"]))
        bizchat._rmtree(harness.job_home_of(r["id"]))



SWEEP_S = 300.0


def _sweep(now: float) -> None:
    for t in db.q("SELECT * FROM bizchat_tasks WHERE status='running' AND updated_at<?", (now - SWEEP_S,)):
        r = bizchat._run(t.get("run_id")) if t.get("run_id") else None
        if r is None:
            codex_runner.claim("UPDATE bizchat_tasks SET status='scheduled', fired=MAX(0, fired-1), run_id=NULL, "
                               "due_at=?, updated_at=? WHERE id=? AND status='running' AND run_id IS ?",
                               (now, now, t["id"], t.get("run_id")))
            changed(t["business_id"])
            continue
        settled = bizchat._meta(r).get("chat_settled")
        if r["status"] in bizchat.ENDED and settled and now - float(settled) > SWEEP_S:
            why = _why(r, bizchat.outcome(r))
            nxt = _next_due({**t, "fired": int(t["fired"]) - 1}, now)
            end = {"at": float(r.get("started_at") or t.get("last_at") or now), "end": now, "run": r["id"],
                   "status": "failed"}
            with bizchat._tx() as conn:
                cur = conn.execute(
                    "UPDATE bizchat_tasks SET status=?, due_at=?, slot=COALESCE(?, slot), ended_at=?, restarts=0, "
                    "result=?, log=?, updated_at=? WHERE id=? AND status='running' AND run_id=?",
                    ("scheduled" if nxt else "failed", nxt, nxt, None if nxt else now, _one_line(why, RESULT_LINE),
                     _log_add(t, end), now, t["id"], r["id"]))
                c = bizchat.chat(t["chat_id"])
                if cur.rowcount and c and c["status"] == "active":
                    bizchat._insert_line(conn, t["chat_id"], "task", WORDS["line_failed"].format(title=t["title"],
                                                                                              why=why), "done",
                                         meta={"task": t["id"], "kind": "failed", "title": t["title"],
                                               "run": r["id"]})
            changed(t["business_id"])


def tick(now: float | None = None) -> int:
    """Fire every due task (the loop's beat), after the sweep of the stuck ones."""
    now = float(now if now is not None else db.now())
    try:
        _sweep(now)
    except Exception as e:
        log.warning("bizchat tasks: the sweep failed: %s", e, exc_info=True)
    n = 0
    rows = db.q("SELECT id FROM bizchat_tasks WHERE status='scheduled' AND kind='followup' AND due_at<=? ORDER BY "
                "due_at LIMIT 100", (now,))
    rows += db.q("SELECT t.id FROM bizchat_tasks t LEFT JOIN runs r ON r.id=t.watch_run WHERE t.status='scheduled' "
                 "AND t.kind='followup' AND t.watch_run IS NOT NULL AND t.due_at>? AND (r.id IS NULL OR r.status NOT "
                 "IN ('queued','running')) ORDER BY t.due_at LIMIT 100", (now,))
    rows += db.q("SELECT id FROM bizchat_tasks WHERE status='scheduled' AND kind='background' AND due_at<=? ORDER BY "
                 "wait IS NOT NULL, due_at LIMIT 50", (now,))
    for t in rows:
        try:
            n += 1 if fire(t["id"], now) else 0
        except Exception as e:
            log.warning("bizchat task %s did not fire: %s", t["id"], e, exc_info=True)
    return n


def fire(tid: str, now: float | None = None) -> bool:
    """A due task: a follow-up queued in its chat, or a background run started."""
    if not bizchat._serving():
        return False
    now = float(now if now is not None else db.now())
    t = task(tid)
    if not t or t["status"] != "scheduled":
        return False
    if float(t["due_at"] or 0) > now and not _watch_end(t, now):
        return False
    c, b = bizchat.chat(t["chat_id"]), db.business(t["business_id"])
    if not c or c["status"] != ("documents" if t.get("document_kind") else "active") or not b:
        codex_runner.claim("UPDATE bizchat_tasks SET status='cancelled', ended_at=?, updated_at=? WHERE id=? AND "
                           "status='scheduled'", (now, now, tid))
        return False
    if t["kind"] == "followup":
        return _fire_followup(t, c, now)
    return bool(_start_job(t, c, b, now))


def _fire_followup(t: dict, c: dict, now: float) -> bool:
    nxt = _next_due(t, now)
    extra: dict[str, Any] = {}
    if t.get("watch_run"):
        r = _watch_end(t, now) or db.q1("SELECT id, status, title FROM runs WHERE id=?", (t["watch_run"],)) \
            or {"status": "gone", "title": ""}
        extra = {"after_run": r.get("id") or t["watch_run"], "run_status": r.get("status") or "gone",
                 "run_title": _one_line(r.get("title") or "", 120)}
    with bizchat._lock_of(c["id"]):
        with bizchat._tx() as conn:
            cur = conn.execute(
                "UPDATE bizchat_tasks SET fired=fired+1, last_at=?, status=?, due_at=?, slot=COALESCE(?, slot), "
                "ended_at=?, updated_at=?, wait=NULL, log=? WHERE id=? AND status='scheduled' AND due_at=? AND fired=?",
                (now, "scheduled" if nxt else "done", nxt, nxt, None if nxt else now, now,
                 _log_add(t, {"at": now, "status": "fired"}), t["id"], t["due_at"], t["fired"]))
            if cur.rowcount == 0:
                return False
            bizchat._insert_line(conn, c["id"], "task", t["brief"], "queued",
                                 meta={"task": t["id"], "kind": "followup", "title": t["title"],
                                       "set_at": t["created_at"], "n": int(t["fired"]) + 1, "of": int(t["times"]),
                                       **extra})
    bizchat._signal(c["id"], c["business_id"])
    changed(c["business_id"])
    bizchat._spawn(bizchat.kick, c["id"])
    return True


def _set_wait(t: dict, why: str, *, later: float | None = None) -> None:
    if (t.get("wait") or "") == why and later is None:
        return
    sets, args = "wait=?, updated_at=?", [why, db.now()]
    if later is not None:
        sets += ", due_at=?"
        args.append(later)
    codex_runner.claim(f"UPDATE bizchat_tasks SET {sets} WHERE id=? AND status='scheduled'", (*args, t["id"]))
    changed(t["business_id"])


def live_jobs() -> list[dict]:
    return [r for r in bizchat.live_runs() if harness.chat_meta(r).get("job")]


def _job_gate() -> str:
    """Why no background run may start now ('' when one may): the resources pause, the memory gate, JOBS_CAP."""
    from . import ops, ram
    try:
        if not ops.work_allowed():
            return WORDS["wait_resources"]
    except Exception:
        pass
    try:
        if ram.robot_start_hold()[0]:
            return WORDS["wait_resources"]
    except Exception:
        return WORDS["wait_resources"]
    return WORDS["wait_cap"] if len(live_jobs()) >= jobs_cap() else ""


def _start_job(t: dict, c: dict, b: dict, now: float) -> str | None:
    ok, why = bizchat.available()
    if not ok:
        _set_wait(t, WORDS["wait_why"].format(why=why))
        return None
    try:
        llm.check_robot_limits(b["id"], member=True)
    except llm.LLMError as e:
        _set_wait(t, WORDS["wait_why"].format(why=str(e)), later=now + LIMIT_RETRY_S)
        return None
    why = _job_gate()
    if why:
        _set_wait(t, why)
        return None
    eff = c["effort"] if c["effort"] in bizchat.EFFORTS else bizchat.default_effort()
    headline, live = bizchat._headline(b)
    prompt = harness.job_prompt(b, {**t, "fired": int(t["fired"]) + 1}, now=now, headline=headline, live=live)
    meta = {"member": True, "chat": {"chat_id": c["id"], "business_id": b["id"], "job": t["id"], "msgs": [],
                                     "effort": bizchat.runs_as(eff), "requested_effort": eff,
                                     "restarts": int(t.get("restarts") or 0), "fresh": True}}
    with bizchat._start_lock:
        why = _job_gate()
        if why:
            _set_wait(t, why)
            return None
        if not codex_runner.claim(
                "UPDATE bizchat_tasks SET status='running', run_id=NULL, fired=fired+1, last_at=?, wait=NULL, "
                "updated_at=? WHERE id=? AND status='scheduled' AND due_at=? AND fired=?",
                (now, now, t["id"], t["due_at"], t["fired"])):
            return None
        try:
            if t.get("document_kind"):
                db.x("UPDATE business_documents SET name=?, stage=?, business_status=?, headline=? WHERE task_id=?",
                     (_scrub(b["name"]), b["stage"], b["status"], _one_line(headline, 500), t["id"]))
            rid = codex_runner.new_run(None, kind="subtask", role=bizchat.ROLE, runtime=bizchat.ROLE,
                                       title=f"Chat task · {t['title']}"[:200], prompt=_scrub(prompt), meta=meta)
        except Exception:
            codex_runner.claim("UPDATE bizchat_tasks SET status='scheduled', fired=fired-1, updated_at=? WHERE id=? "
                               "AND status='running' AND run_id IS NULL", (db.now(), t["id"]))
            raise
        if not codex_runner.claim("UPDATE bizchat_tasks SET run_id=? WHERE id=? AND status='running' AND run_id IS "
                                  "NULL", (rid, t["id"])):
            codex_runner.claim_run(rid, ("queued",), "stopped", ended_at=db.now(), error="the task was cancelled",
                                   meta={"chat_settled": db.now(), "chat_stop": "recover"})
            return None
        bizchat._register(rid, c["id"], job=True)
    changed(b["id"])
    try:
        codex_runner.start(rid)
    except Exception as e:
        log.warning("bizchat task run %s did not start: %s", rid, e)
    st = (bizchat._run(rid) or {}).get("status")
    if st in bizchat.ENDED:
        bizchat.settle(rid)
    elif st == "queued":
        _unstart(rid, t["id"])
    return rid


def _unstart(rid: str, tid: str) -> None:
    """codex_runner.start left the run queued (the app began to stop, a gate of its own): the task waits again."""
    if codex_runner.claim_run(rid, ("queued",), "stopped", ended_at=db.now(), error="not started",
                              meta={"chat_settled": db.now(), "chat_stop": "recover"}):
        codex_runner.claim("UPDATE bizchat_tasks SET status='scheduled', fired=fired-1, run_id=NULL, updated_at=? "
                           "WHERE id=? AND status='running' AND run_id=?", (db.now(), tid, rid))
        bizchat._forget_run(rid)
        t = task(tid)
        changed(t["business_id"] if t else None)



def _why(run: dict, kind: str) -> str:
    if kind == "limit":
        return WORDS["why_limit"].format(why=bizchat._meta(run).get("chat_limit") or "")
    if kind in ("stall", "cap", "budget", "upstream", "stopped"):
        return WORDS[f"why_{kind}"]
    err = str(run.get("error") or "").splitlines()
    return WORDS["why_error"].format(why=_one_line(err[0] if err else "no reason given", 160))


def settle_job(run: dict, cid: str) -> None:
    tid = harness.chat_meta(run).get("job")
    t = task(tid)
    kind = bizchat.outcome(run)
    if not t or kind == "recover" or t.get("run_id") != run["id"]:
        return
    now = db.now()
    end = {"at": float(run.get("started_at") or t.get("last_at") or now), "end": now, "run": run["id"]}
    if t["status"] != "running":
        codex_runner.claim("UPDATE bizchat_tasks SET log=?, updated_at=? WHERE id=?",
                           (_log_add(t, {**end, "status": "cancelled"}), now, t["id"]))
        changed(t["business_id"])
        return
    if kind == "archived":
        codex_runner.claim("UPDATE bizchat_tasks SET status='scheduled', due_at=?, fired=MAX(0, fired-1), "
                           "updated_at=?, log=? WHERE id=? AND status='running' AND run_id=?",
                           (now, now, _log_add(t, {**end, "status": "restart"}), t["id"], run["id"]))
        changed(t["business_id"])
        return
    c = bizchat.chat(cid)
    line: tuple[str, str, dict] | None = None
    sets: dict[str, Any] = {"updated_at": now, "run_id": run["id"]}
    content = None
    restarts = int(t.get("restarts") or 0)
    if kind in ("restart", "paused") and (kind == "paused" or restarts < JOB_RESTARTS_MAX):
        sets.update(status="scheduled", due_at=now, fired=int(t["fired"]) - 1,
                    restarts=restarts + (1 if kind == "restart" else 0), log=_log_add(t, {**end, "status": kind}))
    else:
        report = bizchat.final_text(run).strip() if kind == "done" else ""
        no_report = WORDS["why_no_report"]
        if t.get("document_kind") and kind == "done":
            from . import documents
            content, no_report = documents.collect(t, run)
            report = "Ready to download in Documents." if content else ""
        nxt = _next_due({**t, "fired": int(t["fired"]) - 1}, now)
        ok = bool(report)
        if ok:
            text = report if len(report) <= REPORT_MAX else report[:REPORT_MAX - 1].rstrip() + "…"
            line = (text, "queued", {"task": t["id"], "kind": "result", "title": t["title"], "run": run["id"],
                                     "n": int(t["fired"]), "of": int(t["times"])})
            sets["result"] = _one_line(report, RESULT_LINE)
        else:
            why = no_report if kind == "done" else WORDS["why_restart"] if kind == "restart" else \
                _why(run, kind)
            line = (WORDS["line_failed"].format(title=t["title"], why=why), "done",
                    {"task": t["id"], "kind": "failed", "title": t["title"], "run": run["id"]})
            sets["result"] = _one_line(why, RESULT_LINE)
        sets.update(status="scheduled" if nxt else ("done" if ok else "failed"), due_at=nxt,
                    ended_at=None if nxt else now, restarts=0,
                    log=_log_add(t, {**end, "status": "done" if ok else "failed"}))
        if nxt:
            sets["slot"] = nxt
    with bizchat._tx() as conn:
        cols = ", ".join(f"{k}=?" for k in sets)
        cur = conn.execute(f"UPDATE bizchat_tasks SET {cols} WHERE id=? AND status='running' AND run_id=?",
                           (*sets.values(), t["id"], run["id"]))
        if cur.rowcount and content:
            conn.execute("UPDATE business_documents SET content=? WHERE task_id=?", (content, t["id"]))
        if cur.rowcount and line and c and c["status"] == "active":
            bizchat._insert_line(conn, cid, "task", line[0], line[1], turn_id=None, meta=line[2])
    changed(t["business_id"])


def recovered(r: dict) -> None:
    """At the start (bizchat.recover claimed it stopped): a background run an earlier process left — its task runs once more from the start, or (the second time) ends with a line."""
    tid = harness.chat_meta(r).get("job")
    t = task(tid)
    if not t or t["status"] != "running" or t.get("run_id") != r["id"]:
        return
    now = db.now()
    end = {"at": float(r.get("started_at") or now), "end": now, "run": r["id"], "status": "restart"}
    restarts = int(t.get("restarts") or 0)
    if restarts < JOB_RESTARTS_MAX:
        codex_runner.claim("UPDATE bizchat_tasks SET status='scheduled', due_at=?, fired=fired-1, restarts=?, log=?, "
                           "updated_at=? WHERE id=? AND status='running' AND run_id=?",
                           (now, restarts + 1, _log_add(t, end), now, t["id"], r["id"]))
    else:
        nxt = _next_due({**t, "fired": int(t["fired"]) - 1}, now)
        with bizchat._tx() as conn:
            cur = conn.execute("UPDATE bizchat_tasks SET status=?, due_at=?, slot=COALESCE(?, slot), ended_at=?, "
                               "restarts=0, result=?, log=?, updated_at=? WHERE id=? AND status='running' AND run_id=?",
                               ("scheduled" if nxt else "failed", nxt, nxt, None if nxt else now, WORDS["why_restart"],
                                _log_add(t, {**end, "status": "failed"}), now, t["id"], r["id"]))
            c = bizchat.chat(t["chat_id"])
            if cur.rowcount and c and c["status"] == "active":
                bizchat._insert_line(conn, t["chat_id"], "task",
                                     WORDS["line_failed"].format(title=t["title"], why=WORDS["why_restart"]), "done",
                                     meta={"task": t["id"], "kind": "failed", "title": t["title"], "run": r["id"]})
    changed(t["business_id"])



def task_view(t: dict, tz: zoneinfo.ZoneInfo, now: float, chats: dict[str, dict] | None = None) -> dict:
    st = t["status"]
    when = ""
    watch = bool(t.get("watch_run")) and t.get("kind") == "followup"
    if st == "scheduled" and t.get("due_at"):
        when = WORDS["when"].format(at=_fmt(float(t["due_at"]), tz), rel=_rel(float(t["due_at"]), now))
        if watch:
            when = WORDS["when_run"].format(anchor=t.get("anchor") or "", at=_fmt(float(t["due_at"]), tz),
                                            rel=_rel(float(t["due_at"]), now))
    elif st == "running" and t.get("last_at"):
        when = WORDS["running_since"].format(at=_fmt(float(t["last_at"]), tz), dur=_span(now - float(t["last_at"])))
    elif t.get("ended_at"):
        when = WORDS["ended"].format(status=WORDS.get(st, st), at=_fmt(float(t["ended_at"]), tz))
    repeat = WORDS["repeat"].format(every=every_words(float(t["every_s"])), n=int(t["fired"]), of=int(t["times"])) \
        if t.get("every_s") else ""
    ch = (chats or {}).get(t["chat_id"]) or {}
    return {"id": t["id"], "chat_id": t["chat_id"], "chat_title": ch.get("title", ""),
            "chat_open": bool(ch.get("open", chats is None)),
            "business_id": t["business_id"], "kind": t["kind"], "kind_label": WORDS[t["kind"]], "title": t["title"],
            "brief": t["brief"], "status": st, "status_label": WORDS.get(st, st), "due_at": t.get("due_at"),
            "when": when, "repeat": repeat, "anchor": "" if watch else (t.get("anchor") or ""),
            "after_run": t.get("watch_run") if watch else None,
            "wait": (t.get("wait") or "") if st == "scheduled" else "", "result": t.get("result") or "",
            "by": WORDS["by_member" if t["created_by"] == "member" else "by_chat"],
            "open": st in OPEN, "can_run": st == "scheduled", "run_id": t.get("run_id"), "last_at": t.get("last_at"),
            "ended_at": t.get("ended_at"), "created_at": t["created_at"]}


def _chats(cids: list[str]) -> dict[str, dict]:
    """{chat id: {title, open}} — `open`: the chat is still there (a deleted chat's tasks have no chat to open)."""
    cids = list(dict.fromkeys(c for c in cids if c))
    if not cids:
        return {}
    rows = db.q(f"SELECT id, title, status FROM bizchat_chats WHERE id IN ({','.join('?' * len(cids))})", cids)
    return {r["id"]: {"title": r["title"] or "", "open": r["status"] == "active"} for r in rows}


def business_tasks(bid: str, *, chat_id: str | None = None, done: int = DONE_SHOWN) -> list[dict]:
    """The open tasks (running first, then by when they are due) and the newest ended ones."""
    where, args = "business_id=?", [bid]
    if chat_id:
        where, args = "chat_id=?", [chat_id]
    rows = db.q(f"SELECT * FROM bizchat_tasks WHERE {where} AND status IN ('scheduled','running') ORDER BY "
                f"CASE status WHEN 'running' THEN 0 ELSE 1 END, due_at LIMIT 100", args)
    rows += db.q(f"SELECT * FROM bizchat_tasks WHERE {where} AND status NOT IN ('scheduled','running') ORDER BY "
                 f"COALESCE(ended_at, updated_at) DESC LIMIT ?", (*args, int(done)))
    return rows


def list_view(b: dict, *, chat_id: str | None = None, now: float | None = None) -> dict:
    now = float(now if now is not None else db.now())
    tz = _tz(b)
    rows = business_tasks(b["id"], chat_id=chat_id)
    chats = _chats([r["chat_id"] for r in rows])
    return {"tasks": [task_view(r, tz, now, chats) for r in rows], "open": open_count(b["id"]),
            "timezone": tz.key, "now": now, "words": {k: WORDS[k] for k in (
                "card_title", "card_text", "empty", "cancel", "run_now", "open_chat", "earlier", "cancel_confirm",
                "followup", "background")}}


def timeline_items(b: dict, start: float, end: float, now: float | None = None) -> list[dict]:
    now = float(now if now is not None else db.now())
    tz = _tz(b)
    out: list[dict] = []
    rows = db.q("SELECT * FROM bizchat_tasks WHERE business_id=? AND (status IN ('scheduled','running') OR "
                "COALESCE(ended_at, updated_at)>=?) ORDER BY created_at LIMIT 200", (b["id"], start - 86400))
    for t in rows:
        label = f"{WORDS[t['kind']]}: {t['title']}"
        est = EST_S[t["kind"]]
        for e in _jl(t.get("log"), []) or []:
            if not isinstance(e, dict) or not e.get("at") or e.get("status") == "cancelled":
                continue
            a = float(e["at"])
            z = max(float(e.get("end") or a), a + 60)
            if z < start or a >= end:
                continue
            st = {"fired": "fired", "done": "done", "restart": "interrupted", "paused": "interrupted"}.get(
                e.get("status"), "failed")
            out.append({"id": t["id"], "kind": t["kind"], "status": st, "start": a, "end": z, "label": label,
                        "sub": f"{WORDS['lane_' + st]} · {_fmt(a, tz)}", "chat_id": t["chat_id"]})
        if t["status"] == "running" and t.get("last_at"):
            a = float(t["last_at"])
            out.append({"id": t["id"], "kind": t["kind"], "status": "running", "start": a, "end": max(now, a + 60),
                        "label": label, "sub": WORDS["running_since"].format(at=_fmt(a, tz), dur=_span(now - a)),
                        "chat_id": t["chat_id"]})
        if t["status"] != "scheduled" or not t.get("due_at"):
            continue
        d, k, n = float(t["due_at"]), int(t["fired"]), 0
        slot = float(t.get("slot") or t["due_at"])
        while d < end and k < int(t["times"] or 1) and n < OCC_MAX:
            if d + est > start:
                sub = WORDS["when"].format(at=_fmt(d, tz), rel=_rel(d, now))
                if t.get("watch_run") and t["kind"] == "followup":
                    sub = WORDS["when_run"].format(anchor=t.get("anchor") or "", at=_fmt(d, tz), rel=_rel(d, now))
                out.append({"id": t["id"], "kind": t["kind"], "status": "scheduled", "start": d, "end": d + est,
                            "label": label, "sub": sub, "chat_id": t["chat_id"]})
                n += 1
            if not t.get("every_s"):
                break
            slot += float(t["every_s"])
            while slot <= d:
                slot += float(t["every_s"])
            d = slot
            k += 1
    out.sort(key=lambda x: x["start"])
    return out



def _agent(request: Request, *, write: bool) -> tuple[dict, dict]:
    state = request.scope.get("state")
    from . import bizchat_gate
    rid = state.get(bizchat_gate.RUN_STATE) if isinstance(state, dict) else None
    run = bizchat.live_chat_run(rid) if rid else None
    if not run:
        raise _fail(403, WORDS["agent_only"])
    cm = harness.chat_meta(run)
    if write and cm.get("job"):
        raise _fail(403, WORDS["job_cannot"])
    c = bizchat.chat(cm.get("chat_id"))
    if not c or c["status"] != "active" or c["business_id"] != cm.get("business_id"):
        raise _fail(409, WORDS["chat_gone"])
    return run, c


@router.get("/api/chat-agent/tasks")
def agent_list(request: Request, response: Response):
    _run, c = _agent(request, write=False)
    response.headers.update(NO_STORE)
    b = db.business(c["business_id"])
    return list_view(b, chat_id=c["id"]) if b else {"tasks": []}


@router.post("/api/chat-agent/tasks")
def agent_create(request: Request, response: Response, body: dict = Body(default_factory=dict)):
    run, c = _agent(request, write=True)
    response.headers.update(NO_STORE)
    try:
        t = create(c, body, by="chat", run_id=run["id"])
    except Bad as e:
        raise _fail(422, str(e)) from None
    b = db.business(c["business_id"])
    return {"task": task_view(t, _tz(b), db.now())}


@router.post("/api/chat-agent/tasks/{tid}/cancel")
def agent_cancel(tid: str, request: Request, response: Response):
    _run, c = _agent(request, write=True)
    response.headers.update(NO_STORE)
    t = task(tid)
    if not t or t["chat_id"] != c["id"]:
        raise _fail(404, WORDS["unknown_task"])
    if not cancel(t, by="chat"):
        raise _fail(409, WORDS["not_open"])
    return {"ok": True}



@router.get("/api/businesses/{bid}/chat/tasks")
def member_list(bid: str, request: Request, response: Response):
    bizchat._member(request)
    b = bizchat._biz(bid)
    response.headers.update(NO_STORE)
    return list_view(b)


def _member_task(request: Request, cid: str, tid: str) -> dict:
    bizchat._member(request)
    t = task(tid)
    if not t or t["chat_id"] != cid or not db.business(t["business_id"]):
        raise _fail(404, WORDS["unknown_task"])
    return t


@router.post("/api/chats/{cid}/tasks/{tid}/cancel")
def member_cancel(cid: str, tid: str, request: Request, response: Response):
    t = _member_task(request, cid, tid)
    response.headers.update(NO_STORE)
    if not cancel(t, by="member"):
        raise _fail(409, WORDS["not_open"])
    return {"ok": True}


@router.post("/api/chats/{cid}/tasks/{tid}/run")
def member_run(cid: str, tid: str, request: Request, response: Response):
    t = _member_task(request, cid, tid)
    response.headers.update(NO_STORE)
    if not run_now(t):
        raise _fail(409, WORDS["not_open"])
    return {"ok": True}


__all__ = ["WORDS", "cancel", "cancel_chat", "create", "fire", "list_view", "recovered", "settle_job", "tick",
           "timeline_items"]
