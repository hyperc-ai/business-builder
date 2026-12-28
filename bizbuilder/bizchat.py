from __future__ import annotations

import contextlib
import hashlib
import logging
import os
import pathlib
import re
import shutil
import stat
import threading
import time
from typing import Any

from fastapi import APIRouter, Body, HTTPException, Request, Response

from . import codex_runner, db, events, llm, robot_models, ugs
from . import bizchat_harness as harness
from .vault import scrub as _scrub

log = logging.getLogger("bizbuilder.bizchat")
router = APIRouter()

ROLE = codex_runner.CHAT_ROLE
AGENT_NAME = harness.AGENT_NAME
MODEL = harness.MODEL
EFFORTS = ("low", "medium", "high", "xhigh", "max")
EFFORT_DEFAULT = "xhigh"
EFFORT_SETTING = "chat.effort"
LOOP_ENV = "HCB_BIZCHAT_LOOP"
CAP_ENV = "HCB_BIZCHAT_CAP"
CAP_DEFAULT = 2
TASKS_EVERY_S = 5.0
LOOP_S = 3.0
SETTLE_EVERY_S = 5.0
SETTLE_LOOKBACK_S = 7 * 86400
SETTLED_STALE_S = 60.0
STALL_S = 10 * 60
RUN_MAX_S = harness.TURN_MAX_MIN * 60
RESTARTS_MAX = 1
PRUNE_EVERY_S = 3600.0
KEEP_DAYS = 30
TEXT_MAX = 8000
TITLE_AUTO = 60
TITLE_MAX = 80
FINAL_MAX = 64_000
STEP_MAX = 4000
OUTPUT_MAX = 2000
FIRST_MESSAGES = 60
UPDATES_MAX = 300
STEPS_PAGE = 500
TURN_STEPS_MAX = 2000
CHATS_MAX = 50
HISTORY_MESSAGES = 24
HISTORY_EACH = 4000
HISTORY_TOTAL = 60_000
SIGNAL_S = 0.4
NOW_MARGIN_S = 2.0
AVAILABLE_CACHE_S = 5.0
CLIENT_ID_RE = re.compile(r"^[A-Za-z0-9_.:-]{1,80}$")
TAB_RE = re.compile(r"^[a-z_]{1,40}$")
ENDED = ("done", "failed", "stopped", "interrupted")
LIVE_KINDS = ("prompt", "message", "reasoning", "command", "tool", "file_change", "plan", "usage")
STEP_KINDS = ("reasoning", "command", "output", "message", "plan", "tool", "file_change", "error")
NO_STORE = {"Cache-Control": "no-store"}

db.register_schema("""
CREATE TABLE IF NOT EXISTS bizchat_chats (
  id TEXT PRIMARY KEY,
  business_id TEXT NOT NULL,
  title TEXT NOT NULL DEFAULT '',
  status TEXT NOT NULL DEFAULT 'active',
  effort TEXT NOT NULL DEFAULT 'xhigh',
  thread_id TEXT,
  seen_msg INTEGER NOT NULL DEFAULT 0,
  turn_run TEXT,
  turn_errors INTEGER NOT NULL DEFAULT 0,
  pending TEXT,
  created_at REAL NOT NULL,
  updated_at REAL NOT NULL,
  last_msg_at REAL
);
CREATE INDEX IF NOT EXISTS bizchat_chats_biz ON bizchat_chats(business_id, status, updated_at);
CREATE TABLE IF NOT EXISTS bizchat_messages (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  chat_id TEXT NOT NULL,
  role TEXT NOT NULL,
  text TEXT NOT NULL,
  status TEXT NOT NULL,
  turn_id TEXT,
  client_id TEXT,
  meta TEXT,
  created_at REAL NOT NULL,
  updated_at REAL NOT NULL
);
CREATE UNIQUE INDEX IF NOT EXISTS bizchat_messages_client ON bizchat_messages(chat_id, client_id);
CREATE INDEX IF NOT EXISTS bizchat_messages_chat ON bizchat_messages(chat_id, id);
CREATE INDEX IF NOT EXISTS bizchat_messages_updated ON bizchat_messages(chat_id, updated_at);
CREATE INDEX IF NOT EXISTS bizchat_messages_queued ON bizchat_messages(chat_id) WHERE status='queued';
CREATE TABLE IF NOT EXISTS bizchat_steps (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  chat_id TEXT NOT NULL,
  turn_id TEXT NOT NULL,
  kind TEXT NOT NULL,
  text TEXT NOT NULL,
  data TEXT,
  ts REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS bizchat_steps_chat ON bizchat_steps(chat_id, id);
CREATE INDEX IF NOT EXISTS bizchat_steps_turn ON bizchat_steps(turn_id, id);
CREATE INDEX IF NOT EXISTS bizchat_steps_ts ON bizchat_steps(ts);
""")

WORDS = {
    "unknown_business": "unknown business",
    "unknown_chat": "unknown chat",
    "archived": "This chat was deleted — start a new one.",
    "empty": "Type a message first.",
    "too_long": "A message is at most 8,000 characters — split it in two.",
    "bad_effort": "Effort is one of: low, medium, high, xhigh, max.",
    "bad_title": "A chat's title is one line of at most 80 characters.",
    "busy": "The chat is answering right now — wait for it, or press Stop first.",
    "nothing_to_retry": "There is nothing to retry here.",
    "no_jail": "The chat needs the app's sandbox (bubblewrap) on this machine.",
    "no_codex": "The chat needs the Codex program, which is missing on this machine — reinstall the app.",
    "no_exec": "The app's sandbox cannot start Codex on this machine.",
    "no_llm": "The chat needs an LLM credential: log in with a P34 key or set your own DeepSeek key in Settings.",
    "wait_resources": "The machine is short of memory or disk — your message waits.",
    "wait_cap": "Another chat is answering — your message is next.",
    "stopped": "Stopped.",
    "no_answer": "The agent finished without an answer — press Retry.",
    "budget": "Your HyperC balance or plan does not cover this right now — top it up or check your plan, then press "
              "Retry.",
    "limit": "{why}",
    "stall": "This took too long: nothing happened for 10 minutes — ask me to continue.",
    "cap": "This took too long (30 minutes) — ask me to continue.",
    "last_update": "{line} Its last update: “{text}”",
    "upstream": "DeepSeek is busy right now — press Retry in a minute.",
    "failed": "Something went wrong ({why}) — press Retry.",
    "restart_twice": "The app restarted twice while I worked on this — press Retry.",
    "compacted": "compacted the conversation",
    "connect_line": "Or ask the built-in chat — it can do what a connected agent does, right here.",
    "connect_button": "Open the chat",
    "thinking": "Thinking",
    "label_digest": "Reading the business summary",
    "label_tasks": "Reading the open questions",
    "label_portfolios": "Looking at the portfolios",
    "label_menus": "Looking at the menus",
    "label_fits": "Checking the P34 fits",
    "label_data": "Looking at the data",
    "label_read": "Reading {name}",
    "label_write": "Making a change: {what}",
    "label_check": "Running a check",
    "label_output": "Read the result",
    "resume_restart": "The app restarted while you worked; continue the member's request where you left off.",
    "resume_paused": "Your previous turn was stopped because this computer ran short of memory or disk; it has "
                     "recovered — continue the member's request where you left off.",
    "resume_retry": "Continue the member's last request; your previous turn ended early.",
    "resume_cap": "Continue the member's last request. Your previous turn was stopped at the {min}-minute limit of "
                  "one turn before it answered — most likely while it waited for something. Do not wait again: if "
                  "what you started runs on (a robot run, a business change, a fit, a search), answer now — what is "
                  "done, what is still running, where the member can watch it — and set a follow-up for when it ends "
                  "(AGENTS.md section 4c, `after_run`).",
    "resume_stall": "Continue the member's last request. Your previous turn was stopped because nothing happened for "
                    "{min} minutes (a command that hung, or a long wait). Do not repeat that: answer with what is done, "
                    "and for anything that runs on, set a follow-up (AGENTS.md section 4c).",
    "prev_stopped": "(Your previous answer was stopped by the member.)",
    "prev_failed": "(Your previous turn failed: {why})",
    "prev_cap": "(Your previous turn was stopped at the {min}-minute limit before it answered — most likely while it "
                "waited. Do not wait again: answer with what is done, and set a follow-up for what still runs — "
                "AGENTS.md section 4c, `after_run`.)",
    "prev_stall": "(Your previous turn was stopped because nothing happened for {min} minutes. Do not repeat that "
                  "wait: answer with what is done, and set a follow-up for what still runs — AGENTS.md section 4c.)",
}

EFFORT_LABELS = {"low": "Low", "medium": "Medium", "high": "High", "xhigh": "Extra high", "max": "Max"}

