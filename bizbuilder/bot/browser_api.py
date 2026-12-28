from __future__ import annotations

import asyncio
import logging
import re
import urllib.parse
from typing import Any, Callable

from fastapi import APIRouter, Body, HTTPException, Request, Response
from fastapi.encoders import jsonable_encoder
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from fastapi.routing import APIRoute

from .. import browser
from . import words

log = logging.getLogger("bizbuilder.bot.browser_api")

BID = browser.BOT_BID
TEXT_MAX = 5000
MANUAL_INPUT = {"mouse", "drag", "wheel", "key", "keys", "nav", "open", "tab", "tab_new", "close_tab", "viewport"}
INPUT_ARGS = ("fx", "fy", "x", "y", "action", "button", "count", "dx", "dy", "key", "text", "op", "url", "i", "fx1",
              "fy1", "fx2", "fy2", "steps", "preset")
MOUSE_ACTIONS = {"click", "tap", "dbl2", "move", "down", "up"}

WORDS = {
    "only_http": {"en": "Only web addresses (http or https) open here.",
                  "es": "Aquí solo se abren direcciones web (http o https).",
                  "ru": "Здесь открываются только веб-адреса (http или https)."},
    "private": {"en": "That address is on this machine or a private network — the assistant's browser opens public "
                      "pages only.",
                "es": "Esa dirección está en esta máquina o en una red privada; el navegador del asistente solo abre "
                      "páginas públicas.",
                "ru": "Этот адрес находится на этой машине или в частной сети — браузер ассистента открывает только "
                      "публичные страницы."},
    "payment": {"en": "{host} is a payment processor — the assistant's browser never opens one. Pay on your own "
                      "device.",
                "es": "{host} es un procesador de pagos; el navegador del asistente nunca lo abre. Paga desde tu "
                      "propio dispositivo.",
                "ru": "{host} — платёжный сервис; браузер ассистента его не открывает. Оплачивайте на своём "
                      "устройстве."},
    "bad_type": {"en": "Unknown input.", "es": "Entrada desconocida.", "ru": "Неизвестный ввод."},
    "bad_key": {"en": "That key is not supported.", "es": "Esa tecla no está disponible.",
                "ru": "Эта клавиша не поддерживается."},
    "too_long": {"en": "That text is too long (5,000 characters at most).",
                 "es": "Ese texto es demasiado largo (máximo 5.000 caracteres).",
                 "ru": "Текст слишком длинный (не больше 5000 символов)."},
    "bad_who": {"en": "who must be human or robot.", "es": "who debe ser human o robot.",
                "ru": "who: human или robot."},
    "failed": {"en": "That did not work: {why}", "es": "No funcionó: {why}", "ru": "Не получилось: {why}"},
    "held": {"en": "The browser is waiting for memory on your workspace — try again in a minute. ({why})",
             "es": "El navegador espera memoria en tu espacio de trabajo; inténtalo en un minuto. ({why})",
             "ru": "Браузер ждёт свободной памяти в рабочем пространстве — попробуйте через минуту. ({why})"},
    "dropped": {"en": "The browser restarted under that input — look at the new page and try again.",
                "es": "El navegador se reinició durante esa acción; mira la página nueva e inténtalo otra vez.",
                "ru": "Браузер перезапустился во время ввода — посмотрите на новую страницу и повторите."},
    "only_tab": {"en": "This is the first tab — nothing to go back to. Tap ✕ when you are done.",
                 "es": "Esta es la primera pestaña; no hay a dónde volver. Toca ✕ cuando termines.",
                 "ru": "Это первая вкладка — возвращаться некуда. Нажмите ✕, когда закончите."},
    "back_to": {"en": "Back on {title}", "es": "De vuelta en {title}", "ru": "Снова на {title}"},
    "given_back": {"en": "The assistant has the browser again.", "es": "El asistente vuelve a tener el navegador.",
                   "ru": "Браузер снова у ассистента."},
    "yours": {"en": "You are driving the browser — the assistant waits until you tap ✕.",
              "es": "Tú controlas el navegador; el asistente espera hasta que toques ✕.",
              "ru": "Браузером управляете вы — ассистент ждёт, пока вы не нажмёте ✕."},
    "closed": {"en": "The browser is closed — it opens when the assistant or you open a page.",
               "es": "El navegador está cerrado; se abre cuando el asistente o tú abren una página.",
               "ru": "Браузер закрыт — он откроется, когда ассистент или вы откроете страницу."},
}


