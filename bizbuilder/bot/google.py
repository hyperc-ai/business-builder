from __future__ import annotations

import hashlib
import logging
import os
import re
import threading
import time
import urllib.parse
from typing import Any

import httpx

from .. import config, outbound
from . import words

log = logging.getLogger("bizbuilder.bot.google")

STATUS_TTL_S = 60.0
DOWN_TTL_S = 30.0
STATUS_TIMEOUT_S = 4.0
SEND_TIMEOUT_S = 60.0
READ_TIMEOUT_S = 30.0
SEARCH_MAX = 25
QUERY_MAX = 500
TEXT_MAX = 12000
FIELD_MAX = 400
CONNECT_PATH = "/app/bot/connect/google"
STATUSES = ("connected", "reconnect", "none")
SEND_SCOPES = ("gmail.send", "gmail.compose", "gmail.modify", "https://mail.google.com/")
READ_SCOPES = ("gmail.readonly", "gmail.modify", "https://mail.google.com/")
_NOT_SENT = (httpx.ConnectError, httpx.ConnectTimeout, httpx.PoolTimeout, httpx.UnsupportedProtocol)
MESSAGE_ID_RE = re.compile(r"^[A-Za-z0-9_-]{1,128}$")
EMAIL_SHAPE = re.compile(r"^[^@\s<>\",;]{1,64}@[^@\s<>\",;]{1,253}$")

WORDS = {
    "connect_title": {"en": "Connect Gmail", "es": "Conectar Gmail", "ru": "Подключить Gmail"},
    "reconnect_title": {"en": "Reconnect Gmail", "es": "Volver a conectar Gmail", "ru": "Переподключите Gmail"},
    "connect_body": {
        "en": "To send your e-mails from your Gmail, connect it once on your HyperC account page (Google asks you to "
              "approve it there, in your own browser) — then tap Send again.",
        "es": "Para enviar tus correos desde tu Gmail, conéctalo una vez en la página de tu cuenta de HyperC (Google "
              "te pide aprobarlo allí, en tu propio navegador) y vuelve a tocar Enviar.",
        "ru": "Чтобы письма уходили с вашего Gmail, подключите его один раз на странице аккаунта HyperC (Google "
              "попросит подтвердить это там, в вашем браузере), затем снова нажмите «Отправить».",
    },
    "reconnect_body": {
        "en": "Google ended the Gmail connection (a new password, a revoked access or a time limit) — connect it "
              "again on your HyperC account page, then tap Send again.",
        "es": "Google terminó la conexión con Gmail (una contraseña nueva, un acceso revocado o un límite de tiempo); "
              "vuelve a conectarlo en la página de tu cuenta de HyperC y toca Enviar de nuevo.",
        "ru": "Google прервал подключение Gmail (новый пароль, отозванный доступ или срок истёк) — подключите его "
              "снова на странице аккаунта HyperC, затем снова нажмите «Отправить».",
    },
    "scope_body": {
        "en": "Gmail is connected without permission to send — connect it again and leave “Send email on your "
              "behalf” ticked, then tap Send again.",
        "es": "Gmail está conectado sin permiso para enviar; vuelve a conectarlo dejando marcado «Enviar correo en "
              "tu nombre» y toca Enviar de nuevo.",
        "ru": "Gmail подключён без права отправки — подключите его снова, оставив отмеченным «Отправлять письма от "
              "вашего имени», затем снова нажмите «Отправить».",
    },
    "connect_button": {"en": "Open Gmail connection", "es": "Abrir la conexión de Gmail",
                       "ru": "Открыть подключение Gmail"},
    "disconnected": {"en": "Gmail disconnected.", "es": "Gmail desconectado.", "ru": "Gmail отключён."},
    "disconnect_failed": {
        "en": "Couldn't disconnect Gmail right now — try again in a minute, or disconnect it on your HyperC "
              "account page.",
        "es": "Ahora no se pudo desconectar Gmail; inténtalo en un minuto o desconéctalo en la página de tu cuenta "
              "de HyperC.",
        "ru": "Сейчас не удалось отключить Gmail — попробуйте через минуту или отключите его на странице аккаунта "
              "HyperC.",
    },
    "no_account": {
        "en": "Gmail can be connected only with a HyperC account.",
        "es": "Gmail solo se puede conectar con una cuenta de HyperC.",
        "ru": "Gmail можно подключить только с аккаунтом HyperC.",
    },
}


