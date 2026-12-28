from __future__ import annotations

import threading
import time
from typing import Any, Callable

from .. import db

db.register_schema("""
CREATE TABLE IF NOT EXISTS bot_chats(
  id TEXT PRIMARY KEY, kind TEXT NOT NULL DEFAULT 'sub', name TEXT NOT NULL, purpose TEXT DEFAULT '',
  persona TEXT DEFAULT '', parent_id TEXT, status TEXT NOT NULL DEFAULT 'active',
  summary TEXT DEFAULT '', summary_upto INTEGER DEFAULT 0,
  busy_since REAL, unread INTEGER DEFAULT 0, last_msg_at REAL, settings TEXT DEFAULT '{}',
  created_at REAL NOT NULL, updated_at REAL NOT NULL);
CREATE TABLE IF NOT EXISTS bot_messages(
  id INTEGER PRIMARY KEY AUTOINCREMENT, chat_id TEXT NOT NULL, role TEXT NOT NULL, author TEXT DEFAULT '',
  text TEXT DEFAULT '', card TEXT, status TEXT DEFAULT 'done', client_id TEXT, task_id TEXT,
  meta TEXT DEFAULT '{}', created_at REAL NOT NULL, updated_at REAL NOT NULL);
CREATE INDEX IF NOT EXISTS bot_messages_chat ON bot_messages(chat_id, id);
CREATE INDEX IF NOT EXISTS bot_messages_queued ON bot_messages(status, chat_id);
CREATE INDEX IF NOT EXISTS bot_messages_role_time ON bot_messages(role, created_at);
CREATE UNIQUE INDEX IF NOT EXISTS bot_messages_client ON bot_messages(chat_id, client_id)
  WHERE client_id IS NOT NULL;
CREATE TABLE IF NOT EXISTS bot_events(
  id INTEGER PRIMARY KEY AUTOINCREMENT, ts REAL NOT NULL, chat_id TEXT, kind TEXT NOT NULL, data TEXT DEFAULT '{}');
CREATE TABLE IF NOT EXISTS bot_tasks(
  id TEXT PRIMARY KEY, chat_id TEXT NOT NULL, title TEXT NOT NULL, brief TEXT DEFAULT '',
  status TEXT NOT NULL DEFAULT 'queued', kind TEXT DEFAULT 'task', created_by TEXT DEFAULT 'user',
  job_id TEXT, counted INTEGER DEFAULT 0, steps INTEGER DEFAULT 0, cost REAL DEFAULT 0,
  log TEXT DEFAULT '[]', result TEXT DEFAULT '', follow_up_at REAL, resume_at REAL, run_id TEXT,
  meta TEXT DEFAULT '{}', created_at REAL NOT NULL, updated_at REAL NOT NULL, started_at REAL, finished_at REAL);
CREATE INDEX IF NOT EXISTS bot_tasks_status ON bot_tasks(status, resume_at);
CREATE TABLE IF NOT EXISTS bot_once(key TEXT PRIMARY KEY, result TEXT, ts REAL NOT NULL);
""")
db.ensure_column("bot_chats", "resume_at", "REAL")

DEFAULTS: dict[str, Any] = {
    "bot.lang": "",
    "bot.auto_send_email": False,
    "bot.push": True,
    "bot.browser_mobile": True,
    "bot.deep": False,
    "bot.browser_backend": "local",
    "bot.lang_detected": "",
    "bot.tz": "",
    "bot.activated": 0,
    "bot.searches_week": 0,
    "bot.searches_week_of": "",
    "bot.cursor.tasks": 0,
    "bot.cursor.notifications": 0,
    "bot.last_upsell_at": 0,
    "bot.pace_bias": 1.0,
    "bot.review_at": 0,
    "bot.email_via": "auto",
    "bot.browser_engine": "auto",
    "bot.browser_driver": "playwright",
    "bot.vision": 1,
}
PUBLIC = ("bot.lang", "bot.auto_send_email", "bot.push", "bot.browser_mobile", "bot.browser_backend")
PUBLIC += ("bot.email_via",)
PUBLIC += ("bot.browser_engine", "bot.vision")

