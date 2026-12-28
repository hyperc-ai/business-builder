from __future__ import annotations

import ipaddress
import json
import logging
import os
import re
import time
from typing import Any
from urllib.parse import urlsplit

import httpx
from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import JSONResponse
from starlette.concurrency import run_in_threadpool

from .. import config as hcb_config
from .. import db, outbound
from . import store, words

log = logging.getLogger("bizbuilder.bot.push")

db.register_schema("""
CREATE TABLE IF NOT EXISTS bot_push_devices(
  id TEXT PRIMARY KEY, platform TEXT NOT NULL, lang TEXT DEFAULT 'en', created_at REAL NOT NULL,
  last_ok_at REAL, failures INTEGER DEFAULT 0, disabled INTEGER DEFAULT 0);
""")

PLATFORMS = ("webpush", "apns", "fcm")
CONFIG_TTL_S = 3600.0
CONFIG_FAIL_TTL_S = 300.0
COALESCE_S = 120.0
PRESENT_S = 60.0
MAX_AGE_S = 12 * 3600.0
START_LOOKBACK_S = 600.0
BODY_MAX = 120
TITLE_MAX = 60
MAX_FAILURES = 10
SCAN_LIMIT = 500
CHATS_PER_BEAT = 20
SEND_TIMEOUT_S = 10.0
HUB_TIMEOUT_S = 8.0
TEST_EVERY_S = 10.0
BODY_LIMIT = 16_384
BACKOFF_MAX_S = 600.0
CLOSED_CARD_STATES = ("done", "superseded", "cancelled", "closed", "expired")
NO_PUSH_CARDS = ("upgrade",)

WEBPUSH_HOSTS = ("fcm.googleapis.com", "web.push.apple.com")
WEBPUSH_SUFFIXES = (".push.services.mozilla.com", ".notify.windows.com")

NO_STORE = {"Cache-Control": "no-store"}
_FORWARD_HEADERS = ("x-forwarded-for", "x-real-ip", "forwarded")
_DEVICE_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.:-]{0,127}")
_APNS_TOKEN = re.compile(r"[0-9A-Fa-f]{64,200}")
_FCM_TOKEN = re.compile(r"[A-Za-z0-9_:.\-]{20,4096}")
_B64URL = re.compile(r"[A-Za-z0-9_\-]+={0,2}")
_VAPID = re.compile(r"[A-Za-z0-9_\-]{20,200}={0,2}")

