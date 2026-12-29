from __future__ import annotations

import asyncio
import importlib
import ipaddress
import json
import logging
import os
import re
import threading
import time
from typing import Any, Callable
from urllib.parse import urlsplit

from fastapi import APIRouter, Body, Depends, HTTPException, Query, Request, Response
from fastapi.responses import JSONResponse, StreamingResponse

from .. import app_access, config, db
from . import store
from .words import WORDS as SHARED_WORDS
from .words import current_lang, t

log = logging.getLogger("bizbuilder.bot.api")

NO_STORE = {"Cache-Control": "no-store"}
READ_METHODS = ("GET", "HEAD", "OPTIONS")
FORWARD_HEADERS = ("x-forwarded-for", "forwarded", "x-real-ip")
TEXT_MAX = 8000
NAME_MAX = 80
PURPOSE_MAX = 2000
CLIENT_ID = re.compile(r"^[A-Za-z0-9_.:-]{1,80}$")
OTHER_SCHEME = re.compile(r"^[A-Za-z][A-Za-z0-9+.-]*:(?!\d)")
SUB_MAX = 8
MESSAGES_MAX = 100
STREAM_POLL_S = 0.5
STREAM_KEEPALIVE_S = 15.0
STREAM_MAX_S = 1800.0
USERNAME_MAX, SECRET_MAX, NOTES_MAX, TOTP_MAX = 200, 4096, 1000, 512
LANGS = ("", "en", "es", "ru")
BACKENDS = ("local", "cloud")
SETTING_KEYS = {k.split(".", 1)[1]: k for k in store.PUBLIC}
BOOL_SETTINGS = ("bot.auto_send_email", "bot.push", "bot.browser_mobile")
BOOL_SETTINGS += ("bot.vision",)
BROWSER_ENGINES = ("auto", "shell", "chrome", "chromium", "cdp")