ROLES = ("user", "bot", "card", "system", "peer")
INBOUND = ("user", "peer", "system")
BUSY_STALE_S = 15 * 60
TYPING_EVERY_S = 1.0

WAKE = threading.Event()
_typing_at: dict[str, tuple[bool, str, float]] = {}
_presence = {"at": 0.0}
CARD_HANDLERS: dict[str, Callable[[dict, dict, Any], dict]] = {}



def setting(key: str, default: Any = None) -> Any:
    v = db.get_setting(key, None)
    if v is None:
        return DEFAULTS.get(key, default) if default is None else default
    return v


def set_setting(key: str, value: Any) -> None:
    db.set_setting(key, value)



_activated = {"v": None, "at": 0.0}


def activated() -> bool:
    now = time.time()
    if _activated["v"] is True:
        return True
    if now - _activated["at"] < 5.0 and _activated["v"] is not None:
        return bool(_activated["v"])
    try:
        v = bool(float(db.get_setting("bot.activated", 0) or 0))
    except (TypeError, ValueError):
        v = False
    _activated.update(v=v, at=now)
    return v


def activate() -> None:
    if activated():
        return
    db.set_setting("bot.activated", time.time())
    _activated.update(v=True, at=time.time())
    wake()


def forget_activation() -> None:
    """Tests: read the setting again."""
    _activated.update(v=None, at=0.0)



def wake() -> None:
    WAKE.set()


def wait(timeout: float) -> bool:
    got = WAKE.wait(timeout)
    WAKE.clear()
    return got


def note_present(request: Any) -> None:
    """The member's page called a /api/bot route: present when it says ``X-HCB-Active: 1`` (a real interaction or a visible page), not for background polls (``X-HCB-Active: 0``)."""
    try:
        h = request.headers
        if str(h.get("x-hcb-active", "")).strip() == "1":
            _presence["at"] = time.time()
        lang = str(h.get("x-hcb-lang", "") or "").strip()
        if lang:
            from .words import lang_of
            code = lang_of(lang)
            if code != setting("bot.lang_detected"):
                set_setting("bot.lang_detected", code)
        tz = str(h.get("x-hcb-tz", "") or "").strip()[:64]
        if tz and tz != setting("bot.tz") and _valid_tz(tz):
            set_setting("bot.tz", tz)
    except Exception:
        pass


def _valid_tz(name: str) -> bool:
    try:
        from zoneinfo import ZoneInfo
        ZoneInfo(name)
        return True
    except Exception:
        return False



def once_get(key: str) -> Any:
    r = db.q1("SELECT result FROM bot_once WHERE key=?", (key,))
    return None if r is None else db.jload(r.get("result"), None)


def once_put(key: str, result: Any) -> None:
    db.x("INSERT OR REPLACE INTO bot_once(key, result, ts) VALUES (?,?,?)", (key, db.jdump(result), db.now()))


def user_present(within: float = 60.0) -> bool:
    return time.time() - _presence["at"] < within



def _chat_row(r: dict | None) -> dict | None:
    if not r:
        return None
    r = dict(r)
    r["settings"] = db.jload(r.get("settings"), {}) or {}
    return r


def _msg_row(r: dict | None) -> dict | None:
    if not r:
        return None
    r = dict(r)
    r["card"] = db.jload(r.get("card"), None)
    r["meta"] = db.jload(r.get("meta"), {}) or {}
    return r


def _task_row(r: dict | None) -> dict | None:
    if not r:
        return None
    r = dict(r)
    r["log"] = db.jload(r.get("log"), []) or []
    r["meta"] = db.jload(r.get("meta"), {}) or {}
    return r


def scrub(text: Any) -> str:
    """Every stored text without vault values or key-shaped strings (vault.scrub)."""
    s = "" if text is None else str(text)
    if not s:
        return s
    try:
        from .. import vault
        return vault.scrub(s)
    except Exception:
        try:
            from ..terminal import scrub_text
            return scrub_text(s)
        except Exception:
            return s


def _scrub_deep(v: Any) -> Any:
    if isinstance(v, str):
        return scrub(v)
    if isinstance(v, list):
        return [_scrub_deep(x) for x in v]
    if isinstance(v, dict):
        return {k: _scrub_deep(x) for k, x in v.items()}
    return v



