from __future__ import annotations

import csv as _csv
import datetime as dt
import io
import logging
import re
from typing import Any

from fastapi import APIRouter, Depends, HTTPException
from fastapi.responses import Response

from .. import db
from . import store, words
from .tasks import NoStoreRoute, _num, guard
from .tools import Ctx, tool

_log = logging.getLogger("bizbuilder.bot.crm")

db.register_schema("""
CREATE TABLE IF NOT EXISTS bot_contacts(
  id TEXT PRIMARY KEY, name TEXT DEFAULT '', email TEXT DEFAULT '', phone TEXT DEFAULT '', company TEXT DEFAULT '',
  role TEXT DEFAULT '', url TEXT DEFAULT '', tags TEXT DEFAULT '[]', status TEXT DEFAULT 'new',
  notes TEXT DEFAULT '', source TEXT DEFAULT '', next_action TEXT DEFAULT '', next_action_at REAL,
  last_contact_at REAL, created_at REAL NOT NULL, updated_at REAL NOT NULL);
CREATE INDEX IF NOT EXISTS bot_contacts_email ON bot_contacts(email COLLATE NOCASE);
CREATE TABLE IF NOT EXISTS bot_interactions(
  id INTEGER PRIMARY KEY AUTOINCREMENT, contact_id TEXT NOT NULL, ts REAL NOT NULL, kind TEXT NOT NULL,
  summary TEXT DEFAULT '', ref TEXT DEFAULT '', chat_id TEXT, task_id TEXT);
CREATE INDEX IF NOT EXISTS bot_interactions_contact ON bot_interactions(contact_id, ts);
""")

LIMITS = {"name": 120, "email": 254, "phone": 40, "company": 120, "role": 80, "url": 500, "status": 30,
          "notes": 4000, "source": 40, "next_action": 300}
TEXT_FIELDS = tuple(LIMITS)
STATUSES = ("new", "contacted", "replied", "interested", "meeting", "customer", "lost", "unsubscribed")
TAG_MAX, TAGS_MAX = 30, 20
SUMMARY_MAX = 1000
CSV_COLUMNS = ("id", "name", "email", "phone", "company", "role", "url", "tags", "status", "notes", "source",
               "next_action", "next_action_at", "last_contact_at", "created_at", "updated_at")
FORMULA_START = ("=", "+", "-", "@", "\t", "\r")
EMAIL_RE = re.compile(r"[^@\s<>()\[\],;:\"']{1,64}@[A-Za-z0-9](?:[A-Za-z0-9-]{0,62}[A-Za-z0-9])?"
                      r"(?:\.[A-Za-z0-9](?:[A-Za-z0-9-]{0,62}[A-Za-z0-9])?)+")

WORDS = {
    "need_who": {"en": "A contact needs at least a name or an e-mail.",
                 "es": "Un contacto necesita al menos un nombre o un correo.",
                 "ru": "Для контакта нужно хотя бы имя или e-mail."},
    "bad_email": {"en": "That e-mail address does not look right: {v}", "es": "Ese correo no parece válido: {v}",
                  "ru": "Адрес e-mail выглядит неверно: {v}"},
    "bad_url": {"en": "Only http(s) links can be saved.", "es": "Solo se pueden guardar enlaces http(s).",
                "ru": "Сохранять можно только ссылки http(s)."},
    "bad_status": {"en": "Status must be one of: {v}", "es": "El estado debe ser uno de: {v}",
                   "ru": "Статус должен быть одним из: {v}"},
    "no_contact": {"en": "No contact {v}.", "es": "No hay contacto {v}.", "ru": "Нет контакта {v}."},
}


class BadContact(ValueError):
    """Fields a contact cannot take; ``str(e)`` is the member-language words."""



def _text(v: Any, n: int) -> str:
    return " ".join(store.scrub(v).split())[:n].strip() if v is not None else ""


def normal_email(v: Any) -> str:
    s = str(v or "").strip().strip("<>").strip().lower()
    return s if s and EMAIL_RE.fullmatch(s) else ""