def _t(key: str, **kw: Any) -> str:
    return words.t(WORDS, key, words.current_lang(), **kw)


class NoStoreRoute(APIRoute):

    def get_route_handler(self) -> Callable:
        inner = super().get_route_handler()

        async def handler(request: Request) -> Response:
            try:
                resp = await inner(request)
            except HTTPException as e:
                resp = JSONResponse({"detail": e.detail}, status_code=e.status_code, headers=e.headers)
            except RequestValidationError as e:
                resp = JSONResponse({"detail": jsonable_encoder(e.errors())}, status_code=422)
            resp.headers["Cache-Control"] = "no-store"
            return resp

        return handler


router = APIRouter(route_class=NoStoreRoute)


def _member(request: Request) -> None:
    try:
        from .api import guard
    except Exception:
        guard = None
    if guard is not None:
        guard(request, Response())
        return
    from .. import app_access
    app_access._member_only(request)


def _is_open() -> bool:
    return bool(browser.open_state(BID).get("open"))


def _mask(url: Any) -> str:
    try:
        from .. import sizing
        return sizing.mask_cart_links(str(url or ""))
    except Exception:
        return str(url or "")


def _redact(e: Any) -> str:
    try:
        from .. import cloud_browser
        return cloud_browser.redact((str(e) or type(e).__name__).splitlines()[0])
    except Exception:
        return (str(e) or type(e).__name__).splitlines()[0]


def public_url(raw: Any) -> str:
    url = str(raw or "").strip()
    if url == "about:blank":
        return url
    if not url or len(url) > 4000:
        raise HTTPException(422, _t("only_http"))
    if re.match(r"^[A-Za-z][A-Za-z0-9+.-]*:", url) and not re.match(r"^https?://", url, re.I):
        raise HTTPException(422, _t("only_http"))
    if not re.match(r"^https?://", url, re.I):
        url = "https://" + url
    host = browser.host_of(url)
    if not host:
        raise HTTPException(422, _t("only_http"))
    if browser.payment_host(host):
        raise HTTPException(422, _t("payment", host=host))
    if browser.net_refusal(url):
        raise HTTPException(422, _t("private"))
    return url


def _run(cmd: str, **args: Any) -> dict:
    """The member's input on the bot's browser (browser.manual: they take control), errors in their words."""
    try:
        return browser.manual(BID, cmd, **args)
    except browser.Held as e:
        raise HTTPException(503, _t("held", why=_redact(e)), headers={"Retry-After": "30"}) from None
    except browser.Temporary:
        raise HTTPException(503, _t("dropped")) from None
    except Exception as e:
        raise HTTPException(422, _t("failed", why=_redact(e))) from None


def _backend() -> dict:
    try:
        v = browser.backend_view(BID)
    except Exception as e:
        log.warning("bot browser backend view failed: %s", e)
        return {}
    if isinstance(v, dict) and isinstance(v.get("open"), dict):
        v["open"].pop("sid", None)
    return v if isinstance(v, dict) else {}


@router.get("/api/bot/browser/state")
def state(request: Request) -> dict:
    _member(request)
    f = browser.frame_meta(BID)
    if f and f.get("url"):
        f = {**f, "url": _mask(f["url"])}
    opened = _is_open()
    ctl = browser.control(BID)
    b = browser.backend_of(BID) or {}
    touch = bool(b.get("touch")) if b else bool(browser.profile_of(BID).get("mobile"))
    out = {"bid": BID, "open": opened, "control": ctl, "frame": f, "stack": browser.stack_meta(BID), "touch": touch,
           "human_idle_release_s": browser.HUMAN_IDLE, "idle_close_s": browser.BOT_IDLE_CLOSE,
           "backend": _backend(), "hold": "" if opened else browser.bot_hold(),
           "said": _t("yours") if ctl.get("who") == "human" else ("" if opened else _t("closed"))}
    if b:
        out["engine"] = b.get("engine") or "shell"
        if b.get("note"):
            out["engine_note"] = b["note"]
    return out