def emit(chat_id: str | None, kind: str, data: Any = None) -> int:
    eid = db.insert("bot_events", {"ts": db.now(), "chat_id": chat_id, "kind": kind,
                                   "data": db.jdump(data if data is not None else {})})
    return eid


def events_since(after_id: int, limit: int = 200) -> list[dict]:
    rows = db.q("SELECT * FROM bot_events WHERE id>? ORDER BY id LIMIT ?", (int(after_id or 0), int(limit)))
    for r in rows:
        r["data"] = db.jload(r.get("data"), {}) or {}
    return rows


def last_event_id() -> int:
    r = db.q1("SELECT max(id) AS m FROM bot_events")
    return int((r or {}).get("m") or 0)


def typing(chat_id: str, on: bool, label: str = "") -> None:
    """The page's 'Thinking…' line."""
    on = bool(on)
    now = time.time()
    last = _typing_at.get(chat_id)
    if on and last is not None and last[0] is True and last[1] == label and now - last[2] < TYPING_EVERY_S:
        return
    _typing_at[chat_id] = (on, label, now)
    emit(chat_id, "typing", {"on": on, "label": label})


def prune_events(keep_s: float = 7 * 86400) -> int:
    cut = db.now() - keep_s
    before = db.q1("SELECT count(*) AS n FROM bot_events WHERE ts<?", (cut,))
    db.x("DELETE FROM bot_events WHERE ts<?", (cut,))
    return int((before or {}).get("n") or 0)



def create_chat(name: str, *, kind: str = "sub", purpose: str = "", persona: str = "",
                parent_id: str | None = None, chat_id: str | None = None) -> dict:
    now = db.now()
    cid = chat_id or db.new_id("bc")
    db.insert("bot_chats", {"id": cid, "kind": kind, "name": scrub(name)[:80] or "Bot", "purpose": scrub(purpose),
                            "persona": scrub(persona), "parent_id": parent_id, "status": "active",
                            "created_at": now, "updated_at": now, "last_msg_at": now})
    c = chat(cid)
    emit(cid, "chat", {"chat": c})
    return c


def main_chat() -> dict:
    r = db.q1("SELECT * FROM bot_chats WHERE kind='main' ORDER BY created_at LIMIT 1")
    if r:
        return _chat_row(r)
    from .words import WORDS, t
    with db._write_lock:
        r = db.q1("SELECT * FROM bot_chats WHERE kind='main' ORDER BY created_at LIMIT 1")
        if r:
            return _chat_row(r)
        return create_chat(t(WORDS, "bot_name"), kind="main", purpose=t(WORDS, "main_purpose"))


def chat(chat_id: str) -> dict | None:
    return _chat_row(db.q1("SELECT * FROM bot_chats WHERE id=?", (chat_id,)))


def chats(include_archived: bool = False) -> list[dict]:
    sql = "SELECT * FROM bot_chats" + ("" if include_archived else " WHERE status='active'")
    sql += " ORDER BY CASE kind WHEN 'main' THEN 0 ELSE 1 END, COALESCE(last_msg_at, created_at) DESC"
    return [_chat_row(r) for r in db.q(sql)]


def update_chat(chat_id: str, **fields: Any) -> dict | None:
    if "settings" in fields and not isinstance(fields["settings"], str):
        fields["settings"] = db.jdump(fields["settings"])
    for k in ("name", "purpose", "persona", "summary"):
        if k in fields and fields[k] is not None:
            fields[k] = scrub(fields[k])
    fields["updated_at"] = db.now()
    db.update("bot_chats", "id", chat_id, fields)
    c = chat(chat_id)
    if c:
        emit(chat_id, "chat", {"chat": c})
    return c


def claim_chat(chat_id: str, now: float | None = None) -> bool:
    from ..codex_runner import claim
    now = now or db.now()
    return claim("UPDATE bot_chats SET busy_since=? WHERE id=? AND (busy_since IS NULL OR busy_since<?)",
                 (now, chat_id, now - BUSY_STALE_S))


def release_chat(chat_id: str) -> None:
    db.x("UPDATE bot_chats SET busy_since=NULL WHERE id=?", (chat_id,))