WORDS = {
    "member_only": {
        "en": "Notifications are the account owner's to set up, on their own device.",
        "es": "Las notificaciones las configura el titular de la cuenta, en su propio dispositivo.",
        "ru": "Уведомления настраивает владелец аккаунта на своём устройстве.",
    },
    "edge": {
        "en": "Open HyperC Bot through bot.hyperc.com or your workspace link to change notifications.",
        "es": "Abre HyperC Bot desde bot.hyperc.com o el enlace de tu espacio de trabajo para cambiar las "
              "notificaciones.",
        "ru": "Чтобы изменить уведомления, откройте HyperC Bot через bot.hyperc.com или ссылку на рабочее "
              "пространство.",
    },
    "bad_body": {
        "en": "Send the device's details as a JSON object.",
        "es": "Envía los datos del dispositivo como un objeto JSON.",
        "ru": "Отправьте данные устройства JSON-объектом.",
    },
    "too_big": {
        "en": "That request is too large.",
        "es": "La solicitud es demasiado grande.",
        "ru": "Слишком большой запрос.",
    },
    "bad_platform": {
        "en": "This kind of device is not supported (webpush, apns or fcm).",
        "es": "Este tipo de dispositivo no es compatible (webpush, apns o fcm).",
        "ru": "Этот тип устройства не поддерживается (webpush, apns или fcm).",
    },
    "bad_token": {
        "en": "That device token does not look right — turn notifications on again.",
        "es": "El token del dispositivo no parece correcto; vuelve a activar las notificaciones.",
        "ru": "Токен устройства выглядит неверно — включите уведомления ещё раз.",
    },
    "bad_subscription": {
        "en": "This browser's notification subscription is incomplete — turn notifications on again.",
        "es": "La suscripción de notificaciones de este navegador está incompleta; vuelve a activarlas.",
        "ru": "Подписка браузера на уведомления неполная — включите уведомления ещё раз.",
    },
    "bad_endpoint": {
        "en": "This browser's push service is not one HyperC delivers to.",
        "es": "HyperC no envía notificaciones a través del servicio push de este navegador.",
        "ru": "HyperC не доставляет уведомления через push-сервис этого браузера.",
    },
    "bad_device": {
        "en": "That is not a device id.",
        "es": "Eso no es un identificador de dispositivo.",
        "ru": "Это не идентификатор устройства.",
    },
    "no_account": {
        "en": "Notifications need a HyperC account — sign in first.",
        "es": "Las notificaciones necesitan una cuenta de HyperC; inicia sesión primero.",
        "ru": "Для уведомлений нужен аккаунт HyperC — сначала войдите.",
    },
    "hub_down": {
        "en": "Notifications are unavailable right now — try again in a few minutes.",
        "es": "Las notificaciones no están disponibles ahora; inténtalo en unos minutos.",
        "ru": "Уведомления сейчас недоступны — попробуйте через несколько минут.",
    },
    "hub_refused": {
        "en": "HyperC could not set up notifications for this device.",
        "es": "HyperC no pudo activar las notificaciones en este dispositivo.",
        "ru": "HyperC не смог включить уведомления на этом устройстве.",
    },
    "not_configured": {
        "en": "Notifications for this kind of device are not available yet.",
        "es": "Las notificaciones para este tipo de dispositivo aún no están disponibles.",
        "ru": "Уведомления для этого типа устройств пока недоступны.",
    },
    "too_many": {
        "en": "Too many notifications today — try again later.",
        "es": "Demasiadas notificaciones hoy; inténtalo más tarde.",
        "ru": "Сегодня слишком много уведомлений — попробуйте позже.",
    },
    "no_device": {
        "en": "No device has notifications turned on yet.",
        "es": "Aún no hay ningún dispositivo con las notificaciones activadas.",
        "ru": "Пока ни на одном устройстве не включены уведомления.",
    },
    "too_fast": {
        "en": "One test at a time — wait a few seconds.",
        "es": "Una prueba a la vez; espera unos segundos.",
        "ru": "По одной проверке — подождите несколько секунд.",
    },
    "test_title": {"en": "HyperC Bot", "es": "HyperC Bot", "ru": "HyperC Bot"},
    "test_body": {
        "en": "Notifications are on. I'll ping you here when there's news.",
        "es": "Las notificaciones están activadas. Te avisaré aquí cuando haya novedades.",
        "ru": "Уведомления включены. Напишу сюда, когда будут новости.",
    },
    "new_message": {"en": "New message", "es": "Mensaje nuevo", "ru": "Новое сообщение"},
    "n_new": {"en": "{n} new messages", "es": "{n} mensajes nuevos", "ru": "{n} новых сообщений"},
    "n_new_ru_one": {"en": "{n} new messages", "es": "{n} mensajes nuevos", "ru": "{n} новое сообщение"},
    "n_new_ru_few": {"en": "{n} new messages", "es": "{n} mensajes nuevos", "ru": "{n} новых сообщения"},
    "reminder": {"en": "Reminder: {title}", "es": "Recordatorio: {title}", "ru": "Напоминание: {title}"},
    "card_question": {"en": "Question: {title}", "es": "Pregunta: {title}", "ru": "Вопрос: {title}"},
    "card_credential": {
        "en": "Login details needed: {title}",
        "es": "Faltan datos de acceso: {title}",
        "ru": "Нужны данные для входа: {title}",
    },
    "card_login": {"en": "Please sign in: {title}", "es": "Inicia sesión: {title}", "ru": "Нужно войти: {title}"},
    "card_approval": {
        "en": "Needs your OK: {title}",
        "es": "Necesita tu visto bueno: {title}",
        "ru": "Нужно ваше одобрение: {title}",
    },
    "card_portfolio": {"en": "Portfolio ready: {title}", "es": "Cartera lista: {title}", "ru": "Портфель готов: {title}"},
}

_cfg: dict[str, Any] = {"at": 0.0, "ttl": 0.0, "value": None}
_state: dict[str, Any] = {"backoff_until": 0.0, "fails": 0, "test_at": 0.0, "logged": {}}


def _log_once(key: str, msg: str, *args: Any, every: float = 600.0) -> None:
    """A warning at most once per `every` seconds per key: a hub outage must not fill the log every 5 s."""
    now = time.time()
    if now - _state["logged"].get(key, 0.0) >= every:
        _state["logged"][key] = now
        log.warning(msg, *args)



class HubFail(Exception):
    """A hub call that did not succeed."""

    def __init__(self, kind: str, status: int = 0, code: str = "", retry_after: float = 0.0):
        super().__init__(f"push hub {kind} {status} {code}".strip())
        self.kind, self.status, self.code, self.retry_after = kind, status, code, retry_after