WORDS = {
    "member_only": {
        "en": "This assistant is the account owner's — open it from your own HyperC account.",
        "es": "Este asistente es del titular de la cuenta; ábrelo desde tu propia cuenta de HyperC.",
        "ru": "Этот ассистент принадлежит владельцу аккаунта — откройте его из своего аккаунта HyperC.",
    },
    "owner_unknown": {
        "en": "Can't confirm this assistant's owner right now — try again in a minute.",
        "es": "Ahora no se puede confirmar quién es el titular de este asistente; inténtalo de nuevo en un minuto.",
        "ru": "Сейчас не удаётся подтвердить владельца ассистента — попробуйте ещё раз через минуту.",
    },
    "edge_only": {
        "en": "Changes are accepted only from your assistant's page (bot.hyperc.com or your workspace link).",
        "es": "Los cambios solo se aceptan desde la página de tu asistente (bot.hyperc.com o el enlace de tu espacio).",
        "ru": "Изменения принимаются только со страницы ассистента (bot.hyperc.com или ссылка вашего пространства).",
    },
    "empty": {"en": "Type a message first.", "es": "Escribe un mensaje primero.", "ru": "Сначала напишите сообщение."},
    "too_long": {
        "en": "That message is too long — at most {n} characters.",
        "es": "El mensaje es demasiado largo: como máximo {n} caracteres.",
        "ru": "Сообщение слишком длинное — не больше {n} символов.",
    },
    "bad_client_id": {
        "en": "The message id from the page is not valid — reload the page.",
        "es": "El id del mensaje de la página no es válido; recarga la página.",
        "ru": "Идентификатор сообщения со страницы неверен — перезагрузите страницу.",
    },
    "no_chat": {"en": "That chat doesn't exist.", "es": "Ese chat no existe.", "ru": "Такого чата нет."},
    "archived": {
        "en": "That chat is archived — restore it first.",
        "es": "Ese chat está archivado; restáuralo primero.",
        "ru": "Этот чат в архиве — сначала восстановите его.",
    },
    "main_archive": {
        "en": "The main chat can't be archived.",
        "es": "El chat principal no se puede archivar.",
        "ru": "Главный чат нельзя архивировать.",
    },
    "bad_status": {
        "en": "Status is active or archived.",
        "es": "El estado es active o archived.",
        "ru": "Статус: active или archived.",
    },
    "bad_name": {
        "en": "Give it a name (up to {n} characters).",
        "es": "Ponle un nombre (hasta {n} caracteres).",
        "ru": "Дайте имя (до {n} символов).",
    },
    "bad_purpose": {
        "en": "The purpose is at most {n} characters.",
        "es": "El propósito tiene como máximo {n} caracteres.",
        "ru": "Описание — не больше {n} символов.",
    },
    "chat_limit": {
        "en": "You already have {n} sub-bots — archive one first.",
        "es": "Ya tienes {n} sub-bots; archiva uno primero.",
        "ru": "У вас уже {n} суб-ботов — сначала архивируйте один.",
    },
    "no_message": {"en": "That message doesn't exist.", "es": "Ese mensaje no existe.",
                   "ru": "Такого сообщения нет."},
    "not_card": {"en": "That message is not a card.", "es": "Ese mensaje no es una tarjeta.",
                 "ru": "Это сообщение — не карточка."},
    "card_closed": {"en": "This card is already done.", "es": "Esta tarjeta ya está resuelta.",
                    "ru": "Эта карточка уже закрыта."},
    "card_unknown": {"en": "This card can't be used here.", "es": "Esta tarjeta no se puede usar aquí.",
                     "ru": "Эту карточку здесь нельзя использовать."},
    "card_busy": {"en": "Still working on your last tap — one moment.",
                  "es": "Sigo con tu último toque; un momento.",
                  "ru": "Ещё обрабатываю прошлое нажатие — секунду."},
    "card_failed": {"en": "That didn't work — please try again.", "es": "No funcionó; inténtalo de nuevo.",
                    "ru": "Не получилось — попробуйте ещё раз."},
    "bad_action": {"en": "Unknown action.", "es": "Acción desconocida.", "ru": "Неизвестное действие."},
    "cred_title": {"en": "Save a password securely", "es": "Guarda una contraseña de forma segura",
                   "ru": "Сохранить пароль безопасно"},
    "vault_need_card": {
        "en": "Open the secure form from its card in the chat first.",
        "es": "Abre primero el formulario seguro desde su tarjeta en el chat.",
        "ru": "Сначала откройте защищённую форму из её карточки в чате.",
    },
    "vault_not_cred": {"en": "That card is not a password form.", "es": "Esa tarjeta no es un formulario de contraseña.",
                       "ru": "Эта карточка — не форма пароля."},
    "vault_closed": {"en": "This form was already used.", "es": "Este formulario ya se usó.",
                     "ru": "Эта форма уже использована."},
    "vault_need_secret": {"en": "Enter the password (or key) to save.", "es": "Escribe la contraseña (o clave) a guardar.",
                          "ru": "Введите пароль (или ключ) для сохранения."},
    "vault_too_long": {"en": "One of the fields is too long.", "es": "Uno de los campos es demasiado largo.",
                       "ru": "Одно из полей слишком длинное."},
    "vault_need_url": {
        "en": "Enter the site's address (https://…) first.",
        "es": "Escribe primero la dirección del sitio (https://…).",
        "ru": "Сначала укажите адрес сайта (https://…).",
    },
    "vault_internal": {"en": "That name is reserved.", "es": "Ese nombre está reservado.", "ru": "Это имя занято системой."},
    "vault_taken": {
        "en": "“{name}” is already saved for Business Builder — change it in Business Builder's Passwords & Keys.",
        "es": "“{name}” ya está guardado para Business Builder; cámbialo en Contraseñas y claves de Business Builder.",
        "ru": "«{name}» уже сохранён для Business Builder — измените его в разделе «Пароли и ключи» Business Builder.",
    },
    "vault_readonly": {
        "en": "“{name}” is shared with you read-only — only its owner can change it.",
        "es": "“{name}” se compartió contigo solo para lectura; solo su dueño puede cambiarlo.",
        "ru": "«{name}» доступен вам только для чтения — изменить его может только владелец.",
    },
    "vault_bb_choose": {
        "en": "Business Builder needs you to choose which saved entry to use — open its Passwords & Keys.",
        "es": "Business Builder necesita que elijas qué entrada usar; abre sus Contraseñas y claves.",
        "ru": "Business Builder просит выбрать, какую запись использовать, — откройте «Пароли и ключи».",
    },
    "vault_bb_gone": {
        "en": "Business Builder doesn't need this any more.",
        "es": "Business Builder ya no lo necesita.",
        "ru": "Business Builder это больше не нужно.",
    },
    "vault_bad": {"en": "Not saved: {why}", "es": "No se guardó: {why}", "ru": "Не сохранено: {why}"},
    "saved": {
        "en": "Saved “{name}” — I'll use it on {host}.",
        "es": "Guardado “{name}”; lo usaré en {host}.",
        "ru": "Сохранено «{name}» — буду использовать на {host}.",
    },
    "saved_bb": {
        "en": "Saved “{name}” for Business Builder.",
        "es": "Guardado “{name}” para Business Builder.",
        "ru": "Сохранено «{name}» для Business Builder.",
    },
    "cred_dismissed": {"en": "OK — nothing saved.", "es": "De acuerdo: no se guardó nada.",
                       "ru": "Хорошо — ничего не сохранено."},
    "bad_setting": {
        "en": "Unknown or invalid setting: {setting}.",
        "es": "Ajuste desconocido o no válido: {setting}.",
        "ru": "Неизвестная или неверная настройка: {setting}.",
    },
}


def w(word: str, /, **kw: Any) -> str:
    """This module's words in the member's language (words.current_lang)."""
    return t(WORDS, word, None, **kw)


def _err(status: int, word: str, /, **kw: Any) -> HTTPException:
    return HTTPException(status, w(word, **kw), headers=dict(NO_STORE))



def edge_peers() -> tuple[str, ...]:
    raw = os.environ.get("HCB_EDGE_PEERS", "")
    peers = tuple(p.strip() for p in raw.split(",") if p.strip()) if raw.strip() else tuple(config.UGS_GATEWAY_PEERS)
    return tuple(_norm_addr(p) for p in peers)


def _norm_addr(a: str) -> str:
    s = (a or "").strip()
    try:
        ip = ipaddress.ip_address(s.strip("[]"))
    except ValueError:
        return s.lower()
    if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped:
        ip = ip.ipv4_mapped
    return str(ip)


def gateway_present() -> bool:
    """A workspace container: the gateway's state file is there (app.py's gate reads the same file)."""
    try:
        return config.GATEWAY_STATE.exists()
    except OSError:
        return True