def busy(chat_id: str) -> bool:
    c = db.q1("SELECT busy_since FROM bot_chats WHERE id=?", (chat_id,))
    return bool(c and c.get("busy_since") and db.now() - c["busy_since"] < BUSY_STALE_S)



def add_message(chat_id: str, role: str, text: str = "", *, author: str = "", card: dict | None = None,
                status: str | None = None, client_id: str | None = None, task_id: str | None = None,
                meta: dict | None = None) -> dict:
    if role not in ROLES:
        raise ValueError(f"unknown role {role!r}")
    if client_id:
        old = db.q1("SELECT * FROM bot_messages WHERE chat_id=? AND client_id=?", (chat_id, client_id))
        if old:
            return _msg_row(old)
    now = db.now()
    st = status or ("queued" if role in INBOUND else "done")
    row = {"chat_id": chat_id, "role": role, "author": author or role, "text": scrub(text)[:20000],
           "card": db.jdump(_scrub_deep(card)) if card is not None else None, "status": st,
           "client_id": client_id or None, "task_id": task_id, "meta": db.jdump(meta or {}),
           "created_at": now, "updated_at": now}
    try:
        mid = db.insert("bot_messages", row)
    except Exception:
        if client_id:
            old = db.q1("SELECT * FROM bot_messages WHERE chat_id=? AND client_id=?", (chat_id, client_id))
            if old:
                return _msg_row(old)
        raise
    if role in ("bot", "card"):
        db.x("UPDATE bot_chats SET last_msg_at=?, unread=unread+1, updated_at=? WHERE id=?", (now, now, chat_id))
    else:
        db.x("UPDATE bot_chats SET last_msg_at=?, updated_at=? WHERE id=?", (now, now, chat_id))
    m = message(mid)
    emit(chat_id, "message", {"message": m})
    if role in INBOUND:
        wake()
    return m


def message(mid: int) -> dict | None:
    return _msg_row(db.q1("SELECT * FROM bot_messages WHERE id=?", (int(mid),)))


def messages(chat_id: str, *, before: int | None = None, after: int | None = None, limit: int = 50) -> list[dict]:
    limit = max(1, min(int(limit or 50), 500))
    if after is not None:
        rows = db.q("SELECT * FROM bot_messages WHERE chat_id=? AND id>? ORDER BY id LIMIT ?",
                    (chat_id, int(after), limit))
        return [_msg_row(r) for r in rows]
    if before is not None:
        rows = db.q("SELECT * FROM bot_messages WHERE chat_id=? AND id<? ORDER BY id DESC LIMIT ?",
                    (chat_id, int(before), limit))
    else:
        rows = db.q("SELECT * FROM bot_messages WHERE chat_id=? ORDER BY id DESC LIMIT ?", (chat_id, limit))
    return [_msg_row(r) for r in reversed(rows)]


def queued(chat_id: str | None = None) -> list[dict]:
    marks = ",".join("?" * len(INBOUND))
    if chat_id is None:
        rows = db.q(f"SELECT * FROM bot_messages WHERE status='queued' AND role IN ({marks}) ORDER BY id",
                    INBOUND)
    else:
        rows = db.q(f"SELECT * FROM bot_messages WHERE chat_id=? AND status='queued' AND role IN ({marks}) "
                    "ORDER BY id", (chat_id, *INBOUND))
    return [_msg_row(r) for r in rows]


def chats_with_queued() -> list[str]:
    marks = ",".join("?" * len(INBOUND))
    rows = db.q(f"SELECT DISTINCT chat_id FROM bot_messages WHERE status='queued' AND role IN ({marks})", INBOUND)
    return [r["chat_id"] for r in rows]


def mark_seen(ids: list[int]) -> None:
    from ..codex_runner import claim
    for mid in ids:
        if claim("UPDATE bot_messages SET status='seen', updated_at=? WHERE id=? AND status='queued'",
                 (db.now(), int(mid))):
            m = message(mid)
            if m:
                emit(m["chat_id"], "update", {"message": m})


