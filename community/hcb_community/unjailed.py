"""The Business chat and HyperC Bot's deep engine without a closed space, at the member's own risk (DESIGN.md section 8).

Their programs then run with the member's own rights. The member accepts that once, in a dialog that says what it means
(state.json: `unrestricted`). With a working jail nothing here is in force.

The app knows a jailed chat by the process that owns the connection. Without a jail that cannot be told, so each run gets an
address of its own (`$APP`) with a key in it. `Door` turns the key into the run, and the app's rules for the chat (one
business, no money, no Vault) hold for what comes that way. They guide the chat. They do not contain a program: one that
runs as the member can also use the app's plain address."""
from __future__ import annotations

import collections
import hashlib
import json
import os
import secrets as _random
import sys
import threading
import time
from typing import Callable

from fastapi import APIRouter, Body, HTTPException, Request

V = 1                                                 # a text that allows more gets a new number, and the member is asked again
FEATURES = ("business_chat", "bot_deep")
PREFIX = "/community/chat/"
RUN = "hcb_community_chat"                            # in the request's scope: the run whose key it came with
WORDS = {
    "ask": "The Business chat has no closed space on this computer. Read what it can reach, then turn it on.",
    "settings": "The Business chat has no closed space on this computer. You can turn it on without one in Settings.",
    "ended": "This chat's turn has ended. Nothing more is served to it.",
    "member": "Only you can change this.",
    "jailed": "The Business chat has its closed space on this computer. There is nothing to turn on.",
    "old": "The text has changed. Reload the page and read it again.",
    "body": "Say yes or no.",
    "unsaved": "It is off now, but this could not be saved. It may be on again after a restart.",
    "stopped": "you turned it off in Settings",
}
router = APIRouter()
_lock = threading.Lock()
_keys: dict[str, str] = {}                            # sha256 of a live run's key -> the run
_off = False                                          # turned off since the start: this holds even when it could not be saved
_given: collections.deque[str] = collections.deque(maxlen=100)      # keys to mask, also just after their run ended


# ---- the member's choice

def offered() -> bool:
    """There is no jail for them on this computer."""
    from bizbuilder import ugs

    from . import isolation
    return not isolation.jailed() and not ugs.bwrap_state()["ok"]


def _accepted() -> dict:
    from . import seeds
    if _off:
        return {}
    got = seeds.state().get("unrestricted")
    return got if isinstance(got, dict) and got.get("on") is True and got.get("v") == V else {}


def on() -> bool:
    return bool(_accepted()) and offered()


def prominent() -> bool:
    """Windows and macOS have no jail at all. A Linux without one lacks something, so there the choice is in Settings only."""
    return sys.platform in ("win32", "darwin")


def why() -> str:
    """Why the chat waits for the member, "" when it does not."""
    return "" if not offered() or _accepted() else WORDS["ask" if prominent() else "settings"]


def state() -> dict:
    from . import chat_model
    there, said = offered(), _accepted()
    return {"offered": there, "on": there and bool(said), "prominent": prominent(), "v": V,
            "at": said.get("at") if there else None, "model": chat_model.state()}


def opens() -> list[str]:
    """What the page shows although there is no jail (the names of routes.py)."""
    return list(FEATURES) if on() or prominent() else []


def choose(yes: bool) -> None:
    """Keep the choice. "Off" holds and stops what runs also when it cannot be saved; that error is raised after it."""
    global _off
    from bizbuilder import bizchat
    from bizbuilder.bot import codex

    from . import seeds
    said = {"on": yes, "v": V, "at": time.time()}
    if yes:
        seeds.remember(unrestricted=said)
    _off = not yes
    try:
        if not yes:
            seeds.remember(unrestricted=said)
    finally:
        bizchat.forget_available()
        codex.forget()
        if not yes:
            _stop_all()


def _stop_all() -> None:
    from bizbuilder import bizchat, codex_runner
    from bizbuilder.bot import codex
    stops = [threading.Thread(target=_end, args=(bizchat._stop_run, r["id"], "member", WORDS["stopped"]), daemon=True)
             for r in bizchat.live_runs()]
    stops += [threading.Thread(target=_end, args=(codex_runner.stop, r["id"], WORDS["stopped"]), daemon=True)
              for r in codex.live_runs()]
    for t in stops:
        t.start()
    for t in stops:
        t.join(10)


def _end(stop: Callable, run_id: str, *why: str) -> None:
    """The app's own stop writes to the database before it ends a program. On a full disk that fails: end it all the same."""
    from bizbuilder import codex_runner

    from . import isolation
    try:
        stop(run_id, *why)
    except Exception as e:  # noqa: BLE001 - whatever kept it from the programs
        print(f"[chat] a stopped turn could not be written down: {type(e).__name__}", flush=True)
        p = codex_runner._procs.get(run_id)
        if p and p.poll() is None:
            codex_runner._terminate(p)
        isolation.end_run(run_id)


