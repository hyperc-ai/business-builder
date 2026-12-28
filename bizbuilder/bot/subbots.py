from __future__ import annotations

import logging
from typing import Any, Callable

from .. import db
from . import store, words
from .tools import Ctx, tool

log = logging.getLogger("bizbuilder.bot.subbots")

MAX_ACTIVE = 8
HOPS_MAX = 3
PEER_PER_HOUR = 20
NAME_MAX = 40
PURPOSE_MAX = 300
INSTRUCTIONS_MAX = 4000
TEXT_MAX = 4000
NOTE_EVERY_S = 600
FALLBACK_HOPS_S = 900
RESERVED = ("main", "all", "me", "member", "system")

WORDS = {
    "name_needed": {"en": "A sub-bot needs a name.", "es": "Un sub-bot necesita un nombre.",
                    "ru": "Нужно имя для под-бота."},
    "name_reserved": {"en": "“{name}” is reserved — pick another name.", "es": "«{name}» está reservado; elige otro.",
                      "ru": "Имя «{name}» занято системой — выберите другое."},
    "name_taken": {"en": "There is already a bot named “{name}”.", "es": "Ya hay un bot llamado «{name}».",
                   "ru": "Бот с именем «{name}» уже есть."},
    "too_many": {
        "en": "You already have {n} sub-bots — archive one to make another.",
        "es": "Ya tienes {n} sub-bots; archiva uno para crear otro.",
        "ru": "У вас уже {n} под-ботов — заархивируйте один, чтобы создать новый.",
    },
    "no_bot": {"en": "No bot named “{name}”.", "es": "No hay ningún bot llamado «{name}».",
               "ru": "Нет бота с именем «{name}»."},
    "self": {"en": "That is this chat — answer here instead.", "es": "Es este mismo chat; responde aquí.",
             "ru": "Это этот же чат — ответьте здесь."},
    "hops": {
        "en": "Stopped a back-and-forth between bots after {n} hops — tell me if they should keep talking.",
        "es": "Detuve un ida y vuelta entre bots tras {n} saltos; dime si deben seguir.",
        "ru": "Остановил переписку ботов после {n} шагов — скажите, если им продолжать.",
    },
    "rate": {
        "en": "Bots sent {n} messages to each other within an hour — paused that until later.",
        "es": "Los bots se enviaron {n} mensajes en una hora; lo pausé hasta más tarde.",
        "ru": "Боты отправили друг другу {n} сообщений за час — поставил на паузу.",
    },
    "empty": {"en": "Nothing to send.", "es": "Nada que enviar.", "ru": "Нечего отправлять."},
    "archive_main": {"en": "The main chat cannot be archived — only sub-bots.",
                     "es": "El chat principal no se puede archivar, solo los sub-bots.",
                     "ru": "Основной чат нельзя заархивировать — только под-ботов."},
    "archive_ask": {"en": "Only the member's own request in this chat archives a sub-bot.",
                    "es": "Solo una petición del propio miembro en este chat archiva un sub-bot.",
                    "ru": "Под-бот архивируется только по просьбе самого пользователя в этом чате."},
}


class Refused(ValueError):
    """A sub-bot action the limits refuse; ``str(e)`` is the member-language words."""

    def __init__(self, text: str, code: str = ""):
        super().__init__(text)
        self.code = code


def _clean_name(name: Any) -> str:
    return " ".join(store.scrub(name or "").split())[:NAME_MAX].strip()


def active_subs() -> list[dict]:
    return [c for c in store.chats() if c.get("kind") == "sub" and c.get("status") == "active"]


def create(name: str, purpose: str = "", instructions: str = "", parent_id: str | None = None, *,
           lang: str | None = None) -> dict:
    """A new sub-bot chat."""
    nm = _clean_name(name)
    if not nm:
        raise Refused(words.t(WORDS, "name_needed", lang), "name")
    if nm.lower() in RESERVED or nm.lower() == words.t(words.WORDS, "bot_name", "en").lower():
        raise Refused(words.t(WORDS, "name_reserved", lang, name=nm), "name")
    parent = store.chat(parent_id) if parent_id else None
    with db._write_lock:
        subs = active_subs()
        if len(subs) >= MAX_ACTIVE:
            raise Refused(words.t(WORDS, "too_many", lang, n=MAX_ACTIVE), "limit")
        if any((c.get("name") or "").strip().lower() == nm.lower() for c in store.chats()):
            raise Refused(words.t(WORDS, "name_taken", lang, name=nm), "name")
        return store.create_chat(nm, kind="sub", purpose=store.scrub(purpose or "")[:PURPOSE_MAX],
                                 persona=store.scrub(instructions or "")[:INSTRUCTIONS_MAX],
                                 parent_id=parent["id"] if parent else None)


def resolve(bot: Any) -> dict | None:
    """An active chat by id, by name (case-insensitive) or 'main'."""
    key = " ".join(str(bot or "").split())
    if not key:
        return None
    if key.lower() == "main":
        return store.main_chat()
    c = store.chat(key)
    if c and c.get("status") == "active":
        return c
    for c in store.chats():
        if (c.get("name") or "").strip().lower() == key.lower():
            return c
    return None