WORDS_UI = {
    "builder": "Builder", "chat": "Chat", "new_chat": "New chat", "history": "Chats", "collapse": "Hide chat",
    "open_chat": "Chat", "empty_title": "Ask about {name}",
    "empty_line": "The chat agent reads everything in this business and can act on it like an agent you connect — "
                  "it asks before big changes. Money, passwords and your own questions stay yours.",
    "suggestions": ["What is this business doing right now?", "Why hasn't it traded yet?",
                    "Explain the latest portfolio in plain English", "Check the latest P34 fit — does it look right?"],
    "placeholder": "Ask anything about {name}…", "send": "Send", "stop": "Stop",
    "queued": "Queued — sent when the current answer finishes", "cancelled": "Not sent", "working": "Working…",
    "worked": "Worked for {dur} · {n} steps", "show_steps": "Show steps", "hide_steps": "Hide steps", "more": "more",
    "copy": "Copy", "copied": "Copied", "retry": "Retry",
    "footer": "DeepSeek Flash · runs in the app's sandbox · costs count toward your limits", "effort": "Effort",
    "runs_as": "runs as {level}", "same_as": "same as {level}", "delete_chat": "Delete this chat",
    "delete_confirm": "Delete this chat? Its messages are removed from this list.", "jump_down": "Jump to the latest",
    "thinking": "Thinking", "unavailable_title": "The chat is not available", "untitled": "New chat",
    "ask_chat": "Ask the chat",
    "cmd_placeholder": "Tell the robot what to do — e.g. “find more history”, “only h10 sessions”. Questions go to "
                       "the chat.",
    "no_chats": "No earlier chats", "today": "Today", "waiting": "{why}",
    "tasks": "Scheduled tasks", "tasks_empty": "Nothing scheduled. Ask the chat to look again later, or to run "
                                              "something in the background.",
    "tasks_schedule": "Show on the Schedule tab", "task_cancel": "Cancel", "task_run": "Run now",
    "task_followup": "Scheduled follow-up: {title}", "task_result": "Background task finished: {title}",
    "task_failed": "{text}", "task_cancelled": "{text}", "show_details": "Show details", "hide_details": "Hide details",
    "task_earlier": "Earlier", "task_cancel_confirm": "Cancel “{title}”? It will not run again.",
}

_lock = threading.Lock()
_chat_locks: dict[str, threading.RLock] = {}
_start_lock = threading.Lock()
_settling: set[str] = set()
_run_chat: dict[str, str] = {}
_last_text: dict[str, str] = {}
_live: set[str] = set()
_reasoned: dict[str, set[str]] = {}
_waiting: dict[str, str] = {}
_avail: dict[str, Any] = {"at": 0.0, "v": (False, "")}
_sig: dict[str, Any] = {"last": {}, "timers": {}}
_sig_lock = threading.Lock()
_job_runs: set[str] = set()
_state: dict[str, Any] = {"started": False, "stopping": False, "thread": None, "settle_at": 0.0, "prune_at": 0.0,
                          "tasks_at": 0.0}
_stop_event = threading.Event()



def _spawn(fn, *args: Any) -> None:
    """Work that must not run in the caller's thread (a request's kick, a settle's next turn, a stop that waits for its process): a daemon thread."""
    threading.Thread(target=fn, args=args, daemon=True, name=f"bizchat-{getattr(fn, '__name__', 'work')}").start()


def _lock_of(cid: str) -> threading.RLock:
    with _lock:
        lk = _chat_locks.get(cid)
        if lk is None:
            lk = _chat_locks[cid] = threading.RLock()
        return lk


@contextlib.contextmanager
def _tx():
    """One SQLite transaction under the app's write lock (several rows that must change together)."""
    with db._write_lock:
        conn = db.connect()
        conn.execute("BEGIN IMMEDIATE")
        try:
            yield conn
            conn.commit()
        except BaseException:
            conn.rollback()
            raise


def _jl(v: Any, default: Any = None) -> Any:
    return db.jload(v, default) if isinstance(v, str) else (v if v is not None else default)


def _run(rid: str | None) -> dict | None:
    return db.q1("SELECT * FROM runs WHERE id=?", (rid,)) if rid else None


def _meta(run: dict | None) -> dict:
    m = _jl((run or {}).get("meta"), {})
    return m if isinstance(m, dict) else {}


def _ids(v: Any) -> list[int]:
    out: list[int] = []
    for x in v if isinstance(v, list) else []:
        try:
            i = int(x)
        except (TypeError, ValueError):
            continue
        if i > 0 and i not in out:
            out.append(i)
    return out


def _one_line(text: Any, n: int) -> str:
    s = " ".join(str(text or "").split())
    return s if len(s) <= n else s[:n - 1].rstrip() + "…"


def _fail(status: int, detail: Any) -> HTTPException:
    return HTTPException(status, detail, headers=dict(NO_STORE))


def _member(request: Request) -> dict:
    from . import app_access
    try:
        return app_access._member_only(request)
    except HTTPException as e:
        raise _fail(e.status_code, e.detail) from None


def _loop_on() -> bool:
    return os.environ.get(LOOP_ENV, "on").strip().lower() not in ("off", "0", "no")


def _serving() -> bool:
    """Whether turns may start: after start() (the app serves — a turn's Codex calls the app's proxy), or always without the loop (tests); never once stop() began."""
    if _state["stopping"] or codex_runner.SHUTTING_DOWN.is_set():
        return False
    return bool(_state["started"]) or not _loop_on()


def cap() -> int:
    try:
        return max(1, int(os.environ.get(CAP_ENV, "") or CAP_DEFAULT))
    except ValueError:
        return CAP_DEFAULT


def runs_as(effort: str) -> str:
    """The level deepseek-flash runs for a requested one (xhigh → max, medium → high)."""
    return robot_models.effort_for(MODEL, effort) or "high"



def chat(cid: str | None) -> dict | None:
    return db.q1("SELECT * FROM bizchat_chats WHERE id=?", (cid,)) if cid else None


def chats_of(bid: str, limit: int = CHATS_MAX) -> list[dict]:
    return db.q("SELECT * FROM bizchat_chats WHERE business_id=? AND status='active' ORDER BY updated_at DESC LIMIT ?",
                (bid, int(limit)))


def default_effort() -> str:
    e = db.get_setting(EFFORT_SETTING, EFFORT_DEFAULT)
    return e if e in EFFORTS else EFFORT_DEFAULT


def create_chat(bid: str, effort: str | None = None) -> dict:
    cid, now = db.new_id("ch"), db.now()
    db.insert("bizchat_chats", {"id": cid, "business_id": bid, "title": "", "status": "active",
                                "effort": effort if effort in EFFORTS else default_effort(), "created_at": now,
                                "updated_at": now})
    _signal(cid, bid)
    return chat(cid)


def message(mid: int | None) -> dict | None:
    return db.q1("SELECT * FROM bizchat_messages WHERE id=?", (mid,)) if mid else None


def _queued(cid: str) -> list[dict]:
    """The chat's queued messages: the member's, and its own task lines (a follow-up due, a background task's report — bizchat_tasks)."""
    return db.q("SELECT * FROM bizchat_messages WHERE chat_id=? AND status='queued' AND role IN ('user','task') "
                "ORDER BY id", (cid,))


def _pending(c: dict) -> dict | None:
    p = _jl(c.get("pending"), None)
    return p if isinstance(p, dict) else None


def _insert_line(conn: Any, cid: str, role: str, text: str, status: str, *, turn_id: str | None = None,
                 meta: dict | None = None, client_id: str | None = None) -> int:
    now = db.now()
    cur = conn.execute("INSERT INTO bizchat_messages(chat_id, role, text, status, turn_id, client_id, meta, "
                       "created_at, updated_at) VALUES (?,?,?,?,?,?,?,?,?)",
                       (cid, role, _scrub(str(text or "")), status, turn_id, client_id,
                        db.jdump(meta) if meta else None, now, now))
    conn.execute("UPDATE bizchat_chats SET updated_at=?, last_msg_at=? WHERE id=?", (now, now, cid))
    return int(cur.lastrowid)


def add_message(cid: str, role: str, text: str, status: str, *, turn_id: str | None = None,
                meta: dict | None = None) -> dict | None:
    with _tx() as conn:
        mid = _insert_line(conn, cid, role, text, status, turn_id=turn_id, meta=meta)
    return message(mid)


def _set_status(conn: Any, ids: list[int], status: str, *, frm: tuple = (), turn_id: Any = False) -> None:
    if not ids:
        return
    sets, args = "status=?, updated_at=?", [status, db.now()]
    if turn_id is not False:
        sets += ", turn_id=?"
        args.append(turn_id)
    where = f"id IN ({','.join('?' * len(ids))})"
    args += ids
    if frm:
        where += f" AND status IN ({','.join('?' * len(frm))})"
        args += list(frm)
    conn.execute(f"UPDATE bizchat_messages SET {sets} WHERE {where}", args)



def _turn_of(c: dict) -> dict | None:
    r = _run(c.get("turn_run"))
    if not r:
        return None
    return {"run_id": r["id"], "status": r["status"], "started_at": r.get("started_at") or r.get("created_at")}


def chat_view(c: dict) -> dict:
    return {"id": c["id"], "business_id": c["business_id"], "title": c.get("title") or "", "effort": c["effort"],
            "runs_as": runs_as(c["effort"]), "status": c["status"], "busy": bool(c.get("turn_run")),
            "turn": _turn_of(c), "created_at": c["created_at"], "updated_at": c["updated_at"],
            "last_msg_at": c.get("last_msg_at")}


