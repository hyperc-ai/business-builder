from __future__ import annotations

import ipaddress
import logging
import math
import os
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from fastapi.encoders import jsonable_encoder
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from fastapi.routing import APIRoute
from starlette.exceptions import HTTPException as StarletteHTTPException

from .. import db
from . import store, words
from .tools import Ctx, tool

log = logging.getLogger("bizbuilder.bot.tasks")

OPEN = ("queued", "running", "waiting_user", "paced")
CLOSED = ("done", "failed", "cancelled")
FINISH_STATES = ("done", "follow_up", "waiting_user", "failed")
CREATORS = ("user", "bot", "schedule", "review")

FOLLOW_UP_MIN_S = 3600
FOLLOW_UP_MAX_S = 30 * 86400
FOLLOW_UPS_MAX = 24
CONTINUATIONS_MAX = 3
CONTINUE_IN_S = 3600
OPEN_MAX = 30
SUBTASKS_MAX = 5
ADMIT_GRACE_S = 30
RETRY_REFUSED_S = 300
REVIVE_MAX = 20
TITLE_MAX = 200
BRIEF_MAX = 8000
SUMMARY_MAX = 4000
LINE_MAX = 1000
NOTE_MAX = 2000

WORDS = {
    "deep_not_yet": {
        "en": "Deep work (long file and code jobs) is not available here — I'll do this as a normal task instead "
              "if you want.",
        "es": "El trabajo profundo (tareas largas con archivos y código) no está disponible aquí; si quieres, lo "
              "hago como una tarea normal.",
        "ru": "Глубокая работа (долгие задачи с файлами и кодом) здесь недоступна — могу сделать это обычной "
              "задачей.",
    },
    "deep_switch": {
        "en": "Deep work (long file and code jobs) runs when you switch this chat to Deep in its settings (⋯) — or "
              "I'll do this as a normal task now if you want.",
        "es": "El trabajo profundo (tareas largas con archivos y código) funciona si cambias este chat a Profundo en "
              "sus ajustes (⋯); o lo hago ahora como una tarea normal, si quieres.",
        "ru": "Глубокая работа (долгие задачи с файлами и кодом) включается, если переключить этот чат на «Глубокий» "
              "в его настройках (⋯), — или сделаю это сейчас обычной задачей.",
    },
    "paced_at": {
        "en": "“{title}” waits for your plan's next free request — I'll start it {when}.",
        "es": "«{title}» espera la próxima solicitud libre de tu plan; la empiezo {when}.",
        "ru": "«{title}» ждёт следующего свободного запроса по тарифу — начну {when}.",
    },
    "paced_later": {
        "en": "“{title}” waits for your plan's next free request — I'll start it as soon as one is free.",
        "es": "«{title}» espera la próxima solicitud libre de tu plan; la empiezo en cuanto haya una.",
        "ru": "«{title}» ждёт следующего свободного запроса по тарифу — начну, как только он появится.",
    },
    "done_line": {
        "en": "Done — {title}: {summary}",
        "es": "Listo — {title}: {summary}",
        "ru": "Готово — {title}: {summary}",
    },
    "failed_line": {
        "en": "Couldn't finish “{title}”: {summary}",
        "es": "No pude terminar «{title}»: {summary}",
        "ru": "Не удалось закончить «{title}»: {summary}",
    },
    "waiting_line": {
        "en": "“{title}” needs you: {summary}",
        "es": "«{title}» te necesita: {summary}",
        "ru": "«{title}» ждёт вас: {summary}",
    },
    "gave_up": {
        "en": "stopped after {n} runs without finishing — tell me if I should try another way.",
        "es": "lo dejé tras {n} intentos sin terminar; dime si lo intento de otra forma.",
        "ru": "остановилась после {n} попыток — скажите, если попробовать иначе.",
    },
    "follow_ups_out": {
        "en": "stopped after {n} follow-ups — ask me again if it is still needed.",
        "es": "lo dejé tras {n} seguimientos; pídemelo de nuevo si aún hace falta.",
        "ru": "остановилась после {n} повторных проверок — попросите снова, если ещё нужно.",
    },
    "no_summary": {"en": "no details.", "es": "sin detalles.", "ru": "без подробностей."},
    "too_many_open": {
        "en": "There are already {n} open tasks — finish or cancel some first.",
        "es": "Ya hay {n} tareas abiertas; termina o cancela algunas primero.",
        "ru": "Уже открыто {n} задач — сначала завершите или отмените часть.",
    },
    "too_many_sub": {
        "en": "This task already started {n} tasks — do the rest inside this one.",
        "es": "Esta tarea ya inició {n} tareas; haz el resto dentro de esta.",
        "ru": "Эта задача уже запустила {n} задач — остальное делайте внутри неё.",
    },
    "upgrade_title": {"en": "More room on a bigger plan", "es": "Más capacidad con un plan mayor",
                      "ru": "Больше возможностей на старшем тарифе"},
    "upgrade_button": {"en": "See plans", "es": "Ver planes", "ru": "Тарифы"},
    "note_member": {"en": "(the member wrote)", "es": "(the member wrote)", "ru": "(the member wrote)"},
    "note_system": {"en": "(system note — not the member's words)", "es": "(system note — not the member's words)",
                    "ru": "(system note — not the member's words)"},
    "edge_refused": {
        "en": "Open HyperC Bot from your own page to change this.",
        "es": "Abre HyperC Bot desde tu propia página para cambiar esto.",
        "ru": "Откройте HyperC Bot со своей страницы, чтобы изменить это.",
    },
}



