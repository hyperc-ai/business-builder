from __future__ import annotations

import importlib
import logging
import os

from fastapi import HTTPException, Request, Response

log = logging.getLogger("bizbuilder.bot")

ROUTER_MODULES = ("api", "tasks", "jobs", "crm", "memory", "browser_api", "push")
TOOL_MODULES = ("engine", "memory", "tasks", "jobs", "subbots", "crm", "bb", "web_tools", "email")


def enabled() -> bool:
    return os.environ.get("HCB_BOT", "").strip().lower() not in ("off", "0", "false", "no")


def load_tools() -> None:
    for name in TOOL_MODULES:
        try:
            importlib.import_module(f"{__name__}.{name}")
        except Exception as e:
            log.warning("bot module %s not loaded: %s", name, e)


def routers() -> list:
    load_tools()
    out = []
    for name in ROUTER_MODULES:
        try:
            m = importlib.import_module(f"{__name__}.{name}")
        except Exception as e:
            log.warning("bot router %s not loaded: %s", name, e)
            continue
        r = getattr(m, "router", None)
        if r is not None:
            out.append(r)
    return out


UNAVAILABLE = {"x": {"en": "HyperC Bot is not available right now — try again in a minute.",
                     "es": "HyperC Bot no está disponible ahora; inténtalo en un minuto.",
                     "ru": "HyperC Bot сейчас недоступен — попробуйте через минуту."}}


def guard(request: Request, response: Response) -> None:
    try:
        from .api import guard as member_guard
    except Exception as e:
        log.warning("bot api not loaded, bot routes refused: %s", e)
        from .words import t
        raise HTTPException(503, t(UNAVAILABLE, "x"), headers={"Cache-Control": "no-store"}) from None
    member_guard(request, response)


_loop = None


def start() -> None:
    """Start the BotLoop thread and wake it on Business Builder's state events (events.add_listener)."""
    global _loop
    if not enabled() or _loop is not None:
        return
    load_tools()
    try:
        importlib.import_module(f"{__name__}.codex")
    except Exception as e:
        log.warning("bot deep engine not loaded: %s", e)
    _engine_stopping(False)
    from .loop import BotLoop, on_bb_event
    try:
        from .. import events
        events.add_listener(on_bb_event)
    except Exception as e:
        log.warning("bot: BB events listener not added: %s", e)
    _loop = BotLoop()
    _loop.start()


def loop_status() -> dict | None:
    """The running loop's submitted turns and tasks (None when it is not running)."""
    return _loop.status() if _loop is not None else None


def _engine_stopping(on: bool) -> None:
    try:
        from . import engine
        (engine.STOPPING.set if on else engine.STOPPING.clear)()
    except Exception:
        pass


def stop() -> None:
    global _loop
    _engine_stopping(True)
    if _loop is not None:
        _loop.close()
        _loop = None