def _tags(v: Any) -> list[str]:
    items = v if isinstance(v, (list, tuple)) else re.split(r"[,;]", str(v or ""))
    out: list[str] = []
    for x in items:
        t_ = _text(x, TAG_MAX).lower()
        if t_ and t_ not in out:
            out.append(t_)
    return out[:TAGS_MAX]


def _when(v: Any) -> float | None:
    if v in (None, ""):
        return None
    n = _num(v)
    if n is not None:
        return n if n > 1e9 else None
    s = str(v).strip()
    try:
        x = dt.datetime.fromisoformat(s.replace("Z", "+00:00"))
    except ValueError:
        try:
            d = dt.date.fromisoformat(s)
            x = dt.datetime(d.year, d.month, d.day, 9, 0)
        except ValueError:
            return None
    if x.tzinfo is None:
        try:
            from zoneinfo import ZoneInfo
            x = x.replace(tzinfo=ZoneInfo(words.tz_name()))
        except Exception:
            x = x.replace(tzinfo=dt.timezone.utc)
    return x.timestamp()


def clean(fields: dict, *, lang: str | None = None) -> dict:
    """The fields a contact keeps, scrubbed and cut: only known keys, a valid e-mail, an http(s) url, a known status, tags as a list."""
    if not isinstance(fields, dict):
        raise BadContact(words.t(WORDS, "need_who", lang))
    out: dict[str, Any] = {}
    for k in TEXT_FIELDS:
        if k in fields and fields[k] not in (None, ""):
            out[k] = (store.scrub(fields[k]).strip()[:LIMITS[k]] if k == "notes"
                      else _text(fields[k], LIMITS[k]))
    if "email" in out:
        e = normal_email(out["email"])
        if not e:
            raise BadContact(words.t(WORDS, "bad_email", lang, v=out["email"][:80]))
        out["email"] = e
    if "url" in out and not re.match(r"^https?://[^\s]+$", out["url"], re.I):
        raise BadContact(words.t(WORDS, "bad_url", lang))
    if "status" in out:
        st = out["status"].lower()
        if st not in STATUSES:
            raise BadContact(words.t(WORDS, "bad_status", lang, v=", ".join(STATUSES)))
        out["status"] = st
    if "tags" in fields and fields["tags"] not in (None, ""):
        out["tags"] = _tags(fields["tags"])
    for k in ("next_action_at", "last_contact_at"):
        if k in fields and fields[k] not in (None, ""):
            ts = _when(fields[k])
            if ts is not None:
                out[k] = ts
    return {k: v for k, v in out.items() if v not in ("", None, [])}



def _row(r: dict | None) -> dict | None:
    if not r:
        return None
    r = dict(r)
    r["tags"] = db.jload(r.get("tags"), []) or []
    return r


def contact(contact_id: str) -> dict | None:
    return _row(db.q1("SELECT * FROM bot_contacts WHERE id=?", (str(contact_id or ""),)))


def by_email(email: str) -> dict | None:
    e = normal_email(email)
    if not e:
        return None
    return _row(db.q1("SELECT * FROM bot_contacts WHERE lower(email)=? ORDER BY created_at LIMIT 1", (e,)))


def lookup(ref: Any) -> dict | None:
    """A contact by id or by e-mail."""
    s = str(ref or "").strip()
    return contact(s) or by_email(s) if s else None


def _match(f: dict) -> dict | None:
    if f.get("email"):
        got = by_email(f["email"])
        if got:
            return got
    if f.get("name"):
        rows = db.q("SELECT * FROM bot_contacts WHERE lower(trim(name))=? AND lower(trim(company))=? "
                    "ORDER BY created_at", (f["name"].strip().lower(), (f.get("company") or "").strip().lower()))
        for r in rows:
            if not (f.get("email") and r.get("email") and r["email"].lower() != f["email"]):
                return _row(r)
    return None