def _host_part(value: str) -> str:
    """One forwarded hop's host, split exactly as uvicorn's ProxyHeadersMiddleware splits it: `[v6]:port` → v6, `v4:port` (one colon) → v4, anything else as it is."""
    v = value.strip().strip('"').strip()
    if v.startswith("["):
        end = v.find("]")
        return v[1:end] if end != -1 else v
    if v.count(":") == 1:
        return v.rsplit(":", 1)[0]
    return v


def _forwarded_hops(h: Any) -> set[str]:
    """Every address the forwarding headers name, as uvicorn would read it and normalized (_norm_addr): each hop of every X-Forwarded-For line, X-Real-IP, and each `for=` of Forwarded."""
    raw: list[str] = []
    for line in h.getlist("x-forwarded-for"):
        raw += line.split(",")
    raw += h.getlist("x-real-ip")
    for line in h.getlist("forwarded"):
        for part in re.split(r"[,;]", line):
            k, _, v = part.partition("=")
            if k.strip().lower() == "for":
                raw.append(v)
    hops = {_norm_addr(_host_part(x)) for x in raw}
    try:
        from uvicorn.middleware.proxy_headers import _parse_host_port, _parse_raw_hosts
        for line in h.getlist("x-forwarded-for"):
            hops |= {_norm_addr(_parse_host_port(x)[0]) for x in _parse_raw_hosts(line)}
    except Exception:
        pass
    return hops


def edge_refusal(request: Request) -> str | None:
    if not gateway_present():
        return None
    peer = _norm_addr(request.client.host) if request.client and request.client.host else ""
    if not peer or peer not in edge_peers():
        return w("edge_only")
    h = request.headers
    if any(h.get(k) is not None for k in FORWARD_HEADERS) and peer in _forwarded_hops(h):
        return w("edge_only")
    return None


def guard(request: Request, response: Response) -> None:
    response.headers["Cache-Control"] = "no-store"
    state = getattr(request, "state", None)
    if state is not None and getattr(state, "hcb_bot_ok", False):
        return
    try:
        app_access._member_only(request)
    except HTTPException as e:
        if e.status_code == 403:
            raise _err(403, "member_only") from None
        raise
    if app_access.header_viewer(request) is not None and app_access.viewer(request).get("known") is False:
        raise HTTPException(503, w("owner_unknown"), headers={**NO_STORE, "Retry-After": "60"})
    if request.method.upper() not in READ_METHODS:
        why = edge_refusal(request)
        if why:
            raise HTTPException(403, why, headers=dict(NO_STORE))
    store.note_present(request)
    if state is not None:
        state.hcb_bot_ok = True


router = APIRouter(prefix="/api/bot", dependencies=[Depends(guard)])



def _opt(module: str, name: str) -> Callable[..., Any] | None:
    try:
        m = importlib.import_module(f"{__package__}.{module}")
    except Exception:
        return None
    fn = getattr(m, name, None)
    return fn if callable(fn) else None


def _safe(fn: Callable[..., Any] | None, default: Any, *args: Any, **kw: Any) -> Any:
    if fn is None:
        return default
    try:
        v = fn(*args, **kw)
    except Exception as e:
        log.warning("bot api: %s failed: %s", getattr(fn, "__qualname__", fn), store.scrub(f"{type(e).__name__}: {e}"))
        return default
    return default if v is None else v



CHAT_FIELDS = ("id", "kind", "name", "purpose", "parent_id", "status", "unread", "last_msg_at", "resume_at",
               "created_at", "updated_at")
MESSAGE_FIELDS = ("id", "chat_id", "role", "author", "text", "card", "status", "client_id", "task_id", "meta",
                  "created_at", "updated_at")


def public_message(m: dict | None) -> dict | None:
    if not m:
        return None
    return {k: m.get(k) for k in MESSAGE_FIELDS}


def public_chat(c: dict | None, *, last: bool = True) -> dict | None:
    if not c:
        return None
    out = {k: c.get(k) for k in CHAT_FIELDS}
    out["busy"] = bool(c.get("busy_since")) and db.now() - float(c.get("busy_since") or 0) < store.BUSY_STALE_S
    s = c.get("settings") if isinstance(c.get("settings"), dict) else {}
    out["engine"] = s.get("engine") if s.get("engine") in ("chat", "codex") else "chat"
    if last:
        tail = store.messages(c["id"], limit=1)
        out["last_message"] = public_message(tail[-1]) if tail else None
    return out


def public_settings() -> dict:
    out = {short: store.setting(full) for short, full in SETTING_KEYS.items()}
    if "vision" in out and out["vision"] is not None:
        out["vision"] = bool(out["vision"]) and str(out["vision"]).strip().lower() not in ("0", "false", "off", "no")
    return out


def _chat_or_404(chat_id: str) -> dict:
    c = store.chat(str(chat_id or "")[:64])
    if not c:
        raise _err(404, "no_chat")
    return c


def _main_chat_id() -> str:
    return store.main_chat()["id"]



def has_secret(text: str) -> bool:
    """A password, key, token, a stored vault value or a workspace link in the text (secretscan.find), or a key by its shape (vault.looks_like_key)."""
    if not text:
        return False
    try:
        from .. import secretscan
        if secretscan.find(text):
            return True
    except Exception:
        return True
    try:
        from .. import vault
        return bool(vault.looks_like_key(text))
    except Exception:
        return True