def _t(key: str, lang: str | None = None, **kw: Any) -> str:
    return words.t(WORDS, key, lang or words.current_lang(), **kw)



class HubGone(Exception):
    """The hub gave no answer."""

    def __init__(self, sent: bool, what: str = ""):
        super().__init__(f"hub gone ({'after' if sent else 'before'} the request) {what}".strip())
        self.sent = sent


def _key() -> str:
    try:
        from .. import hub_store
        return hub_store.key() or ""
    except Exception:
        return ""


def _fingerprint(key: str) -> str:
    return hashlib.sha256(key.encode("utf-8", "replace")).hexdigest()[:16] if key else ""


def _code(data: Any) -> str:
    if not isinstance(data, dict):
        return ""
    for k in ("error", "detail"):
        v = data.get(k)
        if isinstance(v, str) and re.fullmatch(r"[a-z][a-z0-9_]{0,63}", v.strip()):
            return v.strip()
        if isinstance(v, dict) and isinstance(v.get("code"), str):
            return v["code"].strip().lower()[:64]
    v = data.get("code")
    return v.strip().lower()[:64] if isinstance(v, str) else ""


def _hub(method: str, path: str, *, json_body: Any = None, params: dict | None = None,
         timeout: float = STATUS_TIMEOUT_S) -> tuple[int, Any]:
    key = _key()
    if not key:
        return 0, None
    headers = {"Authorization": f"Bearer {key}", "User-Agent": config.USER_AGENT}
    try:
        r = outbound.request(method, f"{config.HUB_URL}{path}", json=json_body, params=params, headers=headers,
                             timeout=timeout)
    except httpx.HTTPError as e:
        raise HubGone(not isinstance(e, _NOT_SENT), type(e).__name__) from None
    try:
        data = r.json() if r.content else None
    except ValueError:
        data = None
    return r.status_code, data



_lock = threading.Lock()
_cache: dict[str, Any] = {"fp": "", "view": None, "until": 0.0}


def bot_base() -> str:
    """bot.hyperc.com (HCB_BOT_PUBLIC_BASE, as api._logout_url reads it)."""
    return os.environ.get("HCB_BOT_PUBLIC_BASE", "https://bot.hyperc.com").rstrip("/")


def default_connect_url() -> str:
    return bot_base() + CONNECT_PATH


def safe_connect_url(v: Any) -> str:
    """The hub's connect_url when it is the bot host's connect page over https (the page draws it as a link: never another host, a userinfo trick or a script URL), else the bot host's own."""
    base = urllib.parse.urlsplit(bot_base())
    try:
        u = urllib.parse.urlsplit(str(v or "").strip())
    except ValueError:
        return default_connect_url()
    ok = (u.scheme == "https" and not u.username and not u.password and u.hostname
          and u.hostname.lower() == (base.hostname or "").lower() and (u.port or 443) == (base.port or 443)
          and (u.path == CONNECT_PATH or u.path.startswith(CONNECT_PATH + "/")) and not u.fragment)
    return urllib.parse.urlunsplit(u) if ok else default_connect_url()


def has_scope(scopes: Any, wanted: tuple[str, ...]) -> bool:
    for s in scopes if isinstance(scopes, (list, tuple)) else ():
        if not isinstance(s, str):
            continue
        s = s.strip()
        short = s.rstrip("/").rsplit("/", 1)[-1] if s.startswith("https://www.googleapis.com/auth/") else s
        if s in wanted or short in wanted:
            return True
    return False


NAME_MAX = 100