def upsert(fields: dict, *, lang: str | None = None) -> dict:
    f = clean(fields, lang=lang)
    if not f.get("email") and not f.get("name"):
        raise BadContact(words.t(WORDS, "need_who", lang))
    now = db.now()
    with db._write_lock:
        old = _match(f)
        if old is None:
            cid = db.new_id("ct")
            row = {k: v for k, v in f.items() if k != "tags"}
            row.update(id=cid, tags=db.jdump(f.get("tags") or []), status=f.get("status") or "new",
                       source=f.get("source") or "", created_at=now, updated_at=now)
            db.insert("bot_contacts", row)
            got = contact(cid)
            got["_created"] = True
            return got
        upd: dict[str, Any] = {}
        for k, v in f.items():
            if k == "tags":
                merged = list(old.get("tags") or [])
                merged += [t_ for t_ in v if t_ not in merged]
                upd["tags"] = db.jdump(merged[:TAGS_MAX])
            elif k == "notes":
                cur = old.get("notes") or ""
                if v not in cur:
                    upd["notes"] = (cur + "\n" + v if cur else v)[-LIMITS["notes"]:]
            elif k == "source":
                if old.get("source") != "member" and (v == "member" or not old.get("source")):
                    upd["source"] = v
            elif old.get(k) != v:
                upd[k] = v
        if upd:
            upd["updated_at"] = now
            db.update("bot_contacts", "id", old["id"], upd)
        got = contact(old["id"])
        got["_created"] = False
        return got


def update(contact_id: str, fields: dict, *, lang: str | None = None) -> dict:
    """Set the given fields of one contact (tags replace, notes replace); ``source`` is never taken from `fields`."""
    old = contact(contact_id)
    if not old:
        raise BadContact(words.t(WORDS, "no_contact", lang, v=str(contact_id)[:40]))
    f = clean({k: v for k, v in (fields or {}).items() if k != "source"}, lang=lang)
    if f.get("email") and f["email"] != (old.get("email") or "").lower():
        other = by_email(f["email"])
        if other and other["id"] != old["id"]:
            raise BadContact(f"{f['email']} is already contact {other['id']}")
        f["source"] = "member" if member_typed(f["email"]) else "bot"
    if "tags" in f:
        f["tags"] = db.jdump(f["tags"])
    if f:
        f["updated_at"] = db.now()
        db.update("bot_contacts", "id", old["id"], f)
    return contact(old["id"])


def log(contact_id: str, kind: str, summary: str = "", ref: str = "", chat_id: str | None = None,
        task_id: str | None = None) -> dict:
    """One interaction of a contact; every kind but 'note' stamps last_contact_at."""
    c = contact(contact_id)
    if not c:
        raise BadContact(words.t(WORDS, "no_contact", None, v=str(contact_id)[:40]))
    kind = re.sub(r"[^a-z0-9_]+", "_", _text(kind, 30).lower()).strip("_") or "note"
    now = db.now()
    iid = db.insert("bot_interactions", {"contact_id": c["id"], "ts": now, "kind": kind,
                                         "summary": store.scrub(summary or "").strip()[:SUMMARY_MAX],
                                         "ref": _text(ref, 300), "chat_id": chat_id, "task_id": task_id})
    stamp = {"updated_at": now}
    if kind != "note":
        stamp["last_contact_at"] = now
    db.update("bot_contacts", "id", c["id"], stamp)
    return dict(db.q1("SELECT * FROM bot_interactions WHERE id=?", (iid,)) or {})


def interactions(contact_id: str, limit: int = 100) -> list[dict]:
    return db.q("SELECT * FROM bot_interactions WHERE contact_id=? ORDER BY ts DESC, id DESC LIMIT ?",
                (str(contact_id), int(limit)))


def _like(q: str) -> str:
    return "%" + q.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%"