def _num(v: Any) -> float | None:
    if isinstance(v, bool) or v is None:
        return None
    try:
        f = float(v)
    except (TypeError, ValueError):
        return None
    return f if math.isfinite(f) else None


def _field(obj: Any, name: str, default: Any = None) -> Any:
    """A field of pace's Admit, whether it is a dataclass, a namedtuple or a plain dict."""
    if isinstance(obj, dict):
        return obj.get(name, default)
    return getattr(obj, name, default)


def _truthy(v: Any) -> bool:
    if isinstance(v, str):
        return v.strip().lower() in ("1", "true", "yes", "on", "y")
    return bool(v)


def _clip(s: Any, n: int) -> str:
    s = store.scrub(s).strip()
    return s if len(s) <= n else s[: n - 1].rstrip() + "…"


def _pace() -> Any:
    """pace.py when it is there (another module of this product); None lets work run unpaced rather than stop."""
    try:
        from . import pace
        return pace
    except Exception:
        return None


def take(request_id: str, *, kind: str = "task", now: float | None = None) -> tuple[bool, float | None, str, bool]:
    """One request for ``request_id`` → (ok, resume_at, pace's words, counted)."""
    p = _pace()
    fn = getattr(p, "take_request", None) if p is not None else None
    if fn is None:
        return True, None, "", False
    try:
        a = fn(request_id, kind=kind, now=now)
    except Exception as e:
        log.warning("pace.take_request failed for %s: %s", request_id, e)
        return True, None, "", False
    ok = bool(_field(a, "ok", True))
    return ok, _num(_field(a, "resume_at")), str(_field(a, "words", "") or ""), ok


def recommend(chat_id: str) -> dict | None:
    p = _pace()
    fn = getattr(p, "recommend", None) if p is not None else None
    if fn is None:
        return None
    try:
        rec = fn(chat_id)
    except Exception as e:
        log.warning("pace.recommend failed: %s", e)
        return None
    return rec if isinstance(rec, dict) and rec else None


def upgrade_card(chat_id: str, rec: dict | None = None, *, task_id: str | None = None,
                 lang: str | None = None) -> dict | None:
    rec = rec if rec is not None else recommend(chat_id)
    if not rec:
        return None
    url = str(rec.get("url") or "").strip()
    if not url.startswith("https://"):
        url = ""
    nxt = rec.get("next") if isinstance(rec.get("next"), dict) else {}
    card = {"type": "upgrade", "state": "open", "title": words.t(WORDS, "upgrade_title", lang),
            "body": _clip(rec.get("words") or "", 400), "url": url,
            "plan": str(rec.get("plan") or nxt.get("code") or ""),
            "options": [{"id": "open", "label": words.t(WORDS, "upgrade_button", lang)}] if url else []}
    try:
        return store.add_message(chat_id, "card", card["title"], author="bot", card=card, task_id=task_id,
                                 meta={"upgrade": True})
    except Exception as e:
        log.warning("upgrade card not posted: %s", e)
        return None


def _rid(tk: dict) -> str | None:
    meta = tk.get("meta") or {}
    if meta.get("no_request"):
        return None
    rid = meta.get("request_id")
    if rid:
        return str(rid)
    return tk["id"] if tk.get("created_by") == "user" else None