def credential_card(chat_id: str, *, client_id: str | None = None, task_id: str | None = None,
                    url: str = "", origin: str = "paste") -> dict:
    card = {"type": "credential", "state": "open", "title": w("cred_title"),
            "body": t(SHARED_WORDS, "secret_refused", None),
            "fields": ["url", "username", "secret", "totp", "notes"],
            "ref": {"chat_id": chat_id, "url": url, "origin": origin}}
    return store.add_message(chat_id, "card", card["title"], author="bot", card=card,
                             client_id=(f"secret:{client_id}"[:120] if client_id else None), task_id=task_id)


def secret_refusal(chat_id: str, text: str, client_id: str | None = None) -> JSONResponse | None:
    if not has_secret(text):
        return None
    card = credential_card(chat_id, client_id=client_id)
    return JSONResponse({"code": "secret", "detail": t(SHARED_WORDS, "secret_refused", None),
                         "card": public_message(card)}, status_code=422, headers=dict(NO_STORE))



FALLBACK_PLAN = {"code": "unknown", "title": "", "requests_week": None, "credits_week": None, "burst": None,
                 "deep": False, "min_every_s": None, "next": None}
FALLBACK_PACE = {"state": "unknown", "words": ""}


def _me(request: Request) -> dict:
    name = None
    try:
        o = app_access.owner()
        name = (o or {}).get("username")
    except Exception:
        name = None
    if not name:
        v = app_access.header_viewer(request)
        name = (v or {}).get("username")
    return {"username": name}


def _builder(plan: dict) -> dict:
    n = db.q1("SELECT count(*) AS n FROM businesses WHERE status!='archived'")
    q = db.q1("SELECT count(*) AS n FROM tasks WHERE list='question' AND status='open' AND (business_id IS NULL OR "
              "business_id IN (SELECT id FROM businesses WHERE status!='archived'))")
    direct = None
    try:
        from .. import tier
        direct = tier.capability("builder_direct")
    except Exception:
        direct = None
    if direct is None and isinstance(plan, dict):
        direct = plan.get("builder_direct")
    return {"url": f"{config.CONSOLE_URL}/builder", "businesses": int((n or {}).get("n") or 0),
            "open_questions": int((q or {}).get("n") or 0),
            "direct": True if direct is None else bool(direct)}


@router.get("/bootstrap")
def bootstrap(request: Request) -> dict:
    store.activate()
    main = store.main_chat()
    plan = _safe(_opt("pace", "plan"), dict(FALLBACK_PLAN))
    if not isinstance(plan, dict):
        plan = dict(FALLBACK_PLAN)
    pace = _safe(_opt("pace", "status"), dict(FALLBACK_PACE))
    push_cfg = _safe(_opt("push", "config"), {})
    push_cfg = push_cfg if isinstance(push_cfg, dict) else {}
    nxt = plan.get("next") if isinstance(plan.get("next"), dict) else {}
    return {
        "me": _me(request), "lang": current_lang(),
        "chats": [public_chat(c) for c in store.chats()], "main_chat_id": main["id"],
        "plan": plan, "pace": pace, "settings": public_settings(),
        "push": {"vapid_key": push_cfg.get("vapid_key") or "", "enabled": bool(push_cfg.get("enabled")),
                 "platforms": push_cfg.get("platforms") or []},
        "upgrade_url": (nxt or {}).get("url") or "",
        "builder": _builder(plan), "version": config.VERSION,
        "last_event_id": store.last_event_id(),
        "logout_url": _logout_url(request),
        "connectors": _connectors(),
        "engines": _safe(_opt("codex", "engines_view"), {"chat": {"available": True},
                                                          "codex": {"available": False, "why": ""}}),
    }


def _connectors() -> dict:
    g = _safe(_opt("google", "public_status"), {"status": "unknown"})
    return {"google": g if isinstance(g, dict) else {"status": "unknown"}}


def _logout_url(request: Request) -> str:
    try:
        host = (request.headers.get("x-forwarded-host") or request.headers.get("host") or "").split(",")[0].strip()
    except Exception:
        host = ""
    bot_base = os.environ.get("HCB_BOT_PUBLIC_BASE", "https://bot.hyperc.com").rstrip("/")
    if host and host.split(":")[0].lower() == bot_base.split("://", 1)[-1].split("/")[0].lower():
        return f"{bot_base}/app/bot/logout"
    if config.GATEWAY_STATE.exists() if hasattr(config, "GATEWAY_STATE") else False:
        return f"{config.CONSOLE_URL}/logout?next=builder"
    return ""



@router.get("/chats")
def list_chats(archived: bool = False) -> dict:
    store.main_chat()
    return {"chats": [public_chat(c) for c in store.chats(include_archived=archived)]}


def _clean_name(v: Any) -> str:
    if not isinstance(v, str) or not v.strip() or len(v.strip()) > NAME_MAX:
        raise _err(422, "bad_name", n=NAME_MAX)
    return " ".join(v.split())