def _count_peer(*, author: str | None = None, chat_id: str | None = None, since: float) -> int:
    if author is not None:
        r = db.q1("SELECT count(*) AS n FROM bot_messages WHERE role='peer' AND author=? AND created_at>?",
                  (author, since))
    else:
        r = db.q1("SELECT count(*) AS n FROM bot_messages WHERE role='peer' AND chat_id=? AND created_at>?",
                  (chat_id, since))
    return int((r or {}).get("n") or 0)


def note(chat_id: str, text: str, code: str) -> dict | None:
    since = db.now() - NOTE_EVERY_S
    rows = db.q("SELECT meta FROM bot_messages WHERE chat_id=? AND role='system' AND created_at>? ORDER BY id DESC "
                "LIMIT 20", (chat_id, since))
    if any((db.jload(r.get("meta"), {}) or {}).get("peer_limit") == code for r in rows):
        return None
    try:
        return store.add_message(chat_id, "system", text, author="system", status="seen",
                                 meta={"peer_limit": code})
    except Exception as e:
        log.warning("peer limit note not posted: %s", e)
        return None


def send(from_chat_id: str, target: dict, text: str, *, hops: int, reply_to: int | None = None,
         lang: str | None = None, now: float | None = None, request: str | None = None,
         take: Callable[[], str] | None = None) -> dict:
    """Post one peer message ``from_chat_id`` → ``target`` with ``hops``; ``Refused`` past HOPS_MAX hops or PEER_PER_HOUR an hour (sent by the sender, or received by the target)."""
    now = float(now if now is not None else db.now())
    body = store.scrub(text or "").strip()[:TEXT_MAX]
    if not body:
        raise Refused(words.t(WORDS, "empty", lang), "empty")
    if target["id"] == from_chat_id:
        raise Refused(words.t(WORDS, "self", lang), "self")
    if hops > HOPS_MAX:
        raise Refused(words.t(WORDS, "hops", lang, n=HOPS_MAX), "hops")
    since = now - 3600
    if (_count_peer(author=from_chat_id, since=since) >= PEER_PER_HOUR
            or _count_peer(chat_id=target["id"], since=since) >= PEER_PER_HOUR):
        raise Refused(words.t(WORDS, "rate", lang, n=PEER_PER_HOUR), "rate")
    if take is not None:
        request = take() or request
    sender = store.chat(from_chat_id) or {}
    meta: dict[str, Any] = {"hops": int(hops), "from_chat": from_chat_id, "from_name": sender.get("name") or ""}
    if reply_to is not None:
        meta["reply_to"] = int(reply_to)
    rid = " ".join(str(request or "").split())[:200]
    if rid:
        meta["request"] = rid
    return store.add_message(target["id"], "peer", body, author=from_chat_id, meta=meta)


def _hops_of(msgs: list[dict]) -> int:
    best = 0
    for m in msgs or []:
        if isinstance(m, dict) and m.get("role") == "peer":
            try:
                best = max(best, int((m.get("meta") or {}).get("hops") or 1))
            except (TypeError, ValueError):
                best = max(best, HOPS_MAX)
    return best


def turn_hops(ctx: Ctx) -> int:
    inbound = ctx.extra.get("inbound") if isinstance(ctx.extra, dict) else None
    if isinstance(inbound, list):
        return _hops_of(inbound)
    rows = db.q("SELECT role, meta FROM bot_messages WHERE chat_id=? AND role='peer' AND status='seen' "
                "AND created_at>? ORDER BY id DESC LIMIT 20", (ctx.chat_id, db.now() - FALLBACK_HOPS_S))
    return _hops_of([{"role": r["role"], "meta": db.jload(r.get("meta"), {}) or {}} for r in rows])


def after_turn(chat_id: str, inbound_msgs: list[dict], reply_text: str, request: str | None = None) -> list[dict]:
    """The turn of ``chat_id`` answered ``reply_text``: mirror it to every chat whose peer message it took, one hop further, while that stays within HOPS_MAX."""
    reply = (reply_text or "").strip()
    if not reply or not chat_id:
        return []
    senders: dict[str, tuple[int, int]] = {}
    carried: dict[str, str] = {}
    first_id = None
    for m in inbound_msgs or []:
        if not isinstance(m, dict):
            continue
        if first_id is None and m.get("id") is not None:
            first_id = m.get("id")
        if m.get("role") != "peer":
            continue
        meta = m.get("meta") or {}
        frm = str(meta.get("from_chat") or m.get("author") or "")
        if not frm or frm == chat_id:
            continue
        try:
            h = int(meta.get("hops") or 1)
        except (TypeError, ValueError):
            h = HOPS_MAX
        prev = senders.get(frm)
        senders[frm] = (max(h, prev[0]) if prev else h, int(m.get("id") or 0))
        if meta.get("request") and frm not in carried:
            carried[frm] = str(meta["request"])
    out = []
    for frm, (h, mid) in senders.items():
        if h >= HOPS_MAX:
            continue
        target = store.chat(frm)
        if not target or target.get("status") != "active":
            continue
        key = f"mirror:{chat_id}:{first_id}:{frm}"
        if store.once_get(key) is not None:
            continue
        try:
            msg = send(chat_id, target, reply, hops=h + 1, reply_to=mid or None,
                       request=request or carried.get(frm))
        except Refused as e:
            note(chat_id, str(e), e.code)
            store.once_put(key, {"refused": e.code})
            continue
        store.once_put(key, {"message_id": msg["id"]})
        out.append(msg)
    return out