def _kind_of(tk: dict) -> str:
    return "job" if tk.get("job_id") else "task"


def _chat_for(chat_id: str | None) -> str:
    c = store.chat(chat_id) if chat_id else None
    if c and c.get("status") == "active":
        return c["id"]
    return store.main_chat()["id"]


def _post(chat_id: str, text: str, task_id: str, **meta: Any) -> dict | None:
    try:
        return store.add_message(chat_id, "bot", text, author="bot", task_id=task_id, meta={"task": True, **meta})
    except Exception as e:
        log.warning("task line not posted for %s: %s", task_id, e)
        return None


def _append_log(task_id: str, note: str, who: str = "system") -> dict | None:
    note = _clip(note, NOTE_MAX)
    if not note:
        return store.task(task_id)
    member = who == "member"
    prefix = words.t(WORDS, "note_member" if member else "note_system", "en")
    with db._write_lock:
        tk = store.task(task_id)
        if not tk:
            return None
        entries = list(tk.get("log") or [])
        entries.append({"ts": db.now(), "step": "note", "tool": "member_note" if member else "system_note",
                        "args": "", "result": f"{prefix} {note}", "note": "member" if member else "system"})
        return store.update_task(task_id, log=entries)


def open_count() -> int:
    marks = ",".join("?" * len(OPEN))
    r = db.q1(f"SELECT count(*) AS n FROM bot_tasks WHERE status IN ({marks})", OPEN)
    return int((r or {}).get("n") or 0)



def start(chat_id: str | None, title: str, brief: str = "", *, created_by: str = "user", job_id: str | None = None,
          request_id: str | None = None, count: bool | None = None, meta: dict | None = None,
          now: float | None = None) -> dict:
    """A new task in ``chat_id`` (the main chat when that chat is gone or archived)."""
    now = float(now if now is not None else db.now())
    title = _clip(title, TITLE_MAX)
    if not title:
        raise ValueError("a task needs a title")
    brief = store.scrub(brief or "")[:BRIEF_MAX]
    created_by = created_by if created_by in CREATORS else "bot"
    cid = _chat_for(chat_id)
    if count is None:
        count = created_by == "user" or (created_by in ("schedule", "bot") and bool(request_id))
    if created_by == "review":
        count = False
    m = dict(meta or {})
    if not count:
        m["no_request"] = True
        return store.new_task(cid, title, brief, created_by=created_by, job_id=job_id, meta=m)
    if request_id:
        m["request_id"] = str(request_id)[:200]
    tk = store.new_task(cid, title, brief, created_by=created_by, job_id=job_id, meta=m, status="paced",
                        resume_at=now + ADMIT_GRACE_S)
    rid = _rid(tk) or tk["id"]
    if "request_id" not in m:
        m["request_id"] = rid
    ok, resume_at, _why, counted = take(rid, kind=_kind_of(tk), now=now)
    if ok:
        store.claim_task(tk["id"], ("paced",), "queued", resume_at=None, counted=1 if counted else 0,
                         meta=db.jdump(m))
        return store.task(tk["id"])
    at = resume_at if resume_at and resume_at > now else now + RETRY_REFUSED_S
    store.claim_task(tk["id"], ("paced",), "paced", resume_at=at, meta=db.jdump({**m, "paced_at": now}))
    lang = words.current_lang()
    line = (words.t(WORDS, "paced_at", lang, title=title, when=words.when(at, lang, now=now)) if resume_at
            else words.t(WORDS, "paced_later", lang, title=title))
    _post(cid, line, tk["id"], paced=True)
    upgrade_card(cid, task_id=tk["id"], lang=lang)
    return store.task(tk["id"])


def _revive(now: float) -> None:
    """Paced tasks whose time came: take the request they still owe (once — a counted task never asks again), then back to the queue; still refused → a new resume time, without a second chat line."""
    rows = db.q("SELECT id FROM bot_tasks WHERE status='paced' AND (resume_at IS NULL OR resume_at<=?) "
                "ORDER BY COALESCE(resume_at, 0), created_at LIMIT ?", (now, REVIVE_MAX))
    for r in rows:
        try:
            tk = store.task(r["id"])
            if not tk or tk["status"] != "paced":
                continue
            rid = _rid(tk)
            counted = int(tk.get("counted") or 0)
            if rid and not counted:
                ok, resume_at, _why, took = take(rid, kind=_kind_of(tk), now=now)
                if not ok:
                    at = resume_at if resume_at and resume_at > now else now + RETRY_REFUSED_S
                    store.claim_task(tk["id"], ("paced",), "paced", resume_at=at)
                    continue
                counted = 1 if took else 0
            store.claim_task(tk["id"], ("paced",), "queued", resume_at=None, counted=counted)
        except Exception as e:
            log.warning("paced task %s not revived: %s", r.get("id"), e)