def _view(status: str, g: dict | None = None) -> dict:
    g = g if isinstance(g, dict) else {}
    email = g.get("email")
    email = email.strip()[:254] if isinstance(email, str) and EMAIL_SHAPE.match(email.strip()) else None
    scopes = [s.strip()[:200] for s in (g.get("scopes") if isinstance(g.get("scopes"), list) else [])
              if isinstance(s, str) and s.strip()][:20]
    connected = status == "connected"
    name = g.get("name")
    name = " ".join("".join(ch for ch in name if ch.isprintable()).split())[:NAME_MAX] \
        if isinstance(name, str) and connected else ""
    return {"status": status, "connected": connected, "email": email if status in STATUSES else None,
            "scopes": scopes if status in STATUSES else [],
            "connect_url": safe_connect_url(g.get("connect_url")) if g.get("connect_url") else default_connect_url(),
            "send": connected and email is not None and has_scope(scopes, SEND_SCOPES) and g.get("send") is not False,
            "read": connected and has_scope(scopes, READ_SCOPES) and g.get("read") is not False,
            "name": name or None}


def _parse(data: Any) -> dict:
    """GET /v1/connectors' `google` → the view (a malformed block: `unknown`)."""
    g = data.get("google") if isinstance(data, dict) else None
    if not isinstance(g, dict):
        return _view("unknown")
    st = g.get("status")
    if st not in STATUSES:
        st = "connected" if g.get("connected") is True else ("none" if g.get("connected") is False else "unknown")
    if st == "connected" and g.get("connected") is False:
        st = "none"
    return _view(st, g)


def status(force: bool = False, timeout: float = STATUS_TIMEOUT_S) -> dict:
    key = _key()
    if not key:
        return _view("unavailable")
    fp = _fingerprint(key)
    now = time.time()
    with _lock:
        if not force and _cache["fp"] == fp and _cache["view"] is not None and now < _cache["until"]:
            return dict(_cache["view"])
    try:
        code, data = _hub("GET", "/v1/connectors", timeout=timeout)
    except HubGone:
        view, ttl = _view("unknown"), DOWN_TTL_S
    except Exception as e:
        log.warning("gmail connector status failed: %s", type(e).__name__)
        view, ttl = _view("unknown"), DOWN_TTL_S
    else:
        if 200 <= code < 300:
            view = _parse(data)
            ttl = STATUS_TTL_S if view["status"] != "unknown" else DOWN_TTL_S
        elif code in (401, 403) or (code in (404, 405) and not _code(data)) or code == 0:
            view, ttl = _view("unavailable"), STATUS_TTL_S
        else:
            view, ttl = _view("unknown"), DOWN_TTL_S
    with _lock:
        _cache.update(fp=fp, view=dict(view), until=time.time() + ttl)
    return dict(view)


def forget() -> None:
    """The next status() asks the hub (a reconnect / disconnect answer, a new login)."""
    with _lock:
        _cache.update(fp="", view=None, until=0.0)


def can_send(st: dict | None = None) -> bool:
    st = status() if st is None else st
    return bool(st.get("send"))


def can_read(st: dict | None = None) -> bool:
    st = status() if st is None else st
    return bool(st.get("read"))


def public_status(timeout: float = STATUS_TIMEOUT_S) -> dict:
    """The bootstrap's `connectors.google`: the status without a hub round trip longer than `timeout`."""
    return status(timeout=timeout)