def message_view(m: dict) -> dict:
    return {"id": m["id"], "chat_id": m["chat_id"], "role": m["role"], "text": m["text"], "status": m["status"],
            "turn_id": m.get("turn_id"), "client_id": m.get("client_id"), "meta": _jl(m.get("meta"), {}) or {},
            "created_at": m["created_at"], "updated_at": m["updated_at"]}


def step_view(s: dict) -> dict:
    return {"id": s["id"], "turn_id": s["turn_id"], "kind": s["kind"], "text": s["text"],
            "data": _jl(s.get("data"), None), "ts": s["ts"]}


def _task_run(m: dict) -> str | None:
    """The background run behind a task line (its report or its failure: the trace the page draws above it)."""
    if m.get("role") != "task":
        return None
    r = (_jl(m.get("meta"), {}) or {}).get("run")
    return r if isinstance(r, str) and r else None


def _turns(rids: list[str]) -> dict[str, dict]:
    """{run id: {steps, duration_s, cost_usd, status}} — the trace's collapsed summaries."""
    rids = [r for r in dict.fromkeys(rids) if r]
    if not rids:
        return {}
    marks = ",".join("?" * len(rids))
    runs = {r["id"]: r for r in db.q(f"SELECT id, status, started_at, ended_at, created_at, cost_usd FROM runs "
                                     f"WHERE id IN ({marks})", rids)}
    counts = {r["turn_id"]: r["n"] for r in db.q(f"SELECT turn_id, COUNT(*) AS n FROM bizchat_steps WHERE turn_id IN "
                                                  f"({marks}) GROUP BY turn_id", rids)}
    out = {}
    for rid in rids:
        r = runs.get(rid)
        if not r:
            continue
        start = r.get("started_at") or r.get("created_at")
        end = r.get("ended_at") or (db.now() if r["status"] in ("queued", "running") else None)
        out[rid] = {"steps": int(counts.get(rid) or 0), "status": r["status"],
                    "duration_s": round(max(0.0, float(end) - float(start)), 1) if start and end else None,
                    "cost_usd": round(float(r.get("cost_usd") or 0.0), 6)}
    return out


def _live_turn(c: dict) -> str | None:
    rid = c.get("turn_run")
    r = _run(rid)
    return rid if r and (r["status"] in ("queued", "running") or rid in codex_runner.tracked()) else None


def waiting_words(c: dict) -> str:
    """Why the chat's queued messages wait ('' when nothing waits): a gate's words, or why the chat is not available."""
    if c.get("turn_run") or c["status"] != "active":
        return ""
    if not db.q1("SELECT 1 AS x FROM bizchat_messages WHERE chat_id=? AND status='queued' LIMIT 1", (c["id"],)) \
            and not _pending(c):
        return ""
    ok, why = available()
    if not ok:
        return why
    with _lock:
        return _waiting.get(c["id"], "")


def thread_view(c: dict, *, after_step: int | None = None, after_update: float | None = None) -> dict:
    cid = c["id"]
    now = db.now()
    live = _live_turn(c)
    top = int((db.q1("SELECT MAX(id) AS m FROM bizchat_steps WHERE chat_id=?", (cid,)) or {}).get("m") or 0)
    if after_step is None and after_update is None:
        rows = db.q("SELECT * FROM bizchat_messages WHERE chat_id=? ORDER BY id DESC LIMIT ?", (cid, FIRST_MESSAGES))
        rows.reverse()
        steps = db.q("SELECT * FROM (SELECT * FROM bizchat_steps WHERE turn_id=? ORDER BY id DESC LIMIT ?) "
                     "ORDER BY id", (live, TURN_STEPS_MAX)) if live else []
        more = bool(rows) and db.q1("SELECT 1 AS x FROM bizchat_messages WHERE chat_id=? AND id<? LIMIT 1",
                                     (cid, rows[0]["id"])) is not None
    else:
        rows = db.q("SELECT * FROM bizchat_messages WHERE chat_id=? AND updated_at>? ORDER BY id LIMIT ?",
                    (cid, float(after_update or 0.0), UPDATES_MAX)) if after_update is not None else []
        steps = db.q("SELECT * FROM bizchat_steps WHERE chat_id=? AND id>? ORDER BY id LIMIT ?",
                     (cid, int(after_step or 0), STEPS_PAGE)) if after_step is not None else []
        more = None
    rids = [m["turn_id"] for m in rows if m.get("turn_id")] + [s["turn_id"] for s in steps] + ([live] if live else [])
    rids += [_task_run(m) for m in rows if _task_run(m)]
    cut = after_step is not None and len(steps) >= STEPS_PAGE
    last_step = int(steps[-1]["id"]) if cut else max([top, *(int(s["id"]) for s in steps)])
    out = {"chat": chat_view(c), "messages": [message_view(m) for m in rows], "steps": [step_view(s) for s in steps],
           "turns": _turns(rids), "waiting": waiting_words(c), "now": now - NOW_MARGIN_S, "server_now": now,
           "last_step": last_step}
    if more is not None:
        out["more"] = more
    return out



def available(force: bool = False) -> tuple[bool, str]:
    now = time.time()
    with _lock:
        if not force and now - _avail["at"] < AVAILABLE_CACHE_S:
            return _avail["v"]
    from . import runtimes
    try:
        if harness.jail_mode() != "jail":
            v = (False, WORDS["no_jail"])
        elif not runtimes._codex_present():
            v = (False, WORDS["no_codex"])
        elif not harness.jail_exec_ok()[0]:
            v = (False, WORDS["no_exec"])
        elif not llm.endpoint()[1]:
            v = (False, WORDS["no_llm"])
        else:
            v = (True, "")
    except Exception as e:
        log.warning("bizchat: availability unknown: %s", e)
        v = (False, WORDS["no_exec"])
    with _lock:
        _avail.update(at=now, v=v)
    return v


def forget_available() -> None:
    """Tests: ask again."""
    with _lock:
        _avail.update(at=0.0)



def _fire(cid: str, bid: str | None) -> None:
    with _sig_lock:
        _sig["timers"].pop(cid, None)
        _sig["last"][cid] = time.monotonic()
    try:
        events.state(bid, "chat", chat=cid)
    except Exception:
        pass


def _signal(cid: str, bid: str | None = None) -> None:
    if bid is None:
        c = chat(cid)
        bid = c["business_id"] if c else None
    now = time.monotonic()
    with _sig_lock:
        if cid in _sig["timers"]:
            return
        if len(_sig["last"]) > 2000:
            _sig["last"].clear()
        wait = SIGNAL_S - (now - _sig["last"].get(cid, -1e9))
        if wait > 0:
            t = threading.Timer(wait, _fire, (cid, bid))
            t.daemon = True
            _sig["timers"][cid] = t
            t.start()
            return
        _sig["last"][cid] = now
    try:
        events.state(bid, "chat", chat=cid)
    except Exception:
        pass



_API_PATH = re.compile(r"/api/[A-Za-z0-9_\-./$%{}?=&]*")
_WRITE = re.compile(r"(?:-X|--request)\s*['\"]?(POST|PUT|PATCH|DELETE)\b", re.I)
_AGENT_PY = re.compile(r"(?:\$HCB_AGENT_PY|hcb[-_]agent\.py)[\"']?\s+([a-z][a-z-]*)(?:\s+([a-z][a-z-]*))?")
_AGENT_WRITES = {"note", "steer", "answer", "withdraw", "pause", "resume", "improve", "comment"}
_INSTRUMENT_WRITES = {"draft", "assess", "commit"}
_READ_TOOLS = re.compile(r"^\s*(?:cat|head|tail|sed|rg|grep|less|more|wc|jq|awk|nl|python3?|duckdb|sqlite3)\b")
_FILE = re.compile(r"([\w.\-/]+\.(?:csv|tsv|parquet|md|json|jsonl|txt|py|ya?ml|toml|log|sqlite|db|xlsx|html))\b")
_ID_SEG = re.compile(r"^(?:\$.*|\{.*\}|[a-z]{2,8}_[0-9a-f]{6,}|\d+)$")


def _path_words(path: str) -> str:
    segs = [s for s in path.split("?")[0].split("/") if s and s != "api"]
    words = [s.replace("-", " ").replace("_", " ") for s in segs if not _ID_SEG.match(s) and s != "businesses"]
    return " ".join(words[-3:]) or "the business"


def step_label(command: str) -> str:
    c = str(command or "")[:4000]
    m = _AGENT_PY.search(c)
    if m:
        cmd, sub = m.group(1), m.group(2) or ""
        if cmd in _AGENT_WRITES or (cmd == "instrument" and sub in _INSTRUMENT_WRITES) or (cmd, sub) == ("setup",
                                                                                                          "create"):
            return WORDS["label_write"].format(what=f"{cmd} {sub}".strip() if cmd in ("instrument", "setup") else cmd)
        if cmd == "digest":
            return WORDS["label_digest"]
        if cmd == "questions":
            return WORDS["label_tasks"]
        return WORDS["label_check"]
    p = _API_PATH.search(c)
    if p:
        path = p.group(0)
        if _WRITE.search(c) or re.search(r"(?:^|\s)(?:-d|--data(?:-raw|-binary)?|--json)\s", c):
            return WORDS["label_write"].format(what=_path_words(path))
        segs = set(path.split("?")[0].split("/"))
        for keys, label in ((("digest",), "label_digest"), (("analyst", "data", "table"), "label_data"),
                            (("fits", "fit"), "label_fits"), (("portfolios",), "label_portfolios"),
                            (("menus", "history_menus"), "label_menus"), (("tasks",), "label_tasks")):
            if segs.intersection(keys):
                return WORDS[label]
        return WORDS["label_check"]
    if _READ_TOOLS.match(c):
        f = _FILE.findall(c)
        if f:
            return WORDS["label_read"].format(name=pathlib.PurePosixPath(f[-1]).name)
    return WORDS["label_check"]