def next_runnable(limit: int = 2, now: float | None = None) -> list[str]:
    """Ids of queued tasks the loop may start now (resume_at empty or passed), oldest first — after moving paced tasks whose time came back to the queue."""
    now = float(now if now is not None else db.now())
    try:
        limit = max(0, min(int(limit), 50))
    except (TypeError, ValueError):
        limit = 2
    _revive(now)
    if not limit:
        return []
    rows = db.q("SELECT id FROM bot_tasks WHERE status='queued' AND (resume_at IS NULL OR resume_at<=?) "
                "AND COALESCE(kind, 'task')='task' ORDER BY created_at, id LIMIT ?", (now, limit))
    return [r["id"] for r in rows]


def resume(task_id: str, note: str = "", *, who: str = "system", now: float | None = None) -> dict | None:
    now = float(now if now is not None else db.now())
    tk = store.task(task_id)
    if not tk or tk["status"] not in ("waiting_user", "paced"):
        return tk
    if note:
        tk = _append_log(task_id, note, who) or tk
    fields: dict[str, Any] = {"resume_at": None}
    if tk["status"] == "paced":
        rid = _rid(tk)
        if rid and not int(tk.get("counted") or 0):
            ok, resume_at, _why, took = take(rid, kind=_kind_of(tk), now=now)
            if not ok:
                at = resume_at if resume_at and resume_at > now else now + RETRY_REFUSED_S
                store.claim_task(task_id, ("paced",), "paced", resume_at=at)
                return store.task(task_id)
            fields["counted"] = 1 if took else 0
    if store.claim_task(task_id, ("waiting_user", "paced"), "queued", **fields):
        store.wake()
    return store.task(task_id)


def on_member_message(chat_id: str, msgs: list[dict]) -> list[str]:
    """The member wrote in ``chat_id``: every task of that chat waiting for them goes back to the queue with their words in its log."""
    texts = [str(m.get("text") or "").strip() for m in msgs or [] if isinstance(m, dict) and m.get("role") == "user"]
    texts = [t_ for t_ in texts if t_]
    if not texts or not chat_id:
        return []
    note = "\n".join(texts)
    out = []
    for tk in store.tasks(chat_id, status=("waiting_user",), limit=20):
        got = resume(tk["id"], note, who="member")
        if got and got.get("status") == "queued":
            out.append(tk["id"])
    return out


def finish(task_id: str, status: str, summary: str = "", follow_up_in: Any = None, why: str = "", *,
           post: bool = True, now: float | None = None) -> dict | None:
    if status not in FINISH_STATES:
        raise ValueError(f"status must be one of {', '.join(FINISH_STATES)}")
    now = float(now if now is not None else db.now())
    tk = store.task(task_id)
    if not tk or tk["status"] in CLOSED:
        return tk
    lang = words.current_lang()
    summary = _clip(summary, SUMMARY_MAX)
    why = _clip(why, 300)
    meta = dict(tk.get("meta") or {})
    if status in ("done", "failed"):
        won = store.claim_task(task_id, OPEN, status, result=summary, finished_at=now, resume_at=None)
        if won and post:
            key = "done_line" if status == "done" else "failed_line"
            body = _clip(summary or words.t(WORDS, "no_summary", lang), LINE_MAX)
            _post(tk["chat_id"], words.t(WORDS, key, lang, title=tk["title"], summary=body), task_id,
                  result=status, task_result=True)
        return store.task(task_id)
    if status == "follow_up":
        n = int(meta.get("follow_ups") or 0)
        if n >= FOLLOW_UPS_MAX:
            return finish(task_id, "failed", words.t(WORDS, "follow_ups_out", lang, n=n), post=post, now=now)
        delay = _num(follow_up_in)
        if delay is None and isinstance(follow_up_in, str):
            delay = _parse_span(follow_up_in)
        delay = min(max(delay or FOLLOW_UP_MIN_S, FOLLOW_UP_MIN_S), FOLLOW_UP_MAX_S)
        at = now + delay
        meta.update(follow_ups=n + 1, last_summary=summary[:1000], follow_up_why=why)
        store.claim_task(task_id, OPEN, "queued", resume_at=at, follow_up_at=at,
                         result=(f"{summary}\n(follow-up: {why})" if why else summary)[:SUMMARY_MAX],
                         meta=db.jdump(meta))
        return store.task(task_id)
    if tk["status"] == "waiting_user":
        return tk
    meta.update(waiting=summary[:1000], waiting_since=now)
    won = store.claim_task(task_id, OPEN, "waiting_user", resume_at=None, meta=db.jdump(meta),
                           **({"result": summary} if summary else {}))
    if won and post and summary:
        _post(tk["chat_id"], words.t(WORDS, "waiting_line", lang, title=tk["title"],
                                     summary=_clip(summary, LINE_MAX)), task_id, waiting=True)
    return store.task(task_id)