def _key() -> str:
    try:
        from .. import hub_store
        return hub_store.key() or ""
    except Exception:
        return ""


def _error_code(data: Any) -> str:
    """The refusal code of a hub answer: {error:{code}} (the LLM/push routes) or {detail:{code}} (the store's)."""
    if not isinstance(data, dict):
        return ""
    for k in ("error", "detail"):
        v = data.get(k)
        if isinstance(v, dict) and isinstance(v.get("code"), str):
            return v["code"][:64]
    if isinstance(data.get("code"), str):
        return data["code"][:64]
    return ""


def _retry_after(r: httpx.Response) -> float:
    try:
        return max(0.0, min(float(r.headers.get("retry-after") or 0), 86400.0))
    except (TypeError, ValueError):
        return 0.0


def _hub(method: str, path: str, *, json_body: Any = None, timeout: float = HUB_TIMEOUT_S) -> dict:
    key = _key()
    if not key:
        raise HubFail("no_key")
    headers = {"Authorization": f"Bearer {key}", "User-Agent": hcb_config.USER_AGENT}
    try:
        r = outbound.request(method, f"{hcb_config.HUB_URL}{path}", json=json_body, headers=headers,
                             timeout=timeout)
    except httpx.HTTPError as e:
        raise HubFail("down", code=type(e).__name__) from None
    try:
        data = r.json() if r.content else None
    except ValueError:
        data = None
    if r.status_code < 300:
        return data if isinstance(data, dict) else {}
    code = _error_code(data)
    if r.status_code >= 500 and code != "not_configured":
        raise HubFail("down", r.status_code, code)
    if r.status_code in (404, 405) and not code:
        raise HubFail("missing", r.status_code)
    raise HubFail("refused", r.status_code, code, _retry_after(r))



def _platforms(v: Any) -> list[str]:
    """The hub's configured platforms: a list of names, or a dict {name: true | 'ok' | 'not_configured' …}."""
    out: list[str] = []
    if isinstance(v, (list, tuple)):
        names = [str(p).strip().lower() for p in v if isinstance(p, str)]
    elif isinstance(v, dict):
        names = [str(p).strip().lower() for p, ok in v.items()
                 if ok and not (isinstance(ok, str) and ok.strip().lower() in ("not_configured", "off", "no", "false"))
                 and not (isinstance(ok, dict) and not ok.get("ok", ok.get("enabled", True)))]
    else:
        names = []
    for p in names:
        if p in PLATFORMS and p not in out:
            out.append(p)
    return out


def _ask_config() -> tuple[dict, float]:
    try:
        data = _hub("GET", "/v1/push/config", timeout=6.0)
    except HubFail as e:
        if e.kind != "no_key":
            _log_once("config", "push config not read from the hub: %s", e)
        return {"vapid_key": "", "platforms": [], "enabled": False}, CONFIG_FAIL_TTL_S
    vapid = data.get("vapid_key")
    vapid = vapid.strip() if isinstance(vapid, str) and _VAPID.fullmatch(vapid.strip()) else ""
    raw = data.get("platforms")
    platforms = _platforms(raw) if raw is not None else (["webpush"] if vapid else [])
    if not vapid and "webpush" in platforms:
        platforms.remove("webpush")
    if data.get("enabled") is False:
        platforms = []
    return {"vapid_key": vapid, "platforms": platforms, "enabled": bool(platforms)}, CONFIG_TTL_S


def config(force: bool = False) -> dict:
    """{vapid_key, platforms, enabled} from the hub's GET /v1/push/config (cached 1 h; 5 min after a failure)."""
    now = time.time()
    if not force and _cfg["value"] is not None and now - _cfg["at"] < _cfg["ttl"]:
        return dict(_cfg["value"], platforms=list(_cfg["value"]["platforms"]))
    value, ttl = _ask_config()
    _cfg.update(at=now, ttl=ttl, value=value)
    return dict(value, platforms=list(value["platforms"]))


def forget_config() -> None:
    """Tests, a new login: the next config() asks the hub again."""
    _cfg.update(at=0.0, ttl=0.0, value=None)



def devices(include_disabled: bool = False) -> list[dict]:
    sql = "SELECT * FROM bot_push_devices" + ("" if include_disabled else " WHERE disabled=0")
    return db.q(sql + " ORDER BY created_at")


def _count_active() -> int:
    r = db.q1("SELECT count(*) AS n FROM bot_push_devices WHERE disabled=0")
    return int((r or {}).get("n") or 0)