def _first_line(text: str, n: int = 120) -> str:
    for line in str(text or "").splitlines():
        if line.strip():
            return _one_line(line, n)
    return ""


def _chat_of_run(run_id: str) -> str | None:
    cid = _run_chat.get(run_id)
    if cid:
        return cid
    cid = harness.chat_meta(_run(run_id)).get("chat_id")
    if cid:
        with _lock:
            _run_chat[run_id] = cid
    return cid


def _sink(kind: str, text: str = "", *, run_id: str | None = None, data: Any = None) -> None:
    if not run_id:
        return
    try:
        db.x("UPDATE runs SET last_event_at=? WHERE id=?", (db.now(), run_id))
    except Exception:
        pass
    if kind in LIVE_KINDS and run_id not in _live:
        try:
            with db._write_lock:
                db.x("UPDATE runs SET meta=json_set(CASE WHEN json_valid(meta) THEN meta ELSE '{}' END, "
                     "'$.chat_live', 1) WHERE id=?", (run_id,))
            _live.add(run_id)
        except Exception:
            pass
    text = codex_runner.scrub_text(str(text or ""))
    if kind == "message" and text:
        _last_text[run_id] = text[-FINAL_MAX:]
    step = None
    if kind in STEP_KINDS and text.strip():
        d: dict[str, Any] = {}
        if kind == "reasoning":
            h = hashlib.sha1(text.strip().encode("utf-8", "replace")).hexdigest()
            with _lock:
                seen = _reasoned.setdefault(run_id, set())
                if h in seen:
                    return
                seen.add(h)
            d["label"] = WORDS["thinking"]
        elif kind == "command":
            d["label"] = step_label(text)
        elif kind == "output":
            d["label"] = WORDS["label_output"]
            if isinstance(data, dict) and "exit_code" in data:
                d["exit_code"] = data.get("exit_code")
        elif kind == "message":
            d["label"] = _first_line(text)
        body = text[-OUTPUT_MAX:] if kind == "output" else text[:STEP_MAX]
        step = (kind, body, d)
    elif kind == "system" and text.startswith("Codex compacted the conversation"):
        step = ("system", WORDS["compacted"], {"label": WORDS["compacted"]})
    if kind == "error" and text:
        log.info("bizchat run %s: %s", run_id, text[:300])
    if step is None:
        return
    cid = _chat_of_run(run_id)
    if not cid:
        return
    try:
        db.insert("bizchat_steps", {"chat_id": steps_of(cid, run_id in _job_runs), "turn_id": run_id,
                                    "kind": step[0], "text": _scrub(step[1]),
                                    "data": db.jdump(step[2]) if step[2] else None, "ts": db.now()})
    except Exception as e:
        log.warning("bizchat run %s: a step not stored: %s", run_id, e)
        return
    if run_id not in _job_runs:
        _signal(cid)


def steps_of(cid: str, job: bool = False) -> str:
    """The steps' chat_id: a background task's are kept apart (`<chat>/jobs`) — never in the conversation's cursor pages; its report's trace reads them (turn_steps)."""
    return f"{cid}/jobs" if job else cid


def _register(rid: str, cid: str, *, job: bool = False) -> None:
    with _lock:
        _run_chat[rid] = cid
        if job:
            _job_runs.add(rid)
    codex_runner.PRIVATE_EVENTS[rid] = _sink


def _forget_run(rid: str) -> None:
    codex_runner.PRIVATE_EVENTS.pop(rid, None)
    with _lock:
        _run_chat.pop(rid, None)
        _last_text.pop(rid, None)
        _reasoned.pop(rid, None)
        _job_runs.discard(rid)
    _live.discard(rid)



def _busy(c: dict) -> bool:
    """Whether a turn holds the chat: turn_run is set (a crash's leftover — its run ended and settled more than SETTLED_STALE_S ago, and no reader follows it — is cleared here), or its settle is at work."""
    cid = c["id"]
    with _lock:
        if cid in _settling:
            return True
    rid = c.get("turn_run")
    if not rid:
        return False
    r = _run(rid)
    if r and (r["status"] in ("queued", "running") or rid in codex_runner.tracked()):
        return True
    settled = _meta(r).get("chat_settled") if r else None
    if r is None or (settled and db.now() - float(settled) > SETTLED_STALE_S):
        db.x("UPDATE bizchat_chats SET turn_run=NULL WHERE id=? AND turn_run=?", (cid, rid))
        return False
    return True


def _gate_wait() -> str:
    """Why no turn may start now ('' when one may): the resources pause, the machine's memory gate, the cap."""
    from . import ops, ram
    try:
        if not ops.work_allowed():
            return WORDS["wait_resources"]
    except Exception:
        pass
    try:
        held = ram.ui_start_hold()
        if held[0]:
            return held[1] or WORDS["wait_resources"]
    except Exception:
        return WORDS["wait_resources"]
    n = db.q1("SELECT COUNT(*) AS n FROM runs WHERE role=? AND status IN ('queued','running') AND json_extract(CASE "
              "WHEN json_valid(meta) THEN meta ELSE '{}' END, '$.chat.job') IS NULL", (ROLE,))["n"]
    return WORDS["wait_cap"] if n >= cap() else ""


def _set_waiting(cid: str, why: str) -> None:
    with _lock:
        old = _waiting.get(cid, "")
        if why:
            _waiting[cid] = why
        else:
            _waiting.pop(cid, None)
    if old != why:
        _signal(cid)


def _history(cid: str, skip: set[int]) -> list[str]:
    rows = db.q("SELECT * FROM bizchat_messages WHERE chat_id=? AND (role IN ('user','assistant') AND status IN "
                "('sent','done') OR role='task' AND status='sent') ORDER BY id DESC LIMIT ?",
                (cid, HISTORY_MESSAGES + len(skip)))
    out: list[str] = []
    total = 0
    for m in rows:
        if int(m["id"]) in skip:
            continue
        t = str(m["text"] or "")
        t = t if len(t) <= HISTORY_EACH else t[:HISTORY_EACH - 1] + "…"
        if total + len(t) > HISTORY_TOTAL or len(out) >= HISTORY_MESSAGES:
            break
        total += len(t)
        out.append(harness.member_line(t) if m["role"] == "user" else harness.history_line(m) if m["role"] == "task"
                   else harness.WORDS["you"].format(text=t.strip()))
    out.reverse()
    return out