def send(raw: str, draft_sha: str, timeout: float = SEND_TIMEOUT_S) -> dict:
    """POST /v1/connectors/google/messages/send {raw, draft_sha} — the hub sends it with the member's Gmail."""
    try:
        code, data = _hub("POST", "/v1/connectors/google/messages/send",
                          json_body={"raw": str(raw or ""), "draft_sha": str(draft_sha or "")}, timeout=timeout)
    except HubGone as e:
        log.warning("gmail send %s: no answer from the hub (%s)", str(draft_sha)[:12],
                    "after the request" if e.sent else "nothing sent")
        if e.sent:
            return {"state": "unconfirmed"}
        return {"state": "failed", "reason": "hub_down", "why": "HyperC's hub could not be reached — nothing was sent"}
    err = _code(data)
    if code == 0:
        return {"state": "not_connected", "why": "no HyperC account on this install"}
    if 200 <= code < 300:
        d = data if isinstance(data, dict) else {}
        mid = d.get("id")
        if isinstance(mid, str) and mid.strip():
            tid = d.get("thread_id") or d.get("threadId") or ""
            return {"state": "sent", "id": mid.strip()[:128], "thread_id": str(tid)[:128]}
        log.warning("gmail send %s: the hub said %s without a message id", str(draft_sha)[:12], code)
        return {"state": "unconfirmed"}
    if code >= 500:
        log.warning("gmail send %s: the hub answered %s %s", str(draft_sha)[:12], code, err)
        d = data if isinstance(data, dict) else {}
        if err == "not_configured":
            return {"state": "failed", "reason": "not_configured",
                    "why": "HyperC's hub has Gmail sending switched off right now — nothing was sent"}
        if err and d.get("unconfirmed") is False:
            return {"state": "failed", "reason": "google_failed",
                    "why": "Gmail did not take the message — nothing was sent; try again in a minute"}
        return {"state": "unconfirmed"}
    log.info("gmail send %s refused: %s %s", str(draft_sha)[:12], code, err)
    if code == 409 and err in ("reconnect", "invalid_grant", "google_reconnect", "needs_reconnect"):
        forget()
        return {"state": "reconnect"}
    if code == 409 and err in ("not_connected", "google_not_connected"):
        forget()
        return {"state": "not_connected"}
    if code == 409 and err in ("already_sent", "duplicate"):
        d = data if isinstance(data, dict) else {}
        return {"state": "sent", "id": str(d.get("id") or "")[:128], "thread_id": str(d.get("thread_id") or "")[:128]}
    if code == 403 and err == "scope_missing":
        forget()
        return {"state": "scope_missing"}
    if code == 429 and err == "daily_cap":
        return {"state": "cap"}
    if code == 429:
        return {"state": "failed", "reason": "rate_limited",
                "why": "Gmail is busy (rate limit) — nothing was sent; try again in a minute"}
    if code == 401:
        return {"state": "failed", "reason": "hub_key", "why": "HyperC's hub did not accept this workspace's key"}
    if code in (404, 405) and not err:
        return {"state": "failed", "reason": "hub_old", "why": "HyperC's hub cannot send through Gmail yet"}
    if code in (400, 422):
        return {"state": "failed", "reason": "gmail_refused", "detail": err,
                "why": "Gmail refused this message" + (f" ({err})" if err else "")}
    detail = f"{code}{' ' + err if err else ''}"
    return {"state": "failed", "reason": "hub_refused", "detail": detail,
            "why": f"HyperC's hub refused the send ({detail})"}



def _refusal(code: int, data: Any) -> dict:
    err = _code(data)
    if code == 0:
        return {"error": "no_account"}
    if code == 409:
        forget()
        return {"error": "reconnect" if err != "not_connected" else "not_connected"}
    if code == 403 and err == "scope_missing":
        forget()
        return {"error": "scope_missing"}
    if code >= 500:
        return {"error": "google_failed" if err == "google_failed" else "hub_down"}
    return {"error": err or f"refused_{code}"}


def _clip(v: Any, n: int = FIELD_MAX) -> str:
    if isinstance(v, list):
        v = ", ".join(str(x) for x in v if isinstance(x, (str, int, float)))
    s = " ".join(str(v or "").split()) if not isinstance(v, (dict, list)) else ""
    return s[:n]


def _summary(m: Any) -> dict | None:
    if not isinstance(m, dict):
        return None
    mid = m.get("id")
    if not isinstance(mid, str) or not MESSAGE_ID_RE.match(mid):
        return None
    return {"id": mid, "thread_id": _clip(m.get("thread_id") or m.get("threadId"), 128),
            "from": _clip(m.get("from")), "to": _clip(m.get("to")), "subject": _clip(m.get("subject")),
            "date": _clip(m.get("date"), 80), "snippet": _clip(m.get("snippet"), 300)}


def search(query: str, max_results: int = 10) -> dict:
    """GET /v1/connectors/google/messages?q=&max= → {messages: [{id, thread_id, from, to, subject, date, snippet}]} or {error}."""
    q = " ".join(str(query or "").split())[:QUERY_MAX]
    n = max(1, min(int(max_results or 10), SEARCH_MAX))
    try:
        code, data = _hub("GET", "/v1/connectors/google/messages", params={"q": q, "max": n}, timeout=READ_TIMEOUT_S)
    except HubGone:
        return {"error": "hub_down"}
    if not 200 <= code < 300:
        return _refusal(code, data)
    rows = data if isinstance(data, list) else (data.get("messages") if isinstance(data, dict) else None)
    out = [s for s in (_summary(m) for m in (rows if isinstance(rows, list) else [])) if s][:n]
    return {"messages": out}