def _parse_span(s: str) -> float | None:
    try:
        from ..scheduler_scripts import parse_every
        m = parse_every(s)
    except Exception:
        return None
    return m * 60 if m and math.isfinite(m) and m > 0 else None


def continue_later(task_id: str, *, now: float | None = None) -> dict | None:
    now = float(now if now is not None else db.now())
    tk = store.task(task_id)
    if not tk or tk["status"] in CLOSED:
        return tk
    meta = dict(tk.get("meta") or {})
    n = int(meta.get("continuations") or 0)
    if n >= CONTINUATIONS_MAX:
        return finish(task_id, "failed", words.t(WORDS, "gave_up", None, n=n + 1), now=now)
    meta["continuations"] = n + 1
    at = now + CONTINUE_IN_S
    store.claim_task(task_id, OPEN, "queued", resume_at=at, follow_up_at=at, meta=db.jdump(meta))
    return store.task(task_id)


def hold(task_id: str, resume_at: float | None, why: str = "", *, now: float | None = None) -> dict | None:
    now = float(now if now is not None else db.now())
    at = resume_at if resume_at and resume_at > now else now + RETRY_REFUSED_S
    tk = store.task(task_id)
    if not tk or tk["status"] in CLOSED:
        return tk
    meta = {**(tk.get("meta") or {}), "held_why": _clip(why, 200), "held_at": now}
    store.claim_task(task_id, ("queued", "running"), "paced", resume_at=at, meta=db.jdump(meta))
    return store.task(task_id)


def cancel(task_id: str, *, now: float | None = None) -> bool:
    """Any open task → cancelled (the member's Cancel, the bot's cancel_task)."""
    now = float(now if now is not None else db.now())
    return store.claim_task(task_id, OPEN, "cancelled", finished_at=now, resume_at=None)


def lines(chat_id: str | None = None, n: int = 5, lang: str | None = None) -> list[str]:
    out = []
    for tk in store.tasks(chat_id, status=OPEN, limit=n):
        extra = ""
        if tk.get("resume_at"):
            extra = f" (from {words.when(tk['resume_at'], lang)})"
        out.append(f"{tk['id']} [{tk['status']}] {tk['title']}{extra}")
    return out



def _deep_refusal(ctx: Ctx) -> str:
    try:
        from . import codex
        if codex.engine_of(store.chat(ctx.chat_id)) == "codex":
            return ""
        ok = bool(codex.available()[0])
    except Exception:
        ok = False
    return words.t(WORDS, "deep_switch" if ok else "deep_not_yet", ctx.lang)


@tool("start_task",
      "Start a background task (a request on the member's plan) for work that needs many steps: research, lead "
      "lists, outreach. Give a short title and a brief with everything the task needs to know. The result comes "
      "back to this chat by itself.",
      {"title": {"type": "string", "description": "a few words"},
       "brief": {"type": "string", "description": "the goal, the inputs and what done looks like"},
       "deep": {"type": "boolean", "description": "long file/code work in the Codex harness — only in a chat the "
                "member switched to Deep (there every task is deep already)"}},
      ("title",))