def _since(c: dict, skip: set[int]) -> tuple[list[str], list[str]]:
    """A resumed thread's extra lines: (notes — how its previous turn ended when that left no answer —, the member's messages that never reached it: sent by a turn that was not delivered)."""
    cid, seen = c["id"], int(c.get("seen_msg") or 0)
    notes: list[str] = []
    last = db.q1("SELECT * FROM bizchat_messages WHERE chat_id=? AND role NOT IN ('user','task') AND id<=? ORDER BY id "
                 "DESC LIMIT 1", (cid, seen))
    if last and last["role"] == "system" and last["status"] == "stopped":
        notes.append(WORDS["prev_stopped"])
    elif last and last["role"] == "system" and last["status"] == "error":
        code = (_jl(last.get("meta"), {}) or {}).get("code")
        notes.append(WORDS["prev_cap"].format(min=int(RUN_MAX_S // 60)) if code == "cap"
                     else WORDS["prev_stall"].format(min=int(STALL_S // 60)) if code == "stall"
                     else WORDS["prev_failed"].format(why=_one_line(last["text"], 200)))
    lost = [m for m in db.q("SELECT * FROM bizchat_messages WHERE chat_id=? AND role IN ('user','task') AND "
                            "status='sent' AND id>? ORDER BY id LIMIT 20", (cid, seen)) if int(m["id"]) not in skip]
    return notes, [harness.queued_line(m) for m in lost]


def _headline(b: dict) -> tuple[str, list[str]]:
    """The business's headline and its state now (watch.headline, connect._live) for the turn's header — what is there; nothing when it cannot be read."""
    headline, live = "", []
    try:
        from . import app as _app, orchestrator, watch
        headline = watch.headline(b, _app._summary(b), orchestrator.active_runs(b["id"]), db.now())
    except Exception as e:
        log.info("bizchat: no headline for %s: %s", b["id"], e)
    try:
        from . import connect
        live = [x for x in connect._live(b) if not x.startswith("As of ")]
    except Exception as e:
        log.info("bizchat: no live state for %s: %s", b["id"], e)
    return _scrub(headline), [_scrub(x) for x in live]


def _task_lines(c: dict, b: dict) -> list[str]:
    """The chat's open tasks for the turn's header (at most 8): what, when — the turn knows what it set already."""
    try:
        from . import bizchat_tasks
        tz, now = bizchat_tasks._tz(b), db.now()
        rows = db.q("SELECT * FROM bizchat_tasks WHERE chat_id=? AND status IN ('scheduled','running') ORDER BY "
                    "due_at LIMIT 8", (c["id"],))
        out = []
        for t in rows:
            v = bizchat_tasks.task_view(t, tz, now)
            out.append(f"`{t['id']}` {v['kind_label'].lower()} “{t['title']}” — {v['when']}"
                       + (f" ({v['repeat']})" if v["repeat"] else ""))
        return out
    except Exception as e:
        log.info("bizchat: no task lines for %s: %s", c["id"], e)
        return []


def _who(cm: dict) -> dict:
    return {"attended": cm.get("attended", True) is not False,
            "from_tasks": [t for t in cm.get("from_tasks") or [] if isinstance(t, str)][:20]}


def _resume_line(why: str | None, after: str | None = None) -> str:
    """The line a continued turn starts with; a Retry of a turn the clock stopped (`after`: its line's code) says why, so the retried turn does not wait the same way again."""
    if why == "retry" and after == "cap":
        return WORDS["resume_cap"].format(min=int(RUN_MAX_S // 60))
    if why == "retry" and after == "stall":
        return WORDS["resume_stall"].format(min=int(STALL_S // 60))
    return {"restart": WORDS["resume_restart"], "paused": WORDS["resume_paused"],
            "retry": WORDS["resume_retry"]}.get(why or "", "")


def kick(cid: str) -> str | None:
    if not cid or not _serving():
        return None
    try:
        with _lock_of(cid):
            return _kick(cid)
    except Exception as e:
        log.warning("bizchat: chat %s not kicked: %s", cid, e, exc_info=True)
        return None


def _kick(cid: str) -> str | None:
    c = chat(cid)
    if not c or c["status"] != "active" or _busy(c):
        return None
    rows = _queued(cid)
    pending = _pending(c)
    if not rows and not pending:
        _set_waiting(cid, "")
        return None
    if not available()[0]:
        return None
    b = db.business(c["business_id"])
    if not b:
        return None
    try:
        llm.check_robot_limits(b["id"], member=True)
    except llm.LLMError as e:
        _refused(c, rows, str(e), pending)
        return None
    why = _gate_wait()
    if why:
        _set_waiting(cid, why)
        return None
    rid = _start_turn(c, b, rows, pending)
    if rid:
        _set_waiting(cid, "")
    return rid


def _refused(c: dict, rows: list[dict], why: str, pending: dict | None = None) -> None:
    ids = [int(m["id"]) for m in rows]
    meta: dict[str, Any] = {"code": "limit", "msgs": ids, "retry": bool(ids or pending)}
    if pending:
        meta["pending"] = pending
    with _tx() as conn:
        _set_status(conn, ids, "cancelled", frm=("queued",))
        _insert_line(conn, c["id"], "system", WORDS["limit"].format(why=why), "error", meta=meta)
        conn.execute("UPDATE bizchat_chats SET pending=NULL WHERE id=?", (c["id"],))
    _signal(c["id"], c["business_id"])


def _start_turn(c: dict, b: dict, rows: list[dict], pending: dict | None) -> str | None:
    cid = c["id"]
    thread = harness.valid_thread(c.get("thread_id"))
    home = harness.home_of(cid)
    if thread and (home is None or not codex_runner._rollouts(home, thread, jailed=True)):
        thread = None
    why = (pending or {}).get("why")
    ids = [int(m["id"]) for m in rows]
    skip = set(ids)
    mine = [m for m in rows if m["role"] == "user"]
    last_ctx = _jl(mine[-1].get("meta"), {}).get("context") if mine else None
    headline, live = _headline(b)
    resumed = pending is not None
    attended = bool(mine) or (pending.get("attended", True) is not False if resumed else not rows)
    head = harness.header(b, now=db.now(), context=last_ctx, headline=headline, live=live, tasks=_task_lines(c, b),
                          attended=attended)
    notes, unanswered, history = [], [], []
    if thread:
        if not why:
            notes, unanswered = _since(c, skip)
    else:
        history = _history(cid, skip)
    resume = _resume_line(why, (pending or {}).get("after")) if (thread or not rows) else ""
    prompt, n = harness.turn_prompt(head, [harness.queued_line(m) for m in rows], history=history,
                                    resume=resume, notes=notes, unanswered=unanswered,
                                    mixed=any(m["role"] == "task" for m in rows))
    taken = ids[:n]
    eff = c["effort"] if c["effort"] in EFFORTS else default_effort()
    carried = [m for m in rows if int(m["id"]) in set(taken)]
    from_tasks = [t for t in ((_jl(m.get("meta"), {}) or {}).get("task") for m in carried if m["role"] == "task") if t]
    from_tasks = list(dict.fromkeys([*((pending or {}).get("from_tasks") or []), *from_tasks]))[:20]
    meta = {"member": True, "chat": {"chat_id": cid, "business_id": b["id"], "msgs": taken, "effort": runs_as(eff),
                                     "requested_effort": eff, "restarts": int((pending or {}).get("restarts") or 0),
                                     "fresh": not thread, "why": why or None,
                                     "attended": attended, "from_tasks": from_tasks}}
    with _start_lock:
        why = _gate_wait()
        if why:
            _set_waiting(cid, why)
            return None
        rid = codex_runner.new_run(None, kind="subtask", role=ROLE, runtime=ROLE, title=f"Chat · {b['name']}"[:200],
                                   prompt=_scrub(prompt), thread_id=thread, meta=meta)
        _register(rid, cid)
        with _tx() as conn:
            _set_status(conn, taken, "sent", frm=("queued",), turn_id=rid)
            conn.execute("UPDATE bizchat_chats SET turn_run=?, pending=NULL, updated_at=? WHERE id=?",
                         (rid, db.now(), cid))
        _signal(cid, b["id"])
        try:
            codex_runner.start(rid)
        except Exception as e:
            log.warning("bizchat run %s did not start: %s", rid, e)
    st = (_run(rid) or {}).get("status")
    if st in ENDED:
        settle(rid)
    elif st == "queued":
        _unstart(rid, cid, taken)
    return rid


def _unstart(rid: str, cid: str, ids: list[int]) -> None:
    if codex_runner.claim_run(rid, ("queued",), "stopped", ended_at=db.now(), error="not started",
                              meta={"chat_settled": db.now(), "chat_stop": "recover"}):
        with _tx() as conn:
            _set_status(conn, ids, "queued", frm=("sent",), turn_id=None)
            conn.execute("UPDATE bizchat_chats SET turn_run=NULL WHERE id=? AND turn_run=?", (cid, rid))
        _forget_run(rid)
        _signal(cid)



_HTTP_402 = re.compile(r"\b402\b")


def outcome(run: dict) -> str:
    """How a turn's run ended: done | recover | stopped | stall | cap | archived | restart | paused | limit | budget | upstream | error."""
    from . import resources
    meta = _meta(run)
    st = run.get("status")
    if st == "done":
        return "done"
    stop = meta.get("chat_stop")
    if stop == "recover":
        return "recover"
    if stop == "member":
        return "stopped"
    if stop in ("stall", "cap"):
        return stop
    if stop in ("archive", "forget"):
        return "archived"
    if st == "interrupted" or meta.get("app_stop"):
        return "restart"
    err = str(run.get("error") or "")
    if st == "stopped" and err.strip() == resources.STOP_REASON:
        return "paused"
    if meta.get("chat_limit"):
        return "limit"
    if meta.get("budget_error") or meta.get("plan_error") or _HTTP_402.search(err) \
            or any(k in err for k in ("insufficient_balance", "paid_plan_required")):
        return "budget"
    if meta.get("upstream_error"):
        return "upstream"
    if st == "stopped":
        return "stopped"
    return "error"


def _delivered(run: dict) -> bool:
    """Whether the turn's prompt reached a conversation: its Codex started (a pid), has a thread, and the run's own events showed it (meta.chat_live)."""
    return bool(run.get("pid")) and bool(harness.valid_thread(run.get("thread_id"))) and bool(_meta(run).get(
        "chat_live"))


def final_text(run: dict) -> str:
    """The turn's answer: the `-o` file (no link followed on the way, at most FINAL_MAX bytes; removed once read), else the last message this process saw, else its last message step."""
    home = harness.run_home(run)
    text = ""
    if home is not None:
        name = f"{run['id']}.md"
        try:
            text = ugs.read_in(home, f"{harness.LAST}/{name}", FINAL_MAX).decode("utf-8", "replace").strip()
        except OSError:
            text = ""
        from .bot.codex import _remove_in
        _remove_in(home / harness.LAST, name)
    if not text:
        text = _last_text.get(run["id"], "").strip()
    if not text:
        s = db.q1("SELECT text FROM bizchat_steps WHERE turn_id=? AND kind='message' ORDER BY id DESC LIMIT 1",
                  (run["id"],))
        text = (s or {}).get("text", "").strip()
    return text


def _claim_settle(rid: str) -> bool:
    meta = "CASE WHEN json_valid(meta) THEN meta ELSE '{}' END"
    return codex_runner.claim(
        f"UPDATE runs SET meta=json_set({meta}, '$.chat_settled', ?) WHERE id=? AND role=? AND status IN "
        f"('done','failed','stopped','interrupted') AND json_extract({meta}, '$.chat_settled') IS NULL",
        (db.now(), rid, ROLE))


def settle(rid: str) -> bool:
    cid = harness.chat_meta(_run(rid)).get("chat_id")
    if not cid:
        return False
    with _lock_of(cid):
        with _lock:
            _settling.add(cid)
        try:
            done = _settle(rid, cid)
        finally:
            with _lock:
                _settling.discard(cid)
    if done:
        _signal(cid)
        c = chat(cid)
        if c and c["status"] == "active" and _serving():
            _spawn(kick, cid)
    return done


def _release(rid: str) -> None:
    """The run's token and jail marks — what a run holds while it lives."""
    try:
        from . import agent_api
        agent_api.revoke_scoped(run_id=rid)
    except Exception as e:
        log.warning("bizchat run %s: token not revoked: %s", rid, e)
    harness.forget_run(rid)


def _settle(rid: str, cid: str) -> bool:
    if not _claim_settle(rid):
        return False
    run = _run(rid) or {}
    _release(rid)
    try:
        kind = outcome(run)
        if harness.chat_meta(run).get("job"):
            from . import bizchat_tasks
            bizchat_tasks.settle_job(run, cid)
        elif kind != "recover":
            _close(run, cid, kind)
    except Exception as e:
        log.warning("bizchat run %s not settled: %s", rid, e, exc_info=True)
        db.x("UPDATE bizchat_chats SET turn_run=NULL WHERE id=? AND turn_run=?", (cid, rid))
    finally:
        _forget_run(rid)
    return True


def _line_for(run: dict, kind: str, cm: dict) -> tuple[str, str, str, dict] | None:
    """(role, status, text, meta) of the line a turn closes with — None for a turn that is continued or one of a deleted chat."""
    meta = {"code": kind, "msgs": _ids(cm.get("msgs")), "effort": cm.get("effort")}
    if kind == "done":
        text = final_text(run)
        if text:
            start, end = run.get("started_at"), run.get("ended_at")
            steps = db.q1("SELECT COUNT(*) AS n FROM bizchat_steps WHERE turn_id=?", (run["id"],))["n"]
            return ("assistant", "done", text, {**meta, "code": None, "steps": int(steps),
                                                 "cost_usd": round(float(run.get("cost_usd") or 0.0), 6),
                                                 "duration_s": round(float(end) - float(start), 1)
                                                 if start and end else None})
        return "system", "error", WORDS["no_answer"], {**meta, "code": "no_answer", "retry": True}
    if kind == "stopped":
        return "system", "stopped", WORDS["stopped"], {**meta, "retry": True}
    if kind in ("stall", "cap"):
        last = _last_update(run["id"])
        text = WORDS["last_update"].format(line=WORDS[kind], text=last) if last else WORDS[kind]
        return "system", "error", text, {**meta, "retry": True}
    if kind in ("upstream", "budget"):
        return "system", "error", WORDS[kind], {**meta, "retry": True}
    if kind == "limit":
        return "system", "error", WORDS["limit"].format(why=_meta(run).get("chat_limit")), {**meta, "retry": True}
    if kind == "error":
        why = _one_line(str(run.get("error") or "").splitlines()[0] if run.get("error") else "no reason given", 160)
        return "system", "error", WORDS["failed"].format(why=why), {**meta, "retry": True}
    return None


LAST_UPDATE_MAX = 500


def _last_update(rid: str) -> str:
    """A turn's last progress message to the member (its trace's newest 'message' step), one line, at most LAST_UPDATE_MAX characters — '' when it wrote none."""
    try:
        row = db.q1("SELECT text FROM bizchat_steps WHERE turn_id=? AND kind='message' ORDER BY id DESC LIMIT 1",
                    (rid,))
    except Exception:
        return ""
    text = _scrub(str((row or {}).get("text") or "")).replace("**", "").replace("`", "")
    return _one_line(text, LAST_UPDATE_MAX)


def _close(run: dict, cid: str, kind: str) -> None:
    rid = run["id"]
    c = chat(cid)
    if not c:
        return
    cm = harness.chat_meta(run)
    carried = _ids(cm.get("msgs"))
    thread = harness.valid_thread(run.get("thread_id"))
    delivered = _delivered(run)
    saw = bool(thread and delivered)
    restarts = int(cm.get("restarts") or 0)
    pending: dict | None = None
    requeue = False
    line = None
    if kind in ("restart", "paused"):
        n = restarts + (1 if kind == "restart" else 0)
        if n > RESTARTS_MAX:
            line = ("system", "error", WORDS["restart_twice"], {"code": "restart", "msgs": carried, "retry": True})
        else:
            pending = {"why": kind, "restarts": n, **_who(cm)}
            requeue = not saw
    elif kind != "archived":
        line = _line_for(run, kind, cm)
    errors = 0 if kind == "done" else int(c.get("turn_errors") or 0) + (1 if line and line[1] == "error" else 0)
    with _tx() as conn:
        line_id = _insert_line(conn, cid, line[0], line[2], line[1], turn_id=rid, meta=line[3]) if line else 0
        if requeue:
            _set_status(conn, carried, "queued", frm=("sent",), turn_id=None)
        elif kind == "stopped" and not saw:
            _set_status(conn, carried, "cancelled", frm=("sent",))
        sets = {"turn_errors": errors, "pending": db.jdump(pending) if pending else None, "updated_at": db.now()}
        if saw:
            sets["thread_id"] = thread
            sets["seen_msg"] = max([int(c.get("seen_msg") or 0), line_id, *carried])
        elif kind == "error" and run.get("pid") and run.get("thread_id") and c.get("thread_id") == run.get("thread_id"):
            sets["thread_id"] = None
            sets["seen_msg"] = 0
        cols = ", ".join(f"{k}=?" for k in sets)
        conn.execute(f"UPDATE bizchat_chats SET {cols} WHERE id=? AND (turn_run=? OR turn_run IS NULL)",
                     (*sets.values(), cid, rid))
        conn.execute("UPDATE bizchat_chats SET turn_run=NULL WHERE id=? AND turn_run=?", (cid, rid))


def _on_finish(run_id: str) -> None:
    """codex_runner.on_finish: a run ended — a chat turn's is settled now (the loop's pass is the fallback)."""
    r = db.q1("SELECT role FROM runs WHERE id=?", (run_id,))
    if r and r.get("role") == ROLE:
        settle(run_id)


codex_runner.on_finish(_on_finish)



def _mark_stop(rid: str, why: str) -> None:
    with db._write_lock:
        db.x("UPDATE runs SET meta=json_set(CASE WHEN json_valid(meta) THEN meta ELSE '{}' END, '$.chat_stop', ?) "
             "WHERE id=? AND json_extract(CASE WHEN json_valid(meta) THEN meta ELSE '{}' END, '$.chat_stop') IS NULL",
             (why, rid))


def _stop_run(rid: str, why: str, reason: str) -> None:
    _mark_stop(rid, why)
    codex_runner.stop(rid, reason)



def live_runs() -> list[dict]:
    return db.q("SELECT * FROM runs WHERE role=? AND status IN ('queued','running') ORDER BY created_at", (ROLE,))


def _watch(now: float) -> None:
    """Stop a running turn that went silent (STALL_S) or ran past RUN_MAX_S."""
    from . import bizchat_tasks
    for r in live_runs():
        if r["status"] != "running" or _meta(r).get("chat_stop"):
            continue
        job = bool(harness.chat_meta(r).get("job"))
        run_max, stall = (bizchat_tasks.JOB_RUN_MAX_S, bizchat_tasks.JOB_STALL_S) if job else (RUN_MAX_S, STALL_S)
        started = float(r.get("started_at") or now)
        if now - started > run_max:
            _mark_stop(r["id"], "cap")
            _spawn(codex_runner.stop, r["id"], "the chat's time for one answer is used")
            continue
        quiet = now - float(r.get("last_event_at") or started)
        if quiet > stall and codex_runner.is_running(r["id"]):
            _mark_stop(r["id"], "stall")
            _spawn(codex_runner.stop, r["id"], f"stalled: no events for {int(quiet // 60)} min")


def _settle_pass(now: float) -> int:
    rows = db.q("SELECT id FROM runs WHERE business_id IS NULL AND created_at>? AND role=? AND status IN "
                "('done','failed','stopped','interrupted') AND meta NOT LIKE '%\"chat_settled\"%'",
                (now - SETTLE_LOOKBACK_S, ROLE))
    mine = codex_runner.tracked()
    return sum(1 for r in rows if r["id"] not in mine and settle(r["id"]))


def due_chats() -> list[str]:
    """Chats with queued messages or a turn to continue (the loop kicks them)."""
    ids = [r["chat_id"] for r in db.q("SELECT DISTINCT chat_id FROM bizchat_messages WHERE status='queued'")]
    ids += [r["id"] for r in db.q("SELECT id FROM bizchat_chats WHERE pending IS NOT NULL AND status='active'")]
    return list(dict.fromkeys(ids))


def prune(now: float | None = None) -> None:
    now = float(now if now is not None else db.now())
    cut = now - KEEP_DAYS * 86400
    db.x("DELETE FROM bizchat_steps WHERE ts<?", (cut,))
    try:
        from . import bizchat_tasks
        bizchat_tasks.prune(now)
    except Exception as e:
        log.warning("bizchat: task folders not pruned: %s", e)
    live = {r["thread_id"] for r in live_runs() if r.get("thread_id")}
    live |= {r["thread_id"] for r in db.q("SELECT thread_id FROM bizchat_chats WHERE thread_id IS NOT NULL AND "
                                          "status='active'")}
    if not harness.HOME_DIR.is_dir():
        return
    for home in harness.HOME_DIR.iterdir():
        ses = home / "sessions"
        try:
            if not stat.S_ISDIR(os.lstat(home).st_mode) or not stat.S_ISDIR(os.lstat(ses).st_mode):
                continue
        except OSError:
            continue
        for root, dirs, files in os.walk(ses, followlinks=False):
            for f in files:
                if not f.startswith("rollout-") or not f.endswith(".jsonl") or any(t in f for t in live):
                    continue
                p = os.path.join(root, f)
                try:
                    st = os.lstat(p)
                    if stat.S_ISREG(st.st_mode) and st.st_mtime < cut:
                        os.unlink(p)
                except OSError:
                    continue


def tick(now: float | None = None) -> None:
    now = float(now if now is not None else time.time())
    try:
        if now - _state["settle_at"] >= SETTLE_EVERY_S or now < _state["settle_at"]:
            _state["settle_at"] = now
            _settle_pass(now)
        _watch(now)
        if now - _state["tasks_at"] >= TASKS_EVERY_S or now < _state["tasks_at"]:
            _state["tasks_at"] = now
            from . import bizchat_tasks
            bizchat_tasks.tick(now)
        for cid in due_chats():
            kick(cid)
        if now - _state["prune_at"] >= PRUNE_EVERY_S:
            _state["prune_at"] = now
            prune(now)
    except Exception as e:
        log.warning("bizchat tick failed: %s", e, exc_info=True)


def recover() -> int:
    mine = codex_runner.tracked()
    n = 0
    for r in db.q("SELECT * FROM runs WHERE role=? AND status IN ('queued','running')", (ROLE,)):
        if r["id"] in mine:
            continue
        if r["status"] == "running":
            codex_runner._reap(r.get("pid"), r["id"])
        if not codex_runner.claim_run(r["id"], ("queued", "running"), "stopped", ended_at=db.now(),
                                      error="the app restarted",
                                      meta={"chat_settled": db.now(), "chat_stop": "recover"}):
            continue
        n += 1
        _release(r["id"])
        _forget_run(r["id"])
        cm = harness.chat_meta(r)
        cid = cm.get("chat_id")
        if not cid:
            continue
        with _lock_of(cid):
            if cm.get("job"):
                from . import bizchat_tasks
                bizchat_tasks.recovered(r)
            else:
                _recovered(r, cid, cm)
        _signal(cid)
    return n


def _recovered(r: dict, cid: str, cm: dict) -> None:
    c = chat(cid)
    if not c:
        return
    carried = _ids(cm.get("msgs"))
    thread = harness.valid_thread(r.get("thread_id"))
    saw = r["status"] == "running" and bool(thread) and bool(r.get("pid")) and bool(_meta(r).get("chat_live"))
    n = int(cm.get("restarts") or 0) + 1
    with _tx() as conn:
        if saw:
            sets = {"thread_id": thread, "seen_msg": max([int(c.get("seen_msg") or 0), *carried])}
            if n > RESTARTS_MAX:
                _insert_line(conn, cid, "system", WORDS["restart_twice"], "error", turn_id=r["id"],
                             meta={"code": "restart", "msgs": carried, "retry": True})
                sets["pending"] = None
            else:
                sets["pending"] = db.jdump({"why": "restart", "restarts": n, **_who(cm)})
        else:
            _set_status(conn, carried, "queued", frm=("sent",), turn_id=None)
            sets = {}
        if sets:
            cols = ", ".join(f"{k}=?" for k in sets)
            conn.execute(f"UPDATE bizchat_chats SET {cols} WHERE id=?", (*sets.values(), cid))
        conn.execute("UPDATE bizchat_chats SET turn_run=NULL WHERE id=? AND turn_run=?", (cid, r["id"]))


def _loop() -> None:
    while not _stop_event.wait(LOOP_S):
        tick()


def start() -> None:
    """From the app's lifespan: recover what an earlier process left, then the loop (none with HCB_BIZCHAT_LOOP=off)."""
    if not _loop_on():
        return
    _state["stopping"] = False
    try:
        recover()
    except Exception as e:
        log.warning("bizchat: recover failed: %s", e, exc_info=True)
    _state["started"] = True
    t = _state.get("thread")
    if t is None or not t.is_alive():
        _stop_event.clear()
        t = threading.Thread(target=_loop, daemon=True, name="bizchat-loop")
        _state["thread"] = t
        t.start()


def stop() -> None:
    _state["stopping"] = True
    _stop_event.set()
    t = _state.get("thread")
    if t is not None and t.is_alive() and t is not threading.current_thread():
        t.join(timeout=LOOP_S + 2)



def _rmtree(p: pathlib.Path | None) -> None:
    try:
        if p is not None and stat.S_ISDIR(os.lstat(p).st_mode):
            shutil.rmtree(p, ignore_errors=True)
        elif p is not None and os.path.lexists(p):
            os.unlink(p)
    except OSError:
        pass


def stop_business(bid: str) -> int:
    return _stop_turns(bid)


def _stop_turns(bid: str) -> int:
    n = 0
    for r in live_runs():
        if harness.chat_meta(r).get("business_id") == bid:
            _stop_run(r["id"], "forget", "the business was deleted")
            n += 1
    return n


def forget(bid: str) -> int:
    cids = [r["id"] for r in db.q("SELECT id FROM bizchat_chats WHERE business_id=?", (bid,))]
    for cid in cids:
        with _lock_of(cid):
            pass
    _stop_turns(bid)
    if cids:
        marks = ",".join("?" * len(cids))
        with _tx() as conn:
            conn.execute(f"DELETE FROM bizchat_steps WHERE chat_id IN ({marks})", cids)
            conn.execute(f"DELETE FROM bizchat_steps WHERE chat_id IN ({marks})", [steps_of(c, True) for c in cids])
            conn.execute(f"DELETE FROM bizchat_messages WHERE chat_id IN ({marks})", cids)
            conn.execute(f"DELETE FROM bizchat_chats WHERE id IN ({marks})", cids)
    from . import bizchat_tasks
    bizchat_tasks.forget(bid, cids)
    for cid in cids:
        _rmtree(harness.home_of(cid))
        _rmtree(harness.work_of(cid))
        with _lock:
            _waiting.pop(cid, None)
    return len(cids)


def live_chat_run(run_id: str | None) -> dict | None:
    """The chat turn's run while it is running (role biz_chat, its meta parsed and naming a business) — the gate's lookup of a jailed peer; None for anything else."""
    from . import agent_api
    return agent_api.chat_run(run_id)



def _biz(bid: str) -> dict:
    b = db.business(bid)
    if not b:
        raise _fail(404, WORDS["unknown_business"])
    return b


def _chat_or_404(cid: str) -> dict:
    c = chat(cid)
    if not c or c["status"] == "documents" or not db.business(c["business_id"]):
        raise _fail(404, WORDS["unknown_chat"])
    return c


def efforts_view() -> list[dict]:
    out = []
    for e in EFFORTS:
        ra = runs_as(e)
        same = WORDS_UI["same_as"].format(level=EFFORT_LABELS.get(ra, ra)) if ra != e else ""
        out.append({"id": e, "label": EFFORT_LABELS[e], "words": robot_models.EFFORT_WORDS.get(e, ""),
                    "runs_as": ra, "runs_as_label": EFFORT_LABELS.get(ra, ra), "same_as": same})
    return out


@router.get("/api/businesses/{bid}/chat")
def bootstrap(bid: str, request: Request, response: Response):
    _member(request)
    b = _biz(bid)
    response.headers.update(NO_STORE)
    ok, why = available()
    rows = chats_of(bid)
    return {"available": ok, "why": why, "business_name": b["name"], "model_label": robot_models.label(MODEL),
            "agent_name": AGENT_NAME,
            "efforts": efforts_view(), "effort_default": default_effort(),
            "chats": [{"id": c["id"], "title": c.get("title") or "", "updated_at": c["updated_at"],
                       "busy": bool(c.get("turn_run"))} for c in rows],
            "chat": chat_view(rows[0]) if rows else None, "words": WORDS_UI, "tabs": list(harness.TABS),
            "sandboxed": True, "tasks_open": _tasks_open(bid)}


def _tasks_open(bid: str) -> int:
    try:
        from . import bizchat_tasks
        return bizchat_tasks.open_count(bid)
    except Exception:
        return 0


@router.post("/api/businesses/{bid}/chats")
def new_chat(bid: str, request: Request, response: Response, body: dict = Body(default_factory=dict)):
    _member(request)
    _biz(bid)
    response.headers.update(NO_STORE)
    eff = (body or {}).get("effort")
    if eff is not None and eff not in EFFORTS:
        raise _fail(422, WORDS["bad_effort"])
    return {"chat": chat_view(create_chat(bid, eff))}


@router.get("/api/chats/{cid}")
def get_chat(cid: str, request: Request, response: Response, after_step: int | None = None,
             after_update: float | None = None):
    _member(request)
    c = _chat_or_404(cid)
    response.headers.update(NO_STORE)
    return thread_view(c, after_step=after_step, after_update=after_update)


@router.get("/api/chats/{cid}/messages")
def older(cid: str, request: Request, response: Response, before: int = 0):
    _member(request)
    c = _chat_or_404(cid)
    response.headers.update(NO_STORE)
    rows = db.q("SELECT * FROM bizchat_messages WHERE chat_id=? AND id<? ORDER BY id DESC LIMIT ?",
                (c["id"], int(before or 0), FIRST_MESSAGES))
    rows.reverse()
    more = bool(rows) and db.q1("SELECT 1 AS x FROM bizchat_messages WHERE chat_id=? AND id<? LIMIT 1",
                                (c["id"], rows[0]["id"])) is not None
    rids = [m["turn_id"] for m in rows if m.get("turn_id")] + [r for r in map(_task_run, rows) if r]
    return {"messages": [message_view(m) for m in rows], "steps": [], "turns": _turns(rids), "more": more}


@router.get("/api/chats/{cid}/turns/{run_id}/steps")
def turn_steps(cid: str, run_id: str, request: Request, response: Response):
    _member(request)
    c = _chat_or_404(cid)
    response.headers.update(NO_STORE)
    rows = db.q("SELECT * FROM bizchat_steps WHERE chat_id IN (?,?) AND turn_id=? ORDER BY id LIMIT ?",
                (c["id"], steps_of(c["id"], True), run_id, TURN_STEPS_MAX))
    return {"steps": [step_view(s) for s in rows], "turns": _turns([run_id])}


def _context(v: Any) -> dict | None:
    """The page's screen when the member sent the message: {tab, params} — only a known tab id, a few short string parameters."""
    if not isinstance(v, dict):
        return None
    tab = v.get("tab")
    if not isinstance(tab, str) or not TAB_RE.match(tab):
        return None
    params = {}
    for k, x in list((v.get("params") if isinstance(v.get("params"), dict) else {}).items())[:10]:
        if isinstance(k, str) and len(k) <= 40 and isinstance(x, (str, int, float)) and len(str(x)) <= 200:
            params[k] = _scrub(str(x))
    return {"tab": tab, "params": params}


@router.post("/api/chats/{cid}/messages")
def post_message(cid: str, request: Request, response: Response, body: dict = Body(default_factory=dict)):
    _member(request)
    c = _chat_or_404(cid)
    response.headers.update(NO_STORE)
    if c["status"] != "active":
        raise _fail(409, WORDS["archived"])
    text = str((body or {}).get("text") or "")
    if not text.strip():
        raise _fail(422, WORDS["empty"])
    if len(text) > TEXT_MAX:
        raise _fail(422, WORDS["too_long"])
    from . import secretscan
    why = secretscan.refusal(text, "message", values=secretscan.own_values())
    if why:
        raise _fail(422, why)
    client_id = (body or {}).get("client_id")
    client_id = client_id if isinstance(client_id, str) and CLIENT_ID_RE.match(client_id) else None
    meta = {"context": _context((body or {}).get("context"))}
    meta = {k: v for k, v in meta.items() if v}
    with _tx() as conn:
        old = conn.execute("SELECT id FROM bizchat_messages WHERE chat_id=? AND client_id=?",
                           (cid, client_id)).fetchone() if client_id else None
        if old:
            mid = int(old[0])
        else:
            mid = _insert_line(conn, cid, "user", text.strip(), "queued", client_id=client_id, meta=meta or None)
            if not (c.get("title") or "").strip():
                conn.execute("UPDATE bizchat_chats SET title=? WHERE id=? AND title=''",
                             (_scrub(_one_line(text, TITLE_AUTO)), cid))
    _signal(cid, c["business_id"])
    _spawn(kick, cid)
    return {"message": message_view(message(mid))}


@router.post("/api/chats/{cid}/stop")
def stop_turn(cid: str, request: Request, response: Response):
    _member(request)
    c = _chat_or_404(cid)
    response.headers.update(NO_STORE)
    with _lock_of(cid):
        c = chat(cid) or c
        rid = _live_turn(c)
        if rid:
            _mark_stop(rid, "member")
        else:
            with _tx() as conn:
                ids = [int(m["id"]) for m in _queued(cid)]
                _set_status(conn, ids, "cancelled", frm=("queued",))
                conn.execute("UPDATE bizchat_chats SET pending=NULL, updated_at=? WHERE id=?", (db.now(), cid))
            _set_waiting(cid, "")
    if rid:
        _spawn(codex_runner.stop, rid, "stopped by the member")
    _signal(cid, c["business_id"])
    return {"chat": chat_view(chat(cid) or c)}


@router.post("/api/chats/{cid}/retry")
def retry(cid: str, request: Request, response: Response):
    _member(request)
    c = _chat_or_404(cid)
    response.headers.update(NO_STORE)
    if c["status"] != "active":
        raise _fail(409, WORDS["archived"])
    with _lock_of(cid):
        c = chat(cid) or c
        if _busy(c):
            raise _fail(409, WORDS["busy"])
        last = db.q1("SELECT * FROM bizchat_messages WHERE chat_id=? AND role NOT IN ('user','task') ORDER BY id DESC "
                     "LIMIT 1", (cid,))
        lm = _jl((last or {}).get("meta"), {}) or {}
        if not last or last["role"] != "system" or last["status"] not in ("error", "stopped") \
                or not (lm.get("retry") or lm.get("retried")):
            raise _fail(409, WORDS["nothing_to_retry"])
        if lm.get("retried"):
            _spawn(kick, cid)
            return {"chat": chat_view(chat(cid) or c)}
        run = _run(last.get("turn_id"))
        saved = bool(run) and _delivered(run) and c.get("thread_id") == run.get("thread_id")
        ids = _ids(lm.get("msgs"))
        kept = lm.get("pending") if isinstance(lm.get("pending"), dict) else None
        with _tx() as conn:
            if saved or kept:
                conn.execute("UPDATE bizchat_chats SET pending=?, updated_at=? WHERE id=?",
                             (db.jdump(kept or {"why": "retry", "restarts": 0, "after": lm.get("code")}), db.now(),
                              cid))
            if not saved:
                _set_status(conn, ids, "queued", frm=("sent", "cancelled"), turn_id=None)
            conn.execute("UPDATE bizchat_messages SET meta=?, updated_at=? WHERE id=?",
                         (db.jdump({**lm, "retry": False, "retried": True}), db.now(), last["id"]))
    _signal(cid, c["business_id"])
    _spawn(kick, cid)
    return {"chat": chat_view(chat(cid) or c)}


@router.patch("/api/chats/{cid}")
def patch_chat(cid: str, request: Request, response: Response, body: dict = Body(default_factory=dict)):
    _member(request)
    c = _chat_or_404(cid)
    response.headers.update(NO_STORE)
    upd: dict[str, Any] = {}
    if "effort" in (body or {}):
        eff = body["effort"]
        if eff not in EFFORTS:
            raise _fail(422, WORDS["bad_effort"])
        upd["effort"] = eff
    if "title" in (body or {}):
        t = body["title"]
        if not isinstance(t, str) or "\n" in t or len(t.strip()) > TITLE_MAX:
            raise _fail(422, WORDS["bad_title"])
        from . import secretscan
        why = secretscan.refusal(t, "title", values=secretscan.own_values())
        if why:
            raise _fail(422, why)
        upd["title"] = _scrub(" ".join(t.split()))
    if upd:
        upd["updated_at"] = db.now()
        db.update("bizchat_chats", "id", cid, upd)
        if "effort" in upd and upd["effort"] != c["effort"]:
            db.set_setting(EFFORT_SETTING, upd["effort"])
        _signal(cid, c["business_id"])
    return {"chat": chat_view(chat(cid) or c)}


@router.delete("/api/chats/{cid}")
def delete_chat(cid: str, request: Request, response: Response):
    _member(request)
    c = _chat_or_404(cid)
    response.headers.update(NO_STORE)
    with _lock_of(cid):
        rid = _live_turn(chat(cid) or c)
        if rid:
            _mark_stop(rid, "archive")
        with _tx() as conn:
            ids = [int(m["id"]) for m in _queued(cid)]
            _set_status(conn, ids, "cancelled", frm=("queued",))
            conn.execute("UPDATE bizchat_chats SET status='archived', pending=NULL, updated_at=? WHERE id=?",
                         (db.now(), cid))
        _set_waiting(cid, "")
    if rid:
        _spawn(codex_runner.stop, rid, "the member deleted the chat")
    from . import bizchat_tasks
    bizchat_tasks.cancel_chat(cid)
    _signal(cid, c["business_id"])
    return {"ok": True}