def _from_member(request: Request, body: dict, fields: dict) -> None:
    from bizbuilder import caller
    if caller.of(request)["agent"]:
        raise HTTPException(403, WORDS["member"])
    if set(body) != set(fields) or any(type(body[k]) is not t for k, t in fields.items()):
        raise HTTPException(422, WORDS["body"])


@router.post("/api/community/unrestricted")
def post_unrestricted(request: Request, body: dict = Body(...)):
    from . import routes
    _from_member(request, body, {"on": bool, "v": int})
    if not offered():
        raise HTTPException(409, WORDS["jailed"])
    if body["on"] and body["v"] != V:
        raise HTTPException(409, WORDS["old"])
    try:
        choose(body["on"])
    except OSError:
        if body["on"]:
            raise
        raise HTTPException(500, WORDS["unsaved"]) from None
    return routes.state()


@router.post("/api/community/chat-model")
def post_chat_model(request: Request, body: dict = Body(...)):
    from . import chat_model, routes
    _from_member(request, body, {"hyperc": bool})
    chat_model.allow(body["hyperc"])
    return routes.state()


# ---- a run's key and its environment

def _hash(key: str) -> str:
    return hashlib.sha256(key.encode("utf-8", "replace")).hexdigest()


def key_for(run_id: str) -> str:
    """A new key for a run; an older one of the same run ends."""
    key = _random.token_urlsafe(24)
    forget(run_id)
    with _lock:
        _keys[_hash(key)] = run_id
        _given.append(key)
    return key


def run_of(key: str) -> str | None:
    with _lock:
        return _keys.get(_hash(key))


def forget(run_id: str) -> None:
    with _lock:
        for h in [h for h, r in _keys.items() if r == run_id]:
            del _keys[h]


def secrets() -> list[str]:
    """What the app masks wherever it shows, stores or sends a text."""
    with _lock:
        return list(_given)


def env(run: dict, env: dict) -> dict:
    """The environment of a chat's or a deep run. The app made it for a jail: a few names of its own and a PATH as Linux has
    it. Without one the run also gets what programs on this computer need, and the member's PATH. The app's own variables
    stay out, so `hcb` works for the chat as little as in the jail."""
    from bizbuilder import codex_runner, config

    from . import isolation
    if not on():
        return env
    system = {k: v for k, v in isolation.clean_env(dict(os.environ)).items() if not k.startswith(("HCB_", "P34_"))}
    out = {**system, **env, "PATH": f"{codex_runner.VENV_BIN}{os.pathsep}{os.environ.get('PATH', '')}",
           "HCB_USER_HOME": str(isolation.user_home())}
    if run.get("role") == codex_runner.CHAT_ROLE:
        out["APP"] = out["HCB_APP"] = f"http://127.0.0.1:{config.PORT}{PREFIX}{key_for(run['id'])}"
    return isolation.marked(out)


# ---- the door

class Door:
    """ASGI, before the app's own gate: a path with a live run's key goes on without it, and says whose it is."""

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] not in ("http", "websocket") or not scope["path"].startswith(PREFIX):
            return await self.app(scope, receive, send)
        key, _, rest = scope["path"][len(PREFIX):].partition("/")
        run = run_of(key)
        if scope["type"] == "websocket":
            await receive()
            return await send({"type": "websocket.close", "code": 1008})
        if run is None:
            return await _refused(send)
        raw = (scope.get("raw_path") or scope["path"].encode()).split(b"/", 4)
        base = (PREFIX + key).encode()
        await self.app({**scope, "path": f"/{rest}", "raw_path": b"/" + (raw[4] if len(raw) > 4 else b""), RUN: run}, receive,
                       _same_door(send, scope, base))


def _same_door(send, scope, base: bytes):
    """`send` with the key put back into a redirect: without it the next request would count as the member's."""
    host = next((v for k, v in scope["headers"] if k == b"host"), b"")

    async def out(m):
        if m["type"] == "http.response.start" and any(k.lower() == b"location" for k, _ in m.get("headers") or ()):
            m = {**m, "headers": [(k, _through(v, host, base) if k.lower() == b"location" else v) for k, v in m["headers"]]}
        await send(m)
    return out


def _through(to: bytes, host: bytes, base: bytes) -> bytes:
    own = b"http://" + host
    if to.startswith(own + b"/"):
        return own + base + to[len(own):]
    return base + to if to.startswith(b"/") and not to.startswith(b"//") else to


async def _refused(send) -> None:
    body = json.dumps({"detail": WORDS["ended"]}).encode()
    await send({"type": "http.response.start", "status": 403, "headers": [
        (b"content-type", b"application/json"), (b"content-length", str(len(body)).encode())]})
    await send({"type": "http.response.body", "body": body})


def install(app) -> None:
    """Before peers.Mine is added, so that Mine stays in front."""
    app.add_middleware(Door)