def _device_id(v: Any) -> str:
    s = str(v).strip() if isinstance(v, (str, int)) and not isinstance(v, bool) else ""
    return s if _DEVICE_ID.fullmatch(s) else ""


def _webpush_host_ok(host: str) -> bool:
    h = (host or "").lower().rstrip(".")
    return h in WEBPUSH_HOSTS or any(h.endswith(s) and len(h) > len(s) for s in WEBPUSH_SUFFIXES)


def _subscription(v: Any) -> dict | str:
    """A browser PushSubscription (its toJSON()) reduced to what the hub needs, or the refusal's word key."""
    if isinstance(v, str):
        try:
            v = json.loads(v)
        except ValueError:
            return "bad_subscription"
    if not isinstance(v, dict):
        return "bad_subscription"
    endpoint = v.get("endpoint")
    keys = v.get("keys")
    if not isinstance(endpoint, str) or not isinstance(keys, dict):
        return "bad_subscription"
    endpoint = endpoint.strip()
    if len(endpoint) > 1024 or any(c.isspace() for c in endpoint):
        return "bad_endpoint"
    try:
        u = urlsplit(endpoint)
        port = u.port
    except ValueError:
        return "bad_endpoint"
    if u.scheme != "https" or u.username or u.password or port not in (None, 443) or u.fragment \
            or not _webpush_host_ok(u.hostname or ""):
        return "bad_endpoint"
    p256dh, auth = keys.get("p256dh"), keys.get("auth")
    if not (isinstance(p256dh, str) and 40 <= len(p256dh) <= 200 and _B64URL.fullmatch(p256dh)):
        return "bad_subscription"
    if not (isinstance(auth, str) and 16 <= len(auth) <= 64 and _B64URL.fullmatch(auth)):
        return "bad_subscription"
    return {"endpoint": endpoint, "keys": {"p256dh": p256dh, "auth": auth}}


def _token(platform: str, v: Any) -> str:
    """An APNs device token (hex) or an FCM registration token, '' when it is not one."""
    s = v.strip() if isinstance(v, str) else ""
    rule = _APNS_TOKEN if platform == "apns" else _FCM_TOKEN
    return s if rule.fullmatch(s) else ""


def _save_device(device_id: str, platform: str, lang: str) -> None:
    """The hub's device, active again: registering the same token moves it to this account at the hub and gives back the same id, so a re-register clears an old disable and its failure count."""
    db.x("INSERT INTO bot_push_devices(id, platform, lang, created_at, failures, disabled) VALUES (?,?,?,?,0,0) "
         "ON CONFLICT(id) DO UPDATE SET platform=excluded.platform, lang=excluded.lang, failures=0, disabled=0",
         (device_id, platform, lang, db.now()))


def _forget_device(device_id: str) -> None:
    db.x("DELETE FROM bot_push_devices WHERE id=?", (device_id,))


def _device_result(device_id: str, res: dict, now: float) -> str:
    """Record one device's delivery: 'ok', 'gone' (disabled), 'skip' (the hub has no keys for that platform yet — the device is not at fault) or 'fail' (counted; MAX_FAILURES in a row disables it)."""
    status = res.get("status")
    code = str(res.get("error") or res.get("code") or (status if isinstance(status, str) else "") or "").lower()
    if res.get("ok") is True:
        db.x("UPDATE bot_push_devices SET last_ok_at=?, failures=0 WHERE id=?", (now, device_id))
        return "ok"
    if code == "not_configured":
        return "skip"
    if res.get("gone") is True or status in (404, 410) or code in ("gone", "unknown_device", "not_found"):
        db.x("UPDATE bot_push_devices SET disabled=1 WHERE id=?", (device_id,))
        return "gone"
    db.x("UPDATE bot_push_devices SET failures=failures+1, "
         "disabled=CASE WHEN failures+1>=? THEN 1 ELSE disabled END WHERE id=?", (MAX_FAILURES, device_id))
    return "fail"


def _results(data: dict, ids: list[str]) -> dict[str, dict]:
    """Per-device results of POST /v1/push/send: {results|devices: [{device_id|id, ok, status, gone}]} or {results: {<id>: {ok, status, gone}}}."""
    raw = data.get("results", data.get("devices"))
    out: dict[str, dict] = {}
    if isinstance(raw, dict):
        for k, v in raw.items():
            if isinstance(v, dict) and str(k) in ids:
                out[str(k)] = v
    elif isinstance(raw, list):
        for v in raw:
            if isinstance(v, dict):
                did = str(v.get("device_id") or v.get("id") or "")
                if did in ids:
                    out[did] = v
    return out