def bots() -> list[dict]:
    return [{"id": c["id"], "name": c["name"], "kind": c["kind"], "purpose": c.get("purpose") or ""}
            for c in store.chats()]



@tool("create_bot",
      "Make a sub-bot: a separate chat with its own role (e.g. 'Outreach' that writes and follows up e-mails). "
      "The member sees it as a new chat.",
      {"name": {"type": "string", "description": "short, unique"},
       "purpose": {"type": "string", "description": "one line the member reads"},
       "instructions": {"type": "string", "description": "how this bot works: its role, tone and limits"}},
      ("name",))
def _tool_create(ctx: Ctx, name: str = "", purpose: str = "", instructions: str = "") -> Any:
    key = ctx.idem("create_bot", name)
    got = store.once_get(key)
    if got is not None:
        return got
    try:
        c = create(name, purpose, instructions, parent_id=ctx.chat_id, lang=ctx.lang)
    except Refused as e:
        return f"error: {e}"
    out = {"bot_id": c["id"], "name": c["name"], "note": "message it with message_bot"}
    store.once_put(key, out)
    return out


@tool("message_bot",
      "Send a message to another bot (a sub-bot by name or id, or 'main'); its answer comes back to this chat. "
      "Business Builder matters go to 'main'.",
      {"bot": {"type": "string"}, "text": {"type": "string"}}, ("bot", "text"))
def _tool_message(ctx: Ctx, bot: str = "", text: str = "") -> Any:
    target = resolve(bot)
    if not target:
        return "error: " + words.t(WORDS, "no_bot", ctx.lang, name=str(bot)[:40]) + \
               " Bots: " + ", ".join(f"{b['name']} ({b['id']})" for b in bots())
    if target["id"] == ctx.chat_id:
        return "error: " + words.t(WORDS, "self", ctx.lang)
    key = ctx.idem("message_bot", target["id"], text)
    got = store.once_get(key)
    if got is not None:
        return got
    hops = turn_hops(ctx) + 1
    request = _sender_request(ctx)
    take = None
    if not request and ctx.mode == "chat" and ctx.user_turn:
        def take() -> str:
            from . import engine
            refused = engine._chat_request(ctx)
            if refused:
                raise Refused(refused, "requests")
            return str(ctx.extra.get("chat_request") or "")
    try:
        m = send(ctx.chat_id, target, text, hops=hops, lang=ctx.lang, request=request, take=take)
    except Refused as e:
        if e.code == "requests":
            return str(e)
        if e.code in ("hops", "rate"):
            note(ctx.chat_id, str(e), e.code)
        out: Any = f"refused: {e}"
        store.once_put(key, out)
        return out
    out = {"sent": True, "to": target["name"], "message_id": m["id"], "hops": hops,
           "note": "the answer comes back to this chat as a peer message"}
    store.once_put(key, out)
    return out


def _sender_request(ctx: Ctx) -> str:
    """The request the sending turn works under: its chat_work request (taken or carried on), or its task's."""
    if ctx.mode == "task" and ctx.task_id:
        try:
            from . import tasks
            tk = store.task(ctx.task_id)
            return str(tasks._rid(tk) or "") if tk else ""
        except Exception as e:
            log.warning("task request of %s not read: %s", ctx.task_id, e)
            return ""
    return str((ctx.extra or {}).get("chat_request") or "")


@tool("list_bots", "The main bot and the sub-bots (id, name, purpose).", {})
def _tool_list(ctx: Ctx) -> Any:
    return {"bots": bots(), "max_sub_bots": MAX_ACTIVE}


@tool("archive_bot",
      "Archive a sub-bot the member no longer needs — only when the member asks for it in this message. Its chat "
      "closes (history and memories stay), which makes room for a new sub-bot.",
      {"bot": {"type": "string", "description": "the sub-bot's name or id"}}, ("bot",), modes=("chat",))
def _tool_archive(ctx: Ctx, bot: str = "") -> Any:
    if not ctx.user_turn:
        return "error: " + words.t(WORDS, "archive_ask", ctx.lang)
    target = resolve(bot)
    if not target:
        return "error: " + words.t(WORDS, "no_bot", ctx.lang, name=str(bot)[:40]) + \
               " Bots: " + ", ".join(f"{b['name']} ({b['id']})" for b in bots())
    if target.get("kind") != "sub":
        return "error: " + words.t(WORDS, "archive_main", ctx.lang)
    store.update_chat(target["id"], status="archived")
    return {"archived": True, "bot_id": target["id"], "name": target.get("name") or "",
            "sub_bots_active": len(active_subs()), "max_sub_bots": MAX_ACTIVE}