@router.post("/chats")
def create_chat(body: dict = Body(default={})) -> dict:
    name = _clean_name(body.get("name"))
    purpose = body.get("purpose") or ""
    if not isinstance(purpose, str) or len(purpose) > PURPOSE_MAX:
        raise _err(422, "bad_purpose", n=PURPOSE_MAX)
    job = purpose.strip()
    purpose = " ".join((job.splitlines() or [""])[0].split())[:300]
    main = store.main_chat()
    if sum(1 for c in store.chats() if c.get("kind") == "sub") >= SUB_MAX:
        raise _err(409, "chat_limit", n=SUB_MAX)
    made: Any = None
    create = _opt("subbots", "create")
    if create is not None:
        try:
            made = create(name, purpose, "", main["id"])
        except TypeError as e:
            log.warning("bot api: subbots.create(name, purpose, instructions, parent_id) refused: %s", e)
            made = None
        except ValueError as e:
            raise HTTPException(409, store.scrub(str(e))[:300], headers=dict(NO_STORE)) from None
    cid = made.get("id") if isinstance(made, dict) else (made if isinstance(made, str) else None)
    c = store.chat(cid) if cid else None
    if c is None:
        c = store.create_chat(name, kind="sub", purpose=purpose, parent_id=main["id"])
    if job:
        if has_secret(job):
            credential_card(c["id"])
        else:
            store.add_message(c["id"], "user", job, author="member")
        c = store.chat(c["id"]) or c
    return {"chat": public_chat(c)}


@router.patch("/chats/{chat_id}")
def patch_chat(chat_id: str, body: dict = Body(default={})) -> dict:
    c = _chat_or_404(chat_id)
    fields: dict[str, Any] = {}
    if "name" in body:
        fields["name"] = _clean_name(body.get("name"))
    if "status" in body:
        st = body.get("status")
        if st not in ("active", "archived"):
            raise _err(422, "bad_status")
        if st == "archived" and c.get("kind") == "main":
            raise _err(409, "main_archive")
        fields["status"] = st
    engine = body.get("engine")
    if engine is None and isinstance(body.get("settings"), dict):
        engine = body["settings"].get("engine")
    if engine is not None:
        set_engine = _opt("codex", "set_engine")
        if set_engine is None:
            raise HTTPException(503, t(SHARED_WORDS, "error_turn"), headers=dict(NO_STORE))
        got, why = set_engine(c["id"], engine)
        if got is None:
            raise HTTPException(422 if engine not in ("chat", "codex") else 409, why, headers=dict(NO_STORE))
        c = got
    if not fields:
        return {"chat": public_chat(c)}
    return {"chat": public_chat(store.update_chat(c["id"], **fields))}


@router.post("/chats/{chat_id}/read")
def read_chat(chat_id: str) -> dict:
    c = _chat_or_404(chat_id)
    if c.get("unread"):
        c = store.update_chat(c["id"], unread=0) or c
    return {"chat": public_chat(c)}



@router.get("/chats/{chat_id}/messages")
def list_messages(chat_id: str, before: int | None = Query(None, ge=0), after: int | None = Query(None, ge=0),
                  limit: int = Query(50)) -> dict:
    c = _chat_or_404(chat_id)
    n = max(1, min(int(limit), MESSAGES_MAX))
    if after is not None:
        rows = store.messages(c["id"], after=after, limit=n + 1)
        more = len(rows) > n
        rows = rows[:n]
    else:
        rows = store.messages(c["id"], before=before, limit=n + 1)
        more = len(rows) > n
        rows = rows[-n:]
    return {"messages": [public_message(m) for m in rows], "more": more}


@router.post("/chats/{chat_id}/messages")
def post_message(chat_id: str, body: dict = Body(default={})) -> Any:
    c = _chat_or_404(chat_id)
    if c.get("status") != "active":
        raise _err(410, "archived")
    text = body.get("text")
    if not isinstance(text, str) or not text.strip():
        raise _err(422, "empty")
    if len(text) > TEXT_MAX:
        raise _err(422, "too_long", n=TEXT_MAX)
    cid = body.get("client_id")
    if cid in (None, ""):
        cid = None
    elif not isinstance(cid, str) or not CLIENT_ID.match(cid):
        raise _err(422, "bad_client_id")
    if cid:
        old = db.q1("SELECT * FROM bot_messages WHERE chat_id=? AND client_id=?", (c["id"], cid))
        if old:
            return {"message": public_message(store._msg_row(old))}
        card = db.q1("SELECT * FROM bot_messages WHERE chat_id=? AND client_id=?", (c["id"], f"secret:{cid}"[:120]))
        if card:
            return JSONResponse({"code": "secret", "detail": t(SHARED_WORDS, "secret_refused", None),
                                 "card": public_message(store._msg_row(card))}, status_code=422,
                                headers=dict(NO_STORE))
    refused = secret_refusal(c["id"], text, cid)
    if refused is not None:
        return refused
    m = store.add_message(c["id"], "user", text.strip(), author="member", client_id=cid)
    return {"message": public_message(m)}



_card_locks: dict[int, threading.Lock] = {}
_card_locks_guard = threading.Lock()


def _card_lock(mid: int) -> threading.Lock:
    with _card_locks_guard:
        if len(_card_locks) > 512:
            for k in [k for k, v in _card_locks.items() if not v.locked()]:
                _card_locks.pop(k, None)
        return _card_locks.setdefault(mid, threading.Lock())


def _open_card(mid: int) -> dict:
    m = store.message(mid)
    if not m:
        raise _err(404, "no_message")
    if m.get("role") != "card" or not isinstance(m.get("card"), dict):
        raise _err(409, "not_card")
    if m["card"].get("state", "open") != "open":
        raise _err(409, "card_closed")
    return m