def _lang_for(device: dict) -> str:
    """The language of a device's pushes: the member's own choice (bot.lang) wins, else the device's language at registration, else what the page detected."""
    chosen = store.setting("bot.lang")
    if chosen:
        return words.lang_of(chosen)
    return words.lang_of(device.get("lang") or words.current_lang())


def _send(devs: list[dict], chat_id: str, text_of: Any, now: float) -> dict:
    """One push to `devs`, one hub call per language: `text_of(lang) -> (title, body)`."""
    groups: dict[str, list[str]] = {}
    for d in devs:
        groups.setdefault(_lang_for(d), []).append(d["id"])
    tally = {"status": "refused", "ok": 0, "failed": 0, "gone": 0, "retry_after": 0.0, "code": ""}
    sent = down = False
    for lang, ids in groups.items():
        title, body = text_of(lang)
        try:
            data = _hub("POST", "/v1/push/send", timeout=SEND_TIMEOUT_S,
                        json_body={"device_ids": ids, "title": title, "body": body, "chat": chat_id})
        except HubFail as e:
            if e.kind in ("down", "missing") or (e.kind == "refused" and e.status == 429):
                down = True
                tally["retry_after"] = max(tally["retry_after"], e.retry_after)
            tally["code"] = e.code or e.kind
            if e.kind == "refused" and e.status == 429:
                tally["code"] = "too_many"
            elif e.kind == "no_key" or e.status == 401:
                tally["code"] = "no_account"
            _log_once(f"send:{e.kind}:{e.status}", "push send not taken by the hub: %s", e)
            continue
        sent = True
        for did, res in _results(data, ids).items():
            kind = _device_result(did, res, now)
            if kind == "ok":
                tally["ok"] += 1
            elif kind == "gone":
                tally["gone"] += 1
            elif kind == "fail":
                tally["failed"] += 1
    tally["status"] = "sent" if sent else ("down" if down else "refused")
    return tally



def _clean(text: Any, limit: int) -> str:
    """One line, scrubbed of vault values, at most `limit` characters (an ellipsis when cut)."""
    s = " ".join(store.scrub("" if text is None else str(text)).split())
    if len(s) > limit:
        s = s[: limit - 1].rstrip() + "…"
    return s


def _n_new(n: int, lang: str) -> str:
    if lang == "ru":
        if n % 10 == 1 and n % 100 != 11:
            return words.t(WORDS, "n_new_ru_one", lang, n=n)
        if 2 <= n % 10 <= 4 and not 12 <= n % 100 <= 14:
            return words.t(WORDS, "n_new_ru_few", lang, n=n)
    return words.t(WORDS, "n_new", lang, n=n)


def _one_body(m: dict, lang: str) -> str:
    """What one message says in a notification: a bot line as it is, a card as '<what it wants>: <title>', a Business Builder re-ask as 'Reminder: <title>'."""
    card = m.get("card") if isinstance(m.get("card"), dict) else None
    meta = m.get("meta") or {}
    if card is None:
        text = m.get("text") or ""
        return text if str(text).strip() else words.t(WORDS, "new_message", lang)
    title = card.get("title") or m.get("text") or ""
    title = " ".join(str(title).split()) or words.t(WORDS, "new_message", lang)
    if meta.get("push_urgent"):
        return words.t(WORDS, "reminder", lang, title=title)
    key = f"card_{card.get('type')}"
    return words.t(WORDS, key, lang, title=title) if key in WORDS else title


def _texts(chat: dict, batch: list[dict]) -> Any:
    def text_of(lang: str) -> tuple[str, str]:
        title = _clean(chat.get("name") or words.t(words.WORDS, "bot_name", lang), TITLE_MAX)
        body = _one_body(batch[0], lang) if len(batch) == 1 else _n_new(len(batch), lang)
        return title or "HyperC Bot", _clean(body, BODY_MAX) or words.t(WORDS, "new_message", lang)
    return text_of



def _truthy(v: Any) -> bool:
    if isinstance(v, str):
        return v.strip().lower() not in ("", "0", "false", "no", "off")
    return bool(v)


def _mark(ids: list[int], field: str, value: Any) -> None:
    """Write `meta.<field>` of these messages in place (json_set): one statement each, no UI event, nothing else in meta touched — another module's meta write at the same moment is never lost."""
    if field not in ("pushed", "push_skip"):
        raise ValueError(field)
    for mid in ids:
        db.x(f"UPDATE bot_messages SET meta=CASE WHEN json_valid(meta) THEN json_set(meta, '$.{field}', ?) "
             f"ELSE json_object('{field}', ?) END WHERE id=?", (value, value, int(mid)))