@router.get("/api/bot/browser/frame")
async def frame(request: Request, after: int = 0):
    await asyncio.to_thread(_member, request)
    if not _is_open():
        return Response(status_code=204)
    try:
        f = await browser.next_frame(BID, int(after or 0), 8.0)
    except Exception as e:
        raise HTTPException(503, _t("failed", why=_redact(e))) from None
    if not f or f.get("jpeg") is None:
        return Response(status_code=204)
    st = browser.stack_meta(BID)
    return Response(f["jpeg"], media_type="image/jpeg", headers={
        "X-Frame-Seq": str(f["seq"]), "X-Frame-W": str(f["w"]), "X-Frame-H": str(f["h"]),
        "X-Frame-Url": urllib.parse.quote(_mask(f.get("url")), safe=""),
        "X-Frame-Title": urllib.parse.quote((f.get("title") or "")[:200], safe=""),
        "X-Frame-Depth": str(st["depth"]), "X-Frame-Can-Done": "1" if st["can_done"] else "0",
        "X-Control": browser.control(BID)["who"]})


@router.post("/api/bot/browser/input")
def input_(request: Request, body: dict = Body(...)) -> dict:
    _member(request)
    if not isinstance(body, dict):
        raise HTTPException(422, _t("bad_type"))
    body = dict(body)
    cmd = str(body.pop("type", "") or "")
    if cmd not in MANUAL_INPUT:
        raise HTTPException(422, _t("bad_type"))
    if cmd == "key":
        from ..app import KEY_RE
        if not KEY_RE.match(str(body.get("key") or "")):
            raise HTTPException(422, _t("bad_key"))
    if cmd == "mouse" and body.get("action") not in (None, "") and body.get("action") not in MOUSE_ACTIONS:
        raise HTTPException(422, _t("bad_type"))
    if cmd in ("open", "tab_new") and (cmd == "open" or body.get("url")):
        body["url"] = public_url(body.get("url"))
    if cmd == "keys" and len(str(body.get("text") or "")) > TEXT_MAX:
        raise HTTPException(422, _t("too_long"))
    args = {k: v for k, v in body.items() if k in INPUT_ARGS}
    res = _run(cmd, **args)
    return {"ok": True, "result": res, "control": browser.control(BID), "stack": browser.stack_meta(BID)}


@router.get("/api/bot/browser/tabs")
def tabs(request: Request) -> dict:
    _member(request)
    if not _is_open():
        return {"tabs": [], "closed": True, **browser.stack_meta(BID)}
    try:
        out = browser.call("tabs", business_id=BID, timeout=30)
    except Exception as e:
        raise HTTPException(503, _t("failed", why=_redact(e))) from None
    for tab in out.get("tabs") or []:
        if isinstance(tab, dict) and tab.get("url"):
            tab["url"] = _mask(tab["url"])
    return out


@router.post("/api/bot/browser/control")
def control(request: Request, body: dict = Body(...)) -> dict:
    _member(request)
    who = (body or {}).get("who") if isinstance(body, dict) else None
    if who == "human":
        return {**browser.take(BID), "said": _t("yours")}
    if who == "robot":
        out = browser.release(BID, reason="given back by the member")
        browser.handoff_pin(BID, on=False)
        return {**out, "said": _t("given_back")}
    raise HTTPException(422, _t("bad_who"))


@router.post("/api/bot/browser/done")
def done(request: Request, body: Any = Body(None)) -> dict:
    _member(request)
    if not _is_open():
        return {"ok": False, "reason": "closed", "said": _t("closed"), **browser.stack_meta(BID)}
    res = _run("done_tab")
    if not res.get("ok"):
        return {**res, "ok": False, "said": _t("only_tab"), "control": browser.control(BID)}
    return {**res, "url": _mask(res.get("url")), "said": _t("back_to", title=(res.get("title") or res.get("url") or
                                                                              "")[:80]),
            "control": browser.control(BID)}


@router.post("/api/bot/browser/open")
def open_(request: Request, body: dict = Body(...)) -> dict:
    _member(request)
    url = public_url((body or {}).get("url") if isinstance(body, dict) else None)
    res = _run("open", url=url)
    if isinstance(res, dict) and res.get("url"):
        res = {**res, "url": _mask(res["url"])}
    return {"ok": True, "result": res, "control": browser.control(BID), "stack": browser.stack_meta(BID)}