def _tool_start(ctx: Ctx, title: str = "", brief: str = "", deep: Any = False) -> Any:
    if _truthy(deep):
        refused = _deep_refusal(ctx)
        if refused:
            return refused
    key = ctx.idem("start_task", title, brief)
    got = store.once_get(key)
    if got is not None:
        return got
    n_open = open_count()
    if n_open >= OPEN_MAX:
        return "error: " + words.t(WORDS, "too_many_open", ctx.lang, n=n_open)
    meta: dict[str, Any] = {}
    if ctx.mode == "task" and ctx.task_id:
        parent = store.task(ctx.task_id)
        pmeta = dict((parent or {}).get("meta") or {})
        kids = list(pmeta.get("children") or [])
        if len(kids) >= SUBTASKS_MAX:
            return "error: " + words.t(WORDS, "too_many_sub", ctx.lang, n=len(kids))
        rid = _rid(parent) if parent else None
        meta["parent"] = ctx.task_id
        tk = start(ctx.chat_id, title, brief, created_by="bot", request_id=rid, count=bool(rid), meta=meta)
        if parent:
            pmeta["children"] = kids + [tk["id"]]
            store.update_task(ctx.task_id, meta=pmeta)
    elif ctx.extra.get("free_turn") and not ctx.extra.get("chat_request"):
        tk = start(ctx.chat_id, title, brief, created_by="bot", count=False)
    else:
        rid = None
        turn_rid = ctx.extra.get("chat_request") or ctx.turn_id
        if turn_rid and not ctx.extra.get("task_request_shared"):
            rid = str(turn_rid)
            ctx.extra["task_request_shared"] = True
        tk = start(ctx.chat_id, title, brief, created_by="user" if ctx.user_turn else "bot", request_id=rid,
                   count=True, meta=meta)
    out: dict[str, Any] = {"task_id": tk["id"], "status": tk["status"], "title": tk["title"]}
    if tk["status"] == "paced":
        out["resume_at"] = tk.get("resume_at")
        out["note"] = "out of requests: the member was already told in the chat — do not repeat it at length"
    else:
        out["note"] = "started in the background; the result comes back to the chat by itself"
    store.once_put(key, out)
    return out


@tool("task_status", "The bot's tasks: one task by id, or the open and recent ones.",
      {"id": {"type": "string", "description": "a task id (bt_…); empty for the list"}})
def _tool_status(ctx: Ctx, id: str = "") -> Any:
    if id:
        tk = store.task(str(id).strip())
        if not tk:
            return f"error: no task {id!r}"
        meta = tk.get("meta") or {}
        return {"id": tk["id"], "title": tk["title"], "status": tk["status"], "result": _clip(tk.get("result"), 1500),
                "resume_at": words.when(tk.get("resume_at"), ctx.lang) if tk.get("resume_at") else None,
                "follow_ups": int(meta.get("follow_ups") or 0), "continuations": int(meta.get("continuations") or 0),
                "created_by": tk.get("created_by"), "job_id": tk.get("job_id")}
    c = store.chat(ctx.chat_id)
    scope = None if (c or {}).get("kind") == "main" else ctx.chat_id
    open_ = [store.public_task(t_) for t_ in store.tasks(scope, status=OPEN, limit=10)]
    recent = [store.public_task(t_) for t_ in store.tasks(scope, status=CLOSED, limit=5)]
    keep = ("id", "title", "status", "resume_at", "result")
    return {"open": [{k: t_.get(k) for k in keep} for t_ in open_],
            "recent": [{k: (_clip(t_.get(k), 300) if k == "result" else t_.get(k)) for k in keep} for t_ in recent]}


@tool("finish_task",
      "End this task run. status: done (goal met; summary = the result for the member), follow_up (come back "
      "later: follow_up_in seconds, at least 3600), waiting_user (you need the member: summary = what you need), "
      "failed (summary = why).",
      {"status": {"type": "string", "enum": list(FINISH_STATES)},
       "summary": {"type": "string"},
       "follow_up_in": {"type": "number", "description": "seconds until the follow-up (≥ 3600)"},
       "why": {"type": "string", "description": "why a follow-up is needed"}},
      ("status", "summary"), modes=("task",))