def _cursor(now_real: float) -> int:
    v = store.setting("bot.push_cursor")
    try:
        return max(0, int(v))
    except (TypeError, ValueError):
        pass
    r = db.q1("SELECT max(id) AS m FROM bot_messages WHERE created_at<?", (now_real - START_LOOKBACK_S,))
    c = int((r or {}).get("m") or 0)
    store.set_setting("bot.push_cursor", c)
    return c


def _last_pushes() -> dict[str, float]:
    v = store.setting("bot.push_last")
    if not isinstance(v, dict):
        return {}
    out = {}
    for k, ts in v.items():
        try:
            out[str(k)] = float(ts)
        except (TypeError, ValueError):
            continue
    return out


def _row(r: dict) -> dict:
    m = dict(r)
    m["meta"] = db.jload(r.get("meta"), {}) or {}
    if not isinstance(m["meta"], dict):
        m["meta"] = {}
    card = db.jload(r.get("card"), None)
    m["card"] = card if isinstance(card, dict) else None
    return m


def _skip_reason(m: dict, chat: dict | None, *, on: bool, devs: list[dict], now: float, now_real: float) -> str:
    """Why this message is never pushed ('' = it may be, now or later)."""
    meta, card = m["meta"], m["card"]
    urgent = bool(meta.get("push_urgent"))
    if not on:
        return "off"
    if not devs:
        return "no_device"
    if now - float(m.get("created_at") or 0) > MAX_AGE_S:
        return "stale"
    if not chat or chat.get("status") != "active":
        return "chat"
    if card is not None:
        if str(card.get("type") or "") in NO_PUSH_CARDS:
            return "upsell"
        if str(card.get("state") or "open") in CLOSED_CARD_STATES:
            return "closed"
    if meta.get("interim") and not urgent:
        return "interim"
    if not urgent:
        age = max(0.0, now_real - float(m.get("created_at") or now_real))
        if store.user_present(within=age + PRESENT_S):
            return "seen"
    return ""


def fanout(now: float | None = None) -> dict:
    try:
        return _fanout(float(now if now is not None else time.time()))
    except Exception as e:
        _log_once("fanout", "push fanout failed: %s", e)
        return {"pushes": 0, "messages": 0, "held": 0, "skipped": 0, "error": type(e).__name__}


def _advance(cursor: int, to: int) -> None:
    if to > cursor:
        store.set_setting("bot.push_cursor", to)


def _fanout(now: float) -> dict:
    out = {"pushes": 0, "messages": 0, "held": 0, "skipped": 0}
    now_real = time.time()
    cursor = _cursor(now_real)
    top = int((db.q1("SELECT max(id) AS m FROM bot_messages") or {}).get("m") or 0)
    if top <= cursor:
        return out
    rows = db.q("SELECT id, chat_id, role, text, card, meta, created_at FROM bot_messages "
                "WHERE id>? AND id<=? AND role IN ('bot','card') AND (CASE WHEN json_valid(meta) THEN "
                "json_type(meta, '$.pushed') IS NULL AND json_type(meta, '$.push_skip') IS NULL ELSE 1 END) "
                "ORDER BY id LIMIT ?", (cursor, top, SCAN_LIMIT))
    complete = len(rows) < SCAN_LIMIT
    if not rows:
        _advance(cursor, top)
        return out
    on = _truthy(store.setting("bot.push"))
    devs = devices() if on else []
    if not devs:
        out["skipped"] = len(rows)
        _advance(cursor, top if complete else max(int(r["id"]) for r in rows))
        return out
    quiet = words.quiet_hours(now)
    last = _last_pushes()
    chats: dict[str, dict | None] = {}
    pending: dict[str, list[dict]] = {}
    held: list[int] = []
    for r in rows:
        m = _row(r)
        cid = m["chat_id"]
        if cid not in chats:
            chats[cid] = store.chat(cid)
        why = _skip_reason(m, chats[cid], on=on, devs=devs, now=now, now_real=now_real)
        if why:
            _mark([m["id"]], "push_skip", why)
            out["skipped"] += 1
            continue
        pending.setdefault(cid, []).append(m)

    backoff = now < _state["backoff_until"]
    sent_chats = 0
    for cid, msgs in pending.items():
        urgent = [m for m in msgs if m["meta"].get("push_urgent")]
        batch = urgent if quiet else msgs
        due = bool(urgent) or now - last.get(cid, 0.0) >= COALESCE_S
        if not batch or not due or backoff or sent_chats >= CHATS_PER_BEAT:
            held.extend(m["id"] for m in msgs)
            continue
        res = _send(devs, cid, _texts(chats[cid] or {}, batch), now)
        ids = [m["id"] for m in batch]
        rest = [m["id"] for m in msgs if m["id"] not in ids]
        if res["status"] == "sent":
            _mark(ids, "pushed", now)
            last[cid] = now
            sent_chats += 1
            out["pushes"] += 1
            out["messages"] += len(ids)
            _state["fails"] = 0
            held.extend(rest)
        elif res["status"] == "down":
            _state["fails"] = min(int(_state["fails"]) + 1, 10)
            wait = res["retry_after"] or min(BACKOFF_MAX_S, 30.0 * 2 ** (_state["fails"] - 1))
            _state["backoff_until"] = now + min(float(wait), 3600.0)
            backoff = True
            held.extend(m["id"] for m in msgs)
        else:
            _mark(ids, "push_skip", "refused")
            out["skipped"] += len(ids)
            _state["backoff_until"] = now + BACKOFF_MAX_S
            backoff = True
            held.extend(rest)

    out["held"] = len(held)
    if held:
        _advance(cursor, min(held) - 1)
    else:
        _advance(cursor, top if complete else max(int(r["id"]) for r in rows))
    if out["pushes"]:
        store.set_setting("bot.push_last", {k: v for k, v in last.items() if now - v < 86400})
    return out