def requeue(ids: list[int]) -> None:
    """Messages a turn took but could not answer (the pace held it, the app stopped) go back to the queue."""
    for mid in ids:
        db.x("UPDATE bot_messages SET status='queued', updated_at=? WHERE id=? AND status='seen'", (db.now(), int(mid)))
        m = message(mid)
        if m:
            emit(m["chat_id"], "update", {"message": m})


def update_message(mid: int, **fields: Any) -> dict | None:
    if "text" in fields:
        fields["text"] = scrub(fields["text"])
    if "meta" in fields and not isinstance(fields["meta"], str):
        fields["meta"] = db.jdump(fields["meta"])
    fields["updated_at"] = db.now()
    db.update("bot_messages", "id", int(mid), fields)
    m = message(mid)
    if m:
        emit(m["chat_id"], "update", {"message": m})
    return m


def update_meta(mid: int, **meta: Any) -> dict | None:
    m = message(mid)
    if not m:
        return None
    return update_message(mid, meta={**(m.get("meta") or {}), **meta})


def update_card(mid: int, **card_fields: Any) -> dict | None:
    m = message(mid)
    if not m:
        return None
    card = {**(m.get("card") or {}), **_scrub_deep(card_fields)}
    return update_message(mid, card=db.jdump(card))


def register_card(type_: str, fn: Callable[[dict, dict, Any], dict]) -> None:
    CARD_HANDLERS[type_] = fn



def new_task(chat_id: str, title: str, brief: str = "", *, kind: str = "task", created_by: str = "user",
             job_id: str | None = None, status: str = "queued", meta: dict | None = None,
             resume_at: float | None = None) -> dict:
    now = db.now()
    tid = db.new_id("bt")
    db.insert("bot_tasks", {"id": tid, "chat_id": chat_id, "title": scrub(title)[:200], "brief": scrub(brief),
                            "status": status, "kind": kind, "created_by": created_by, "job_id": job_id,
                            "meta": db.jdump(meta or {}), "resume_at": resume_at,
                            "created_at": now, "updated_at": now})
    tk = task(tid)
    emit(chat_id, "task", {"task": public_task(tk)})
    wake()
    return tk


def task(task_id: str) -> dict | None:
    return _task_row(db.q1("SELECT * FROM bot_tasks WHERE id=?", (task_id,)))


def tasks(chat_id: str | None = None, status: tuple[str, ...] | None = None, limit: int = 100) -> list[dict]:
    sql, args = "SELECT * FROM bot_tasks WHERE 1=1", []
    if chat_id:
        sql += " AND chat_id=?"
        args.append(chat_id)
    if status:
        sql += f" AND status IN ({','.join('?' * len(status))})"
        args.extend(status)
    sql += " ORDER BY created_at DESC LIMIT ?"
    args.append(int(limit))
    return [_task_row(r) for r in db.q(sql, args)]


def update_task(task_id: str, **fields: Any) -> dict | None:
    for k in ("log", "meta"):
        if k in fields and not isinstance(fields[k], str):
            fields[k] = db.jdump(_scrub_deep(fields[k]))
    for k in ("title", "brief", "result"):
        if k in fields and fields[k] is not None:
            fields[k] = scrub(fields[k])
    fields["updated_at"] = db.now()
    db.update("bot_tasks", "id", task_id, fields)
    tk = task(task_id)
    if tk:
        emit(tk["chat_id"], "task", {"task": public_task(tk)})
    return tk


def claim_task(task_id: str, frm: tuple[str, ...], to: str, **fields: Any) -> bool:
    from ..codex_runner import claim
    fields["updated_at"] = db.now()
    sets = ", ".join(f"{k}=?" for k in ("status", *fields))
    won = claim(f"UPDATE bot_tasks SET {sets} WHERE id=? AND status IN ({','.join('?' * len(frm))})",
                (to, *fields.values(), task_id, *frm))
    if won:
        tk = task(task_id)
        if tk:
            emit(tk["chat_id"], "task", {"task": public_task(tk)})
    return won


def public_task(tk: dict | None) -> dict | None:
    if not tk:
        return None
    return {k: tk.get(k) for k in ("id", "chat_id", "title", "status", "kind", "created_by", "job_id", "steps",
                                   "result", "follow_up_at", "resume_at", "created_at", "updated_at",
                                   "started_at", "finished_at")}