def _tool_finish(ctx: Ctx, status: str = "", summary: str = "", follow_up_in: Any = None, why: str = "") -> Any:
    if not ctx.task_id:
        return "error: finish_task works only inside a task run"
    status = str(status or "").strip().lower()
    if status not in FINISH_STATES:
        return f"error: status must be one of {', '.join(FINISH_STATES)}"
    key = ctx.idem("finish_task", status, summary)
    got = store.once_get(key)
    if got is not None:
        ctx.extra["finished"] = True
        return got
    tk = finish(ctx.task_id, status, summary, follow_up_in, why)
    ctx.extra["finished"] = True
    out = {"task_id": ctx.task_id, "status": (tk or {}).get("status"), "resume_at": (tk or {}).get("resume_at")}
    store.once_put(key, out)
    return out


@tool("cancel_task", "Cancel an open task (one of this chat's, or one this task started).",
      {"id": {"type": "string"}}, ("id",))
def _tool_cancel(ctx: Ctx, id: str = "") -> Any:
    tk = store.task(str(id or "").strip())
    if not tk:
        return f"error: no task {id!r}"
    if ctx.mode == "task":
        allowed = tk.get("meta", {}).get("parent") == ctx.task_id
    else:
        c = store.chat(ctx.chat_id)
        allowed = (c or {}).get("kind") == "main" or tk["chat_id"] == ctx.chat_id
    if not allowed:
        return "error: that task is not this chat's to cancel"
    if tk["status"] in CLOSED:
        return {"task_id": tk["id"], "status": tk["status"], "cancelled": False}
    return {"task_id": tk["id"], "cancelled": cancel(tk["id"]), "status": (store.task(tk["id"]) or {}).get("status")}



class NoStoreRoute(APIRoute):
    """Every answer of a bot route carries ``Cache-Control: no-store`` — refusals and validation errors too."""

    def get_route_handler(self):
        inner = super().get_route_handler()

        async def handler(request: Request) -> Response:
            try:
                response = await inner(request)
            except StarletteHTTPException as e:
                headers = {**(getattr(e, "headers", None) or {}), "Cache-Control": "no-store"}
                raise HTTPException(e.status_code, e.detail, headers=headers) from e
            except RequestValidationError as e:
                return JSONResponse({"detail": jsonable_encoder(e.errors())}, status_code=422,
                                    headers={"Cache-Control": "no-store"})
            response.headers["Cache-Control"] = "no-store"
            return response

        return handler


FORWARD_HEADERS = ("x-forwarded-for", "forwarded", "x-real-ip")


def _norm(host: str) -> str:
    h = (host or "").strip()
    if h.lower().startswith("::ffff:"):
        h = h[7:]
    try:
        return str(ipaddress.ip_address(h))
    except ValueError:
        return h


def edge_ok(request: Request) -> bool:
    from .. import config
    try:
        if not config.GATEWAY_STATE.exists():
            return True
    except OSError:
        return False
    if any(request.headers.get(h) for h in FORWARD_HEADERS):
        return False
    raw = os.environ.get("HCB_EDGE_PEERS", "").strip()
    peers = tuple(p.strip() for p in raw.split(",") if p.strip()) if raw else tuple(config.UGS_GATEWAY_PEERS)
    client = request.scope.get("client")
    host = _norm(client[0]) if client else ""
    return bool(host) and host in {_norm(p) for p in peers}


def guard(request: Request, response: Response) -> None:
    response.headers["Cache-Control"] = "no-store"
    try:
        from .api import guard as core_guard
    except Exception:
        core_guard = None
    if core_guard is not None:
        core_guard(request, response)
        return
    from .. import app_access
    app_access._member_only(request)
    if request.method not in ("GET", "HEAD", "OPTIONS") and not edge_ok(request):
        raise HTTPException(403, words.t(WORDS, "edge_refused"))
    store.note_present(request)


router = APIRouter(route_class=NoStoreRoute, dependencies=[Depends(guard)])


@router.get("/api/bot/tasks")
def http_tasks(chat: str | None = None, status: str | None = None, limit: int = 50) -> dict:
    st = tuple(s for s in (status or "").split(",") if s in OPEN + CLOSED) or None
    try:
        limit = max(1, min(int(limit), 200))
    except (TypeError, ValueError):
        limit = 50
    return {"tasks": [store.public_task(t_) for t_ in store.tasks(chat or None, status=st, limit=limit)]}


@router.post("/api/bot/tasks/{task_id}/cancel")
def http_cancel(task_id: str) -> dict:
    tk = store.task(task_id)
    if not tk:
        raise HTTPException(404, "no such task")
    done = cancel(task_id)
    return {"task": store.public_task(store.task(task_id)), "cancelled": done}