def _norm_host(host: str) -> str:
    h = (host or "").strip().strip("[]")
    try:
        ip = ipaddress.ip_address(h)
    except ValueError:
        return h.lower()
    if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped:
        ip = ip.ipv4_mapped
    return str(ip)


def _edge_peers() -> set[str]:
    raw = os.environ.get("HCB_EDGE_PEERS", "")
    peers = [p for p in raw.split(",") if p.strip()] if raw.strip() else list(hcb_config.UGS_GATEWAY_PEERS)
    return {_norm_host(p) for p in peers}


def _edge_ok(request: Any) -> bool:
    try:
        gateway = hcb_config.GATEWAY_STATE.exists()
    except OSError:
        gateway = True
    if not gateway:
        return True
    try:
        from . import api
        return api.edge_refusal(request) is None
    except ImportError:
        pass
    h = request.headers
    if any(h.get(x) is not None for x in _FORWARD_HEADERS):
        return False
    client = request.scope.get("client") if hasattr(request, "scope") else None
    host = _norm_host(client[0]) if client else ""
    return bool(host) and host in _edge_peers()


def _guard(request: Request, *, write: bool) -> str:
    try:
        from .. import app_access
        app_access._member_only(request)
    except HTTPException as e:
        raise HTTPException(e.status_code if e.status_code in (401, 403) else 403,
                            words.t(WORDS, "member_only"), headers=NO_STORE) from None
    except Exception:
        raise HTTPException(403, words.t(WORDS, "member_only"), headers=NO_STORE) from None
    store.note_present(request)
    lang = words.current_lang()
    if write and not _edge_ok(request):
        raise HTTPException(403, words.t(WORDS, "edge", lang), headers=NO_STORE)
    return lang


def _answer(data: dict, status: int = 200) -> JSONResponse:
    return JSONResponse(data, status_code=status, headers=NO_STORE)


def _refuse(status: int, key: str, lang: str, **extra: Any) -> JSONResponse:
    return _answer({"detail": words.t(WORDS, key, lang), "code": key, **extra}, status)


def _hub_refusal(e: HubFail, lang: str) -> JSONResponse:
    if e.kind == "no_key" or (e.kind == "refused" and e.status == 401):
        return _refuse(409, "no_account", lang)
    if e.kind in ("down", "missing"):
        return _refuse(503, "hub_down", lang)
    if e.status == 429:
        return _refuse(429, "too_many", lang)
    if e.code == "not_configured":
        return _refuse(422, "not_configured", lang)
    if e.code in ("bad_endpoint", "endpoint_not_allowed"):
        return _refuse(422, "bad_endpoint", lang)
    return _refuse(422, "hub_refused", lang, hub_code=e.code)


async def _body(request: Request) -> tuple[Any, str]:
    raw = await request.body()
    if len(raw) > BODY_LIMIT:
        return None, "too_big"
    if not raw.strip():
        return {}, ""
    try:
        return json.loads(raw), ""
    except ValueError:
        return None, "bad_body"


router = APIRouter()