def find(q: str, limit: int = 20) -> list[dict]:
    """Contacts whose name, e-mail, company, role, phone, notes or tags hold ``q`` (newest first)."""
    s = " ".join(str(q or "").split())[:100]
    if not s:
        return list_contacts(limit=limit)
    pat = _like(s.lower())
    rows = db.q("SELECT * FROM bot_contacts WHERE lower(name) LIKE ? ESCAPE '\\' OR lower(email) LIKE ? ESCAPE '\\' "
                "OR lower(company) LIKE ? ESCAPE '\\' OR lower(role) LIKE ? ESCAPE '\\' OR lower(phone) LIKE ? "
                "ESCAPE '\\' OR lower(notes) LIKE ? ESCAPE '\\' OR lower(tags) LIKE ? ESCAPE '\\' "
                "ORDER BY updated_at DESC LIMIT ?", (pat, pat, pat, pat, pat, pat, pat, int(limit)))
    return [_row(r) for r in rows]


def list_contacts(status: str | None = None, tag: str | None = None, limit: int = 200) -> list[dict]:
    sql, args = "SELECT * FROM bot_contacts", []
    if status:
        sql += " WHERE status=?"
        args.append(str(status).strip().lower())
    sql += " ORDER BY updated_at DESC"
    rows = [_row(r) for r in db.q(sql, args)]
    if tag:
        want = _text(tag, TAG_MAX).lower()
        rows = [r for r in rows if want in (r.get("tags") or [])]
    return rows[: max(1, int(limit))]


def _cell(v: Any) -> str:
    if v is None:
        return ""
    if isinstance(v, (list, tuple)):
        v = ", ".join(str(x) for x in v)
    s = str(v)
    return "'" + s if s.startswith(FORMULA_START) else s


def _iso(ts: Any) -> str:
    n = _num(ts)
    if not n:
        return ""
    return dt.datetime.fromtimestamp(n, dt.timezone.utc).strftime("%Y-%m-%d %H:%M UTC")


def csv() -> str:
    buf = io.StringIO()
    w = _csv.writer(buf, lineterminator="\r\n")
    w.writerow([_cell(c) for c in CSV_COLUMNS])
    for r in list_contacts(limit=100000):
        vals = []
        for c in CSV_COLUMNS:
            v = r.get(c)
            if c in ("next_action_at", "last_contact_at", "created_at", "updated_at"):
                v = _iso(v)
            vals.append(_cell(v))
        w.writerow(vals)
    return buf.getvalue()


def public(c: dict | None) -> dict | None:
    if not c:
        return None
    return {k: c.get(k) for k in CSV_COLUMNS}


def _line(c: dict) -> dict:
    return {k: c.get(k) for k in ("id", "name", "email", "company", "role", "status", "tags", "next_action")
            if c.get(k) not in (None, "", [])}


def member_typed(email: str) -> bool:
    e = normal_email(email)
    if not e:
        return False
    whole = re.compile(r"(?<![\w.+-])" + re.escape(e) + r"(?![\w-]|\.\w)")
    rows = db.q("SELECT text FROM bot_messages WHERE role='user' AND lower(text) LIKE ? ESCAPE '\\' "
                "ORDER BY id DESC LIMIT 50", (_like(e),))
    return any(whole.search((r.get("text") or "").lower()) for r in rows)



CONTACT_PROPS = {
    "name": {"type": "string"}, "email": {"type": "string"}, "phone": {"type": "string"},
    "company": {"type": "string"}, "role": {"type": "string"},
    "url": {"type": "string", "description": "where they were found (http/https)"},
    "tags": {"type": "array", "items": {"type": "string"}},
    "status": {"type": "string", "enum": list(STATUSES)}, "notes": {"type": "string"},
    "next_action": {"type": "string"}, "next_action_at": {"type": "string", "description": "a date or date-time"}}


def _fields(args: dict) -> dict:
    return {k: v for k, v in args.items() if k in CONTACT_PROPS}