@router.post("/messages/{mid}/card")
def card_action(mid: int, request: Request, body: dict = Body(default={})) -> Any:
    """A tap on a card: its type's handler (store.CARD_HANDLERS) runs with the member's own request, so whatever it does in Business Builder carries every check of BB's routes."""
    action = body.get("action")
    if not isinstance(action, str) or not action.strip() or len(action) > 40:
        raise _err(422, "bad_action")
    m = _open_card(mid)
    handler = store.CARD_HANDLERS.get(str(m["card"].get("type") or ""))
    if handler is None:
        raise _err(400, "card_unknown")
    lock = _card_lock(int(mid))
    if not lock.acquire(blocking=False):
        raise _err(409, "card_busy")
    try:
        m = _open_card(mid)
        try:
            result = handler(m, body, request)
        except HTTPException:
            raise
        except Exception:
            import traceback
            log.error("bot card %s handler failed:\n%s", m["card"].get("type"),
                      store.scrub(traceback.format_exc()[-1500:]))
            raise _err(500, "card_failed") from None
    finally:
        lock.release()
    if isinstance(result, Response):
        result.headers["Cache-Control"] = "no-store"
        return result
    result = result if isinstance(result, dict) else {}
    said = result.get("said")
    return {"ok": True, "message": public_message(store.message(mid)),
            "said": store.scrub(said)[:600] if isinstance(said, str) else ""}



def _field(body: dict, key: str, limit: int) -> str:
    v = body.get(key)
    if v is None:
        return ""
    if not isinstance(v, str) or len(v) > limit:
        raise _err(422, "vault_too_long")
    return v.strip()


def _host_of(url: str) -> str:
    from .. import browser
    return browser.host_of(url)


def _site(host: str) -> str:
    from .. import browser
    return browser.site(host) or host


def _bot_url(card: dict, body: dict) -> str:
    """The address the value will be typed on: the card's."""
    ref = card.get("ref") if isinstance(card.get("ref"), dict) else {}
    url = str(ref.get("url") or "").strip()
    if not url and ref.get("origin") == "paste":
        url = _field(body, "url", 2000)
    if url and "://" not in url:
        if OTHER_SCHEME.match(url):
            raise _err(422, "vault_need_url")
        url = "https://" + url
    try:
        u = urlsplit(url)
    except ValueError:
        raise _err(422, "vault_need_url") from None
    host = _host_of(url) if u.scheme.lower() in ("http", "https") else ""
    if not host or "." not in host.strip("[]") and ":" not in host:
        raise _err(422, "vault_need_url")
    return url


def _check_bot_entry(name: str) -> None:
    """A bot entry may replace only a bot entry: never an internal one, a read-only (group-shared) one or one that Business Builder's robots use (any scope but 'bot')."""
    if name.startswith("__"):
        raise _err(422, "vault_internal")
    row = db.q1("SELECT * FROM vault WHERE name=?", (name,))
    if not row:
        return
    if row.get("readonly") or str(row.get("origin") or "").startswith("group:"):
        raise _err(422, "vault_readonly", name=name)
    if (row.get("scope") or "") != "bot":
        raise _err(422, "vault_taken", name=name)


def _put_bot(name: str, *, kind: str, username: str, secret: str, url: str, notes: str) -> dict:
    from .. import vault
    try:
        return vault.put(name, kind=kind, username=username, secret=secret, url=url, notes=notes, scope="bot")
    except ValueError as e:
        raise HTTPException(422, w("vault_bad", why=store.scrub(str(e))[:300]), headers=dict(NO_STORE)) from None


def _totp_ok(value: str) -> None:
    from .. import totp as totp_mod
    try:
        totp_mod.normalize(value)
    except Exception as e:
        raise HTTPException(422, w("vault_bad", why=store.scrub(str(e))[:200] or "2FA"),
                            headers=dict(NO_STORE)) from None


def _save_for_bot(card: dict, body: dict, username: str, secret: str, notes: str, totp_key: str) -> dict:
    url = _bot_url(card, body)
    host = _host_of(url)
    name = f"bot:{_site(host)}"
    _check_bot_entry(name)
    if totp_key:
        _check_bot_entry(f"{name} 2FA")
        _totp_ok(totp_key)
    _put_bot(name, kind="login", username=username, secret=secret, url=url, notes=notes)
    if totp_key:
        _put_bot(f"{name} 2FA", kind="totp", username="", secret=totp_key, url=url, notes="")
    return {"name": name, "host": host, "said": w("saved", name=name, host=host)}