@router.get("/api/bot/push/config")
def get_config(request: Request):
    """The hub's push config for the page (subscribe with vapid_key) + the member's setting and device count."""
    _guard(request, write=False)
    return _answer({**config(), "on": _truthy(store.setting("bot.push")), "devices": _count_active()})


def _register(request: Request, body: Any, problem: str) -> JSONResponse:
    lang = _guard(request, write=True)
    if problem or not isinstance(body, dict):
        return _refuse(413 if problem == "too_big" else 422, problem or "bad_body", lang)
    platform = str(body.get("platform") or "").strip().lower()
    if platform not in PLATFORMS:
        return _refuse(422, "bad_platform", lang)
    dev_lang = words.lang_of(body.get("lang") or lang)
    payload: dict[str, Any] = {"platform": platform}
    if platform == "webpush":
        sub = _subscription(body.get("subscription"))
        if isinstance(sub, str):
            return _refuse(422, sub, lang)
        payload["subscription"] = sub
    else:
        tok = _token(platform, body.get("token"))
        if not tok:
            return _refuse(422, "bad_token", lang)
        payload["token"] = tok
    try:
        data = _hub("POST", "/v1/push/devices", json_body=payload, timeout=HUB_TIMEOUT_S)
    except HubFail as e:
        if e.kind != "no_key":
            _log_once(f"register:{e.kind}:{e.status}", "push device not registered at the hub: %s", e)
        return _hub_refusal(e, lang)
    did = _device_id(data.get("device_id"))
    if not did:
        _log_once("register:id", "the hub answered a push registration without a device id")
        return _refuse(503, "hub_down", lang)
    _save_device(did, platform, dev_lang)
    if not _truthy(store.setting("bot.push")):
        store.set_setting("bot.push", True)
    return _answer({"ok": True, "device_id": did, "platform": platform})


@router.post("/api/bot/push/register")
async def register(request: Request):
    """{platform: webpush|apns|fcm, token?, subscription?, lang} → the hub's POST /v1/push/devices → {device_id}."""
    body, problem = await _body(request)
    return await run_in_threadpool(_register, request, body, problem)


def _unregister(request: Request, body: Any, problem: str) -> JSONResponse:
    lang = _guard(request, write=True)
    if problem or not isinstance(body, dict):
        return _refuse(413 if problem == "too_big" else 422, problem or "bad_body", lang)
    raw = body.get("device_id", body.get("id"))
    if raw not in (None, ""):
        did = _device_id(raw)
        if not did:
            return _refuse(422, "bad_device", lang)
        targets = [d for d in devices(include_disabled=True) if d["id"] == did]
    else:
        targets = devices(include_disabled=True)
    hub_ok = True
    for d in targets:
        try:
            _hub("DELETE", f"/v1/push/devices/{d['id']}", timeout=HUB_TIMEOUT_S)
        except HubFail as e:
            if not (e.kind == "refused" and e.status in (404, 410)) and e.kind != "missing":
                hub_ok = False
                if e.kind != "no_key":
                    _log_once(f"unregister:{e.kind}", "push device not removed at the hub: %s", e)
        _forget_device(d["id"])
    return _answer({"ok": True, "removed": len(targets), "hub": hub_ok})


@router.post("/api/bot/push/unregister")
async def unregister(request: Request):
    """{device_id?}: that device, or every device when none is named (sign-out) — at the hub and here."""
    body, problem = await _body(request)
    return await run_in_threadpool(_unregister, request, body, problem)


def _test(request: Request) -> JSONResponse:
    lang = _guard(request, write=True)
    devs = devices()
    if not devs:
        return _refuse(409, "no_device", lang)
    now = time.time()
    if now - _state["test_at"] < TEST_EVERY_S:
        return _refuse(429, "too_fast", lang)
    _state["test_at"] = now
    chat_id = store.main_chat()["id"]

    def text_of(lg: str) -> tuple[str, str]:
        return words.t(WORDS, "test_title", lg), words.t(WORDS, "test_body", lg)

    res = _send(devs, chat_id, text_of, now)
    if res["status"] != "sent":
        if res["code"] == "too_many":
            return _refuse(429, "too_many", lang)
        if res["code"] in ("no_key", "no_account"):
            return _refuse(409, "no_account", lang)
        return _refuse(503 if res["status"] == "down" else 422,
                       "hub_down" if res["status"] == "down" else "hub_refused", lang)
    return _answer({"ok": True, "devices": len(devs), "delivered": res["ok"], "failed": res["failed"],
                    "gone": res["gone"]})


@router.post("/api/bot/push/test")
async def test_push(request: Request):
    return await run_in_threadpool(_test, request)