@tool("crm_add", "Add a person to the CRM (or update them: the same e-mail is the same contact).", CONTACT_PROPS)
def _tool_add(ctx: Ctx, **args: Any) -> Any:
    f = _fields(args)
    key = ctx.idem("crm_add", f.get("email"), f.get("name"), f.get("company"))
    got = store.once_get(key)
    if got is not None:
        return got
    f["source"] = "member" if f.get("email") and member_typed(f["email"]) else "bot"
    try:
        c = upsert(f, lang=ctx.lang)
    except BadContact as e:
        return f"error: {e}"
    out = {"contact": _line(c), "created": bool(c.get("_created"))}
    store.once_put(key, out)
    return out


@tool("crm_update", "Change a contact's fields (id or e-mail).",
      {"id": {"type": "string", "description": "contact id (ct_…) or e-mail"}, **CONTACT_PROPS}, ("id",))
def _tool_update(ctx: Ctx, id: str = "", **args: Any) -> Any:
    c = lookup(id)
    if not c:
        return "error: " + words.t(WORDS, "no_contact", ctx.lang, v=str(id)[:60])
    f = _fields(args)
    key = ctx.idem("crm_update", c["id"], sorted((k, str(v)) for k, v in f.items()))
    got = store.once_get(key)
    if got is not None:
        return got
    try:
        c = update(c["id"], f, lang=ctx.lang)
    except BadContact as e:
        return f"error: {e}"
    out = {"contact": _line(c)}
    store.once_put(key, out)
    return out


@tool("crm_find", "Search the CRM (name, e-mail, company, notes, tags).", {"q": {"type": "string"}}, ("q",))
def _tool_find(ctx: Ctx, q: str = "") -> Any:
    return {"contacts": [_line(c) for c in find(q)]}


@tool("crm_list", "List CRM contacts, optionally by status or tag.",
      {"status": {"type": "string", "enum": list(STATUSES)}, "tag": {"type": "string"}})
def _tool_list(ctx: Ctx, status: str = "", tag: str = "") -> Any:
    rows = list_contacts(status=status or None, tag=tag or None, limit=50)
    return {"contacts": [_line(c) for c in rows], "count": len(rows)}


@tool("crm_log", "Record what happened with a contact (kind: email_sent, reply, call, meeting, note…).",
      {"contact": {"type": "string", "description": "contact id or e-mail"}, "kind": {"type": "string"},
       "summary": {"type": "string"}}, ("contact", "kind"))
def _tool_log(ctx: Ctx, contact: str = "", kind: str = "", summary: str = "") -> Any:
    c = lookup(contact)
    if not c:
        return "error: " + words.t(WORDS, "no_contact", ctx.lang, v=str(contact)[:60])
    key = ctx.idem("crm_log", c["id"], kind, summary)
    got = store.once_get(key)
    if got is not None:
        return got
    it = log(c["id"], kind, summary, chat_id=ctx.chat_id, task_id=ctx.task_id)
    out = {"logged": it.get("id"), "contact": c["id"], "kind": it.get("kind")}
    store.once_put(key, out)
    return out



router = APIRouter(route_class=NoStoreRoute, dependencies=[Depends(guard)])


@router.get("/api/bot/contacts.csv")
def http_csv() -> Response:
    return Response(csv(), media_type="text/csv; charset=utf-8",
                    headers={"Content-Disposition": 'attachment; filename="contacts.csv"',
                             "Cache-Control": "no-store", "X-Content-Type-Options": "nosniff"})


@router.get("/api/bot/contacts")
def http_contacts(q: str | None = None, status: str | None = None, tag: str | None = None) -> dict:
    rows = find(q, limit=200) if q else list_contacts(status=status, tag=tag)
    return {"contacts": [public(c) for c in rows]}


@router.get("/api/bot/contacts/{contact_id}")
def http_contact(contact_id: str) -> dict:
    c = contact(contact_id)
    if not c:
        raise HTTPException(404, "no such contact")
    return {"contact": public(c), "interactions": interactions(c["id"])}


def __getattr__(name: str) -> Any:
    if name == "list":
        return list_contacts
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