def read(message_id: str) -> dict:
    """GET /v1/connectors/google/messages/{id} → {message: {id, thread_id, from, to, cc, subject, date, text, attachments: [names]}} or {error}."""
    mid = str(message_id or "").strip()
    if not MESSAGE_ID_RE.match(mid):
        return {"error": "bad_id"}
    try:
        code, data = _hub("GET", f"/v1/connectors/google/messages/{urllib.parse.quote(mid, safe='')}",
                          timeout=READ_TIMEOUT_S)
    except HubGone:
        return {"error": "hub_down"}
    if not 200 <= code < 300:
        return _refusal(code, data)
    m = data.get("message") if isinstance(data, dict) and isinstance(data.get("message"), dict) else data
    head = _summary(m) if isinstance(m, dict) else None
    if not head:
        return {"error": "unreadable"}
    text = m.get("text")
    if not isinstance(text, str):
        text = m.get("body") if isinstance(m.get("body"), str) else str(m.get("snippet") or "")
    text = text.replace("\r\n", "\n")
    cut = len(text) > TEXT_MAX or m.get("truncated") is True
    att = m.get("attachments") if isinstance(m.get("attachments"), list) else []
    names = [_clip(a.get("filename") or a.get("name"), 200) if isinstance(a, dict) else _clip(a, 200) for a in att]
    head.pop("snippet", None)
    return {"message": {**head, "cc": _clip(m.get("cc")), "text": text[:TEXT_MAX] + ("\n… [cut]" if cut else ""),
                        "attachments": [a for a in names if a][:20]}}



def disconnect() -> dict:
    lang = words.current_lang()
    if not _key():
        return {"ok": False, "said": _t("no_account", lang), "google": _view("unavailable")}
    try:
        code, data = _hub("DELETE", "/v1/connectors/google", timeout=READ_TIMEOUT_S)
    except HubGone:
        code, data = -1, None
    forget()
    ok = (200 <= code < 300) or (code == 409 and _code(data) in ("not_connected", "google_not_connected"))
    if not ok:
        log.warning("gmail disconnect: the hub answered %s %s", code, _code(data))
        return {"ok": False, "said": _t("disconnect_failed", lang),
                "google": _view("unknown") if code == -1 else status()}
    return {"ok": True, "said": _t("disconnected", lang), "google": status(force=True)}



def connect_card(chat_id: str, task_id: str | None, why: str, *, ref_key: str = "", lang: str | None = None) -> dict | None:
    if not chat_id:
        return None
    lang = lang or words.current_lang()
    from . import store
    url = status().get("connect_url") or default_connect_url()
    title = _t("connect_title" if why == "not_connected" else "reconnect_title", lang)
    body = _t({"not_connected": "connect_body", "scope_missing": "scope_body"}.get(why, "reconnect_body"), lang)
    card = {"type": "connect", "state": "open", "title": title, "body": body, "url": url,
            "button": _t("connect_button", lang), "ref": {"connector": "google", "why": why, "url": url}}
    try:
        m = store.add_message(chat_id, "card", title, author="bot", card=card, task_id=task_id,
                              client_id=(f"gconnect:{ref_key[:40]}" if ref_key else None))
        old = (m or {}).get("card") or {}
        if m and ((old.get("ref") or {}).get("why") != why or old.get("state") != "open"):
            m = store.update_card(int(m["id"]), **card) or m
        return m
    except Exception as e:
        log.warning("gmail connect card not posted: %s", type(e).__name__)
        return None


def close_connect_card(chat_id: str | None, ref_key: str) -> None:
    """The connect card of `ref_key` is done (its send went out)."""
    if not chat_id or not ref_key:
        return
    try:
        from .. import db
        from . import store
        r = db.q1("SELECT id FROM bot_messages WHERE chat_id=? AND client_id=?", (chat_id, f"gconnect:{ref_key[:40]}"))
        if r:
            store.update_card(int(r["id"]), state="done")
    except Exception:
        pass


def reset() -> None:
    """Tests: no cached status."""
    forget()