def _save_for_bb(card: dict, request: Request, username: str, secret: str, notes: str, totp_key: str) -> dict:
    from .. import app as bbapp, vault
    ref = card.get("ref") if isinstance(card.get("ref"), dict) else {}
    try:
        tid = int(ref.get("task_id"))
    except (TypeError, ValueError):
        raise _err(422, "vault_not_cred") from None
    task = db.q1("SELECT * FROM tasks WHERE id=?", (tid,))
    if ref.get("source") == "bb_reply":
        return _save_bb_reply(ref, task, request, username, secret, notes, totp_key)
    if not task or task.get("status") != "open" or not task.get("vault_name") \
            or str(task.get("vault_name")) != str(ref.get("vault_name") or task.get("vault_name")):
        raise _err(409, "vault_bb_gone")
    view = vault.request_view(task)
    own = view.get("own") if isinstance(view.get("own"), dict) else None
    entry = view.get("entry") if isinstance(view.get("entry"), dict) else None
    if own:
        name, kind = own["name"], own.get("kind") or view.get("kind") or "login"
        scope, answers_to = [own["scope"]], own.get("answers_to") or []
        url, keep_user, keep_notes = own.get("url") or view.get("url") or "", "", ""
    elif view.get("edit") is False:
        raise _err(422, "vault_bb_choose")
    else:
        name = view["name"]
        kind = (entry or {}).get("kind") or view.get("kind") or "login"
        scope = (entry or {}).get("scope") or (view.get("business_id") or "*")
        answers_to = (entry or {}).get("answers_to") if entry else None
        url = (entry or {}).get("url") or view.get("url") or ""
        keep_user, keep_notes = (entry or {}).get("username") or "", (entry or {}).get("notes") or ""
    if kind in ("mailbox", "signin", "phone") or view.get("kind") in ("mailbox", "signin", "phone"):
        raise _err(422, "vault_bb_choose")
    if not name or str(name).startswith("__"):
        raise _err(422, "vault_internal")
    if totp_key:
        _totp_ok(totp_key)
    put = {"name": name, "kind": kind, "username": username or keep_user, "secret": secret, "url": url,
           "notes": notes or keep_notes, "scope": scope}
    if answers_to is not None:
        put["answers_to"] = answers_to
    try:
        res = bbapp.vault_put(put, request)
    except HTTPException as e:
        detail = e.detail if isinstance(e.detail, str) else w("card_failed")
        raise HTTPException(422 if e.status_code < 500 else e.status_code, w("vault_bad", why=store.scrub(detail)[:300]),
                            headers=dict(NO_STORE)) from None
    if totp_key:
        try:
            bbapp.vault_put({"name": f"{name} 2FA", "kind": "totp", "secret": totp_key, "url": url, "scope": scope},
                            request)
        except HTTPException as e:
            log.warning("bot vault: the 2FA entry of %s was not saved: %s", name, store.scrub(str(e.detail))[:200])
    host = _host_of(url) if url else ""
    said = w("saved_bb", name=name)
    bb_said = res.get("said") if isinstance(res, dict) else ""
    return {"name": name, "host": host or (view.get("business_id") or ""),
            "said": said + ((" " + store.scrub(bb_said)[:300]) if bb_said else "")}


def _save_bb_reply(ref: dict, task: dict | None, request: Request, username: str, secret: str, notes: str,
                   totp_key: str) -> dict:
    from .. import app as bbapp
    name = str(ref.get("vault_name") or "")
    if not task or not name or name.startswith("__"):
        raise _err(409, "vault_bb_gone")
    if ref.get("kind") in ("mailbox", "signin", "phone"):
        raise _err(422, "vault_bb_choose")
    bid = task.get("business_id")
    scope = ref.get("scope")
    if bid:
        scope = [bid]
    elif scope not in ("*",) and not (isinstance(scope, list) and scope):
        scope = "*"
    if totp_key:
        _totp_ok(totp_key)
    url = str(ref.get("url") or "")
    put = {"name": name, "kind": ref.get("kind") or "login", "username": username, "secret": secret, "url": url,
           "notes": notes, "scope": scope}
    try:
        res = bbapp.vault_put(put, request)
    except HTTPException as e:
        detail = e.detail if isinstance(e.detail, str) else w("card_failed")
        raise HTTPException(422 if e.status_code < 500 else e.status_code, w("vault_bad", why=store.scrub(detail)[:300]),
                            headers=dict(NO_STORE)) from None
    if totp_key:
        try:
            bbapp.vault_put({"name": f"{name} 2FA", "kind": "totp", "secret": totp_key, "url": url, "scope": scope},
                            request)
        except HTTPException as e:
            log.warning("bot vault: the 2FA entry of %s was not saved: %s", name, store.scrub(str(e.detail))[:200])
    bb_said = res.get("said") if isinstance(res, dict) else ""
    return {"name": name, "host": _host_of(url) if url else (bid or ""),
            "said": w("saved_bb", name=name) + ((" " + store.scrub(bb_said)[:300]) if bb_said else "")}


@router.post("/vault")
def save_credential(request: Request, body: dict = Body(default={})) -> dict:
    """The credential card's form."""
    raw_mid = body.get("message_id")
    if isinstance(raw_mid, bool) or raw_mid in (None, ""):
        raise _err(422, "vault_need_card")
    try:
        mid = int(raw_mid)
    except (TypeError, ValueError):
        raise _err(422, "vault_need_card") from None
    m = store.message(mid)
    if not m or not store.chat(m["chat_id"]):
        raise _err(404, "no_message")
    card = m.get("card") if m.get("role") == "card" else None
    if not isinstance(card, dict) or card.get("type") != "credential":
        raise _err(422, "vault_not_cred")
    if card.get("state", "open") != "open":
        raise _err(409, "vault_closed")
    username = _field(body, "username", USERNAME_MAX)
    secret = body.get("secret")
    if not isinstance(secret, str) or not secret.strip():
        raise _err(422, "vault_need_secret")
    if len(secret) > SECRET_MAX:
        raise _err(422, "vault_too_long")
    notes = _field(body, "notes", NOTES_MAX)
    totp_key = _field(body, "totp", TOTP_MAX)
    lock = _card_lock(mid)
    if not lock.acquire(blocking=False):
        raise _err(409, "card_busy")
    try:
        m = store.message(mid) or m
        if (m.get("card") or {}).get("state", "open") != "open":
            raise _err(409, "vault_closed")
        ref = card.get("ref") if isinstance(card.get("ref"), dict) else {}
        if ref.get("task_id") not in (None, "") and ref.get("vault_name"):
            done = _save_for_bb(card, request, username, secret, notes, totp_key)
        else:
            done = _save_for_bot(card, body, username, secret, notes, totp_key)
    finally:
        lock.release()
    store.update_card(mid, state="done", saved_as=done["name"], host=done["host"], footer=done["said"])
    bot_task = m.get("task_id") or ref.get("bot_task_id")
    store.add_message(m["chat_id"], "system", f"credential saved: {done['name']} for {done['host'] or 'Business Builder'}",
                      author="system", task_id=bot_task, meta={"credential": done["name"], "card": mid})
    if bot_task:
        resume = _opt("tasks", "resume")
        _safe(resume, None, bot_task, f"credential saved: {done['name']}")
    return {"ok": True, "saved_as": done["name"], "host": done["host"], "said": done["said"],
            "message": public_message(store.message(mid))}


def _credential_card_action(m: dict, body: dict, request: Any) -> dict:
    if body.get("action") != "dismiss":
        raise _err(422, "bad_action")
    card = m.get("card") or {}
    ref = card.get("ref") if isinstance(card.get("ref"), dict) else {}
    store.update_card(m["id"], state="dismissed", footer=w("cred_dismissed"))
    host = ref.get("host") or (_host_of(str(ref.get("url") or "")) if ref.get("url") else "")
    bot_task = m.get("task_id") or ref.get("bot_task_id")
    store.add_message(m["chat_id"], "system", "credential form dismissed by the member" + (f" for {host}" if host else ""),
                      author="system", task_id=bot_task, meta={"card": m["id"], "dismissed": True})
    if bot_task:
        _safe(_opt("tasks", "resume"), None, bot_task, "the member dismissed the credential form")
    return {"said": w("cred_dismissed")}


if "credential" not in store.CARD_HANDLERS:
    store.register_card("credential", _credential_card_action)



@router.get("/stream")
async def stream(request: Request, after: int = -1) -> StreamingResponse:
    last = (request.headers.get("last-event-id") or "").strip()
    cursor = int(last) if last.isdigit() else (after if after >= 0 else store.last_event_id())

    async def gen():
        nonlocal cursor
        idle = 0.0
        began = time.monotonic()
        yield "retry: 2000\n\n"
        while True:
            if await request.is_disconnected():
                break
            rows = store.events_since(cursor, limit=300)
            for ev in rows:
                cursor = ev["id"]
                yield f"id: {ev['id']}\ndata: {store.scrub(json.dumps(ev, default=str))}\n\n"
            if rows:
                idle = 0.0
            else:
                idle += STREAM_POLL_S
                if idle >= STREAM_KEEPALIVE_S:
                    idle = 0.0
                    yield ": keepalive\n\n"
            if time.monotonic() - began >= STREAM_MAX_S:
                break
            await asyncio.sleep(STREAM_POLL_S)

    return StreamingResponse(gen(), media_type="text/event-stream",
                             headers={"Cache-Control": "no-store", "X-Accel-Buffering": "no"})



@router.get("/pace")
def pace_status() -> dict:
    return _safe(_opt("pace", "status"), dict(FALLBACK_PACE))


@router.get("/settings")
def get_settings() -> dict:
    return {"settings": public_settings()}


def _valid_setting(full: str, v: Any) -> bool:
    if full == "bot.lang":
        return isinstance(v, str) and v in LANGS
    if full == "bot.browser_backend":
        return isinstance(v, str) and v in BACKENDS
    if full == "bot.email_via":
        return isinstance(v, str) and v in ("auto", "gmail_api", "smtp", "gmail")
    if full == "bot.browser_engine":
        return isinstance(v, str) and v in BROWSER_ENGINES
    if full in BOOL_SETTINGS:
        return isinstance(v, bool)
    return False


@router.post("/settings")
def post_settings(body: dict = Body(default={})) -> dict:
    changes: dict[str, Any] = {}
    for k, v in body.items():
        full = k if k in store.PUBLIC else SETTING_KEYS.get(str(k))
        if not full or not _valid_setting(full, v):
            raise _err(422, "bad_setting", setting=str(k)[:40])
        changes[full] = v
    moved = any(full in ("bot.browser_engine", "bot.browser_backend") and store.setting(full) != v
                for full, v in changes.items())
    for full, v in changes.items():
        store.set_setting(full, v)
    if moved:
        _safe(_opt("web_tools", "engine_changed"), False)
    return {"settings": public_settings()}



@router.get("/connectors")
def connectors(fresh: bool = False) -> dict:
    fn = _opt("google", "status")
    g = _safe(fn, {"status": "unknown"}, force=bool(fresh))
    return {"google": g if isinstance(g, dict) else {"status": "unknown"}}


@router.post("/connectors/google/disconnect")
def google_disconnect() -> Any:
    """Disconnect Gmail: the hub revokes the grant at Google (DELETE /v1/connectors/google)."""
    fn = _opt("google", "disconnect")
    r = _safe(fn, None)
    if not isinstance(r, dict) or not r.get("ok"):
        r = r if isinstance(r, dict) else {}
        g = r.get("google") if isinstance(r.get("google"), dict) else {"status": "unknown"}
        return JSONResponse({"detail": r.get("said") or w("card_failed"), "google": g},
                            status_code=409 if g.get("status") == "unavailable" else 502, headers=dict(NO_STORE))
    return {"ok": True, "said": r.get("said") or "", "google": r.get("google") or {"status": "unknown"}}
