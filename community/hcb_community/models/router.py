"""The model router: the one address the app and Codex call for every model.

`app` is mounted by the gateway under its secret path, on 127.0.0.1 only, and answers what HyperC's hub answers:
GET /llm/v1/models, POST /llm/v1/chat/completions, POST /llm/v1/responses.

* A model of HyperC's: the request goes to the hub as it came, byte for byte, with the member's P34 key, and the answer
  comes back as the hub sent it, piece by piece.
* `own/…`: engine.py calls the member's provider. The P34 key and the X-HCB headers stop here.
* Signed out, "deepseek-flash" (a name the app's code calls by itself) is the member's own small model for the app's
  short calls. A robot's own work never moves to it: that would spend the member's money at another company unasked."""
from __future__ import annotations

import asyncio
import hashlib
import hmac
import json
import logging
import time
from typing import Any, AsyncIterator, Awaitable

import httpx
from fastapi import FastAPI, Request
from starlette.responses import JSONResponse, Response, StreamingResponse

from .. import shared
from . import chatfront, engine, registry, render
from .wires import ProviderError

log = logging.getLogger("hcb_community.models")
app = FastAPI(title="Business Builder model router", docs_url=None, redoc_url=None, openapi_url=None)

HOP = {b"host", b"connection", b"keep-alive", b"transfer-encoding", b"te", b"trailer", b"upgrade", b"proxy-connection",
       b"proxy-authorization", b"content-length"}
HUB_LIST = "hub_models.json"
TICK_S = 1.0                    # how often a waiting call looks whether its caller is still there
HOLD_TICKS = 15                 # so long an error can still be a real HTTP status; then the stream begins
COMMENT_TICKS = 10              # ": keep-alive" for whatever sits between
EVENT_TICKS = 60                # an event, for Codex: it counts events, not comments
CHARGE = {"X-Bizhub-Charge-Usd": "0"}
GONE = 499
MAIN = "agent"                  # X-HCB-Source of a robot's own work; the app's short calls carry other names
LONG = ("chat", "bot.codex")    # and of these: the member's own agents in the app, which need what a robot needs

_tasks: set[asyncio.Task] = set()
_known: set[str] = set()                        # hashes of the bearers that were right once in this process
_hub: dict[int, httpx.AsyncClient] = {}
_last: dict[str, Any] = {"key": "", "why": "", "at": 0.0}      # what came of the last request to HyperC (_heard)


class Gone(Exception):
    """The caller closed the connection."""


def _json(d: dict, status: int = 200) -> Response:
    """(A model may write half a character; it becomes a question mark, as in the streams.)"""
    return Response(json.dumps(d, ensure_ascii=False, separators=(",", ":")).encode("utf-8", "replace"), status,
                    media_type="application/json", headers=CHARGE)


def _error(e: ProviderError) -> Response:
    return _json(e.body(), e.status)


def _refusal(status: int, code: str, words: str) -> Response:
    return _error(ProviderError(status, code, words))


def _later(work: Awaitable) -> None:
    """Finish `work` whatever becomes of the request it belonged to: a cancelled request cannot wait for anything."""
    t = asyncio.ensure_future(work)
    _tasks.add(t)
    t.add_done_callback(_tasks.discard)


# ---- who is calling

def _hash(s: str) -> str:
    return hashlib.sha256(s.encode()).hexdigest()


def _hub_key() -> str:
    """The member's P34 key when it can use the hub; "" signed out (a free key has no account behind it)."""
    from bizbuilder import account
    key = account.p34_key()
    return "" if not key or account.is_free_key(key) else key


def _admit(bearer: str) -> tuple[bool, str]:
    """(let in, the hub key). The app sends the P34 key or the gateway's own token. A robot keeps the one it was
    started with, so a bearer that was right in this process stays right after the member signed in or out."""
    key = _hub_key()
    from bizbuilder import account
    good = [k for k in (account.p34_key(), shared.gateway_secrets()["token"]) if k]
    _known.update(_hash(k) for k in good)
    mine = _hash(bearer)
    return any(hmac.compare_digest(mine, k) for k in list(_known)), key


async def _enter(request: Request) -> str | Response:
    scheme, _, bearer = (request.headers.get("authorization") or "").partition(" ")
    ok, key = await asyncio.to_thread(_admit, bearer.strip()) if scheme.lower() == "bearer" and bearer.strip() else \
        (False, "")
    return key if ok else _refusal(401, "unauthorized", "This address is for Business Builder on this computer only.")


# ---- a call and its caller

async def _pairs(request: Request, gen: AsyncIterator[Any]) -> AsyncIterator[Any]:
    """What `gen` gives, and None for every second without anything; Gone when the caller left. However this ends,
    `gen` is closed, and with it the provider's connection."""
    task: asyncio.Task | None = None
    try:
        while True:
            task = task or asyncio.ensure_future(anext(gen))
            done, _ = await asyncio.wait({task}, timeout=TICK_S)
            if not done:
                if await request.is_disconnected():
                    raise Gone
                yield None
                continue
            got, task = task, None
            try:
                pair = got.result()
            except StopAsyncIteration:
                return
            yield pair
    finally:
        _later(_tidy(task, gen))


async def _tidy(task: asyncio.Task | None, gen: Any) -> None:
    if task is not None:
        task.cancel()
        await asyncio.wait({task})
        if not task.cancelled():
            task.exception()
    await gen.aclose()


async def _while_there(request: Request, work: Awaitable) -> Any:
    """The result of `work`; it is cancelled, and Gone raised, when the caller leaves before it is there."""
    task = asyncio.ensure_future(work)
    try:
        while True:
            done, _ = await asyncio.wait({task}, timeout=TICK_S)
            if done:
                return task.result()
            if await request.is_disconnected():
                raise Gone
    finally:
        if not task.done():
            task.cancel()


# ---- HyperC's models

def _hub_client() -> httpx.AsyncClient:
    loop = id(asyncio.get_running_loop())
    c = _hub.get(loop)
    if c is None or c.is_closed:
        c = _hub[loop] = httpx.AsyncClient(timeout=httpx.Timeout(None, connect=15, pool=60), follow_redirects=False,
                                           limits=httpx.Limits(max_connections=None, max_keepalive_connections=20))
    return c


async def _to_hub(request: Request, path: str, raw: bytes, key: str) -> Response:
    from bizbuilder import config
    headers = [(k, v) for k, v in request.headers.raw if k.lower() not in HOP | {b"authorization"}]
    headers.append((b"authorization", f"Bearer {key}".encode()))
    query = f"?{request.url.query}" if request.url.query else ""
    req = httpx.Request(request.method, f"{config.HUB_URL}/llm/v1/{path}{query}", headers=headers, content=raw)
    try:
        r = await _while_there(request, _hub_client().send(req, stream=True))
    except httpx.HTTPError as e:
        _heard(key, "HyperC cannot be reached")
        return _refusal(502, "upstream_unreachable", f"HyperC cannot be reached from this computer ({type(e).__name__}). "
                        "Check your internet connection. The robot tries again by itself.")
    if r.status_code < 400:
        _heard(key)
    elif r.status_code == 401:                        # ended on HyperC's dashboard? Then this computer signs out
        from .. import signin
        _later(asyncio.to_thread(signin.still_known))

    async def body() -> AsyncIterator[bytes]:
        try:
            async for chunk in r.aiter_raw():
                yield chunk
        finally:
            _later(r.aclose())
    out = StreamingResponse(body(), status_code=r.status_code)
    out.raw_headers = [(k.lower(), v) for k, v in r.headers.raw
                       if k.lower() not in HOP - {b"content-length"} | {b"date", b"server"}]
    return out


def _sha(key: str) -> str:
    return _hash(key)[:16]


def _heard(key: str, why: str = "") -> None:
    """What came of the last request to HyperC with this key: `why` it gave nothing, or ""."""
    _last.update(key=_sha(key), why=why, at=time.time())


def hub() -> dict:
    """{state: ok | saved | unreachable | signed_out, words, at}: whether HyperC's models can be used now. "ok" without
    words is the usual case; with them, its list was not read yet."""
    key = _hub_key()
    if not key:
        return {"state": "signed_out", "words": "", "at": 0.0}
    if _last["key"] != _sha(key):
        return {"state": "ok", "words": "HyperC is being asked for its models.", "at": 0.0}
    why, at = _last["why"], _last["at"]
    if not why:
        return {"state": "ok", "words": "", "at": at}
    if _saved_list(_sha(key)):
        return {"state": "saved", "words": f"{why}. This is the list it sent last time. Robots on these models wait until "
                                           "it answers.", "at": at}
    return {"state": "unreachable", "words": f"{why}. Its models are not here now. Your own models work without it.",
            "at": at}


def _saved_list(sha: str) -> dict | None:
    d = shared.read_json(HUB_LIST, None)
    return d["list"] if isinstance(d, dict) and d.get("key") == sha and isinstance(d.get("list"), dict) else None


@app.get("/llm/v1/models")
async def models(request: Request) -> Response:
    """The hub's list with the member's own models after it. While signed in it never lacks the hub's models: the app
    would read that as HyperC having removed them."""
    key = await _enter(request)
    if isinstance(key, Response):
        return key
    if not key:
        return JSONResponse({"object": "list", "data": registry.entries(signed_in=False), "margin": 1.0,
                             "paid_plan": None})
    sha, doc, why = _sha(key), None, ""
    try:
        r = await _to_hub(request, "models", b"", key)
        raw = b"".join([c async for c in r.body_iterator]) if isinstance(r, StreamingResponse) else bytes(r.body)
        if r.status_code < 400:
            doc = _plain_json(r, raw)
        elif r.status_code < 500 and r.status_code != 429:
            _heard(key, "HyperC does not accept your sign-in now. Sign in again" if r.status_code == 401 else
                   f"HyperC refused to send its list of models (HTTP {r.status_code})")
            r2 = Response(raw, status_code=r.status_code)               # the hub's own refusal of this key
            r2.raw_headers = [(k, v) for k, v in r.raw_headers if k != b"content-length"] + \
                [(b"content-length", str(len(raw)).encode())]
            return r2
        else:
            why = "HyperC cannot be reached" if r.status_code == 502 else f"HyperC failed to answer (HTTP {r.status_code})"
    except Gone:                                    # (the app waits for it eight seconds)
        _heard(key, "HyperC did not answer in time")
        return Response(status_code=GONE)
    except (httpx.HTTPError, ValueError) as e:
        why = f"HyperC's list could not be read ({type(e).__name__})"
    if isinstance(doc, dict) and isinstance(doc.get("data"), list) and doc["data"]:
        shared.write_json(HUB_LIST, {"key": sha, "at": time.time(), "list": doc})
    else:
        why = why or "HyperC sent no list of models"
        _heard(key, why)
        doc = _saved_list(sha)
    if doc is None:
        return _refusal(503, "upstream_unavailable", f"{why}. The app asks again by itself.")
    mine = registry.entries(signed_in=True)
    return JSONResponse({**doc, "data": [*doc["data"], *mine]})


def _plain_json(r: Response, raw: bytes) -> Any:
    """The hub's answer read as JSON, whatever its content encoding."""
    h = {k.decode(): v.decode("latin-1") for k, v in r.raw_headers if k == b"content-encoding"}
    return json.loads(httpx.Response(200, headers=h, content=raw).content)


# ---- the two endpoints

@app.post("/llm/v1/{path:path}")
async def call(path: str, request: Request) -> Response:
    key = await _enter(request)
    if isinstance(key, Response):
        return key
    raw = await request.body()
    try:
        body = json.loads(raw)
        model = str(body.get("model") or "")
    except (ValueError, AttributeError):
        body, model = None, ""
    try:
        if not model.startswith("own/"):
            if key:
                return await _to_hub(request, path, raw, key)
            model = _stand_in(model, request.headers.get("x-hcb-source") or MAIN)
        if path not in ("responses", "chat/completions"):
            return _refusal(404, "not_found", "Your own models answer /responses and /chat/completions only.")
        t = registry.find(model)
        if t is None:
            return _refusal(400, "model_not_found", f"{model} is not on the Models page any more. Choose another robot "
                            "model there.")
        source = request.headers.get("x-hcb-source") or MAIN
        if source != MAIN and (why := registry.why_not(model, "robot" if source in LONG else "small")):
            return _refusal(400, "model_unfit", f"{why} Test it again or choose another model in Models.")
        return await _own(request, t, body, path == "chat/completions")
    except Gone:
        return Response(status_code=GONE)
    except ProviderError as e:
        return _error(e)


@app.get("/llm/v1/{path:path}")
async def rest(path: str, request: Request) -> Response:
    """Anything else the hub answers under this address, for the app versions that ask for it."""
    key = await _enter(request)
    if isinstance(key, Response):
        return key
    if not key:
        return _refusal(404, "not_found", "Sign in to HyperC for this.")
    try:
        return await _to_hub(request, path, b"", key)
    except Gone:
        return Response(status_code=GONE)


def _stand_in(model: str, source: str) -> str:
    """The own model that answers for a model of HyperC's while nobody is signed in: only in the app's short calls (the
    supervisor's, the business chat's), whose code names HyperC's small model itself."""
    from bizbuilder import robot_models
    if model != robot_models.DEFAULT_SMALL or source == MAIN:
        raise ProviderError(400, "not_signed_in", f"{robot_models.label(model) if model else 'This model'} is one of "
                            "HyperC's models, and you are not signed in to HyperC. Sign in, or choose one of your own in "
                            "Models.")
    mine = registry.stand_in("robot" if source in LONG else "small")
    if not mine and source in LONG:
        raise ProviderError(400, "model_not_found", "There is no model that can do this work now. Choose one for robots in "
                            "Models, or sign in to HyperC.")
    if not mine:
        raise ProviderError(400, "model_not_found", "The supervisor has no model it can use now. Choose one in "
                            "Models, or sign in to HyperC.")
    return mine


async def _own(request: Request, t: registry.Target, body: dict, chat: bool) -> Response:
    asked = body.get("model")
    if chat:
        out: Any = render.Chat(asked, bool((body.get("stream_options") or {}).get("include_usage")))
        body = chatfront.to_responses(body)
    else:
        out = render.Responses(asked)
    stream = bool(body.get("stream"))
    pairs = _pairs(request, engine.run(t, body, stream=stream,
                                       business=(request.headers.get("x-hcb-business") or "")[:80]))
    if stream:
        return await _streamed(t, pairs, out)
    async for pair in pairs:
        if pair is not None:
            out.feed(*pair)
    return _json(out.whole())


def _bytes(x: str) -> bytes:
    return x.encode("utf-8", "replace")


async def _streamed(t: registry.Target, pairs: AsyncIterator[Any], out: Any) -> Response:
    """The answer as a stream. The provider's first word is waited for a little, so that a refusal is a real HTTP error;
    after that the stream begins and an error becomes its last event."""
    first: list[str] = []
    waited = 0
    head = {**CHARGE, "Cache-Control": "no-cache", "X-Accel-Buffering": "no"}
    try:
        async for pair in pairs:
            if pair is None:
                waited += 1
                if waited >= HOLD_TICKS:
                    first = [": keep-alive\n\n", *(out.begin() if t.kind.wire != "responses" else [])]
                    break
                continue
            first = out.feed(*pair)
            if first:
                break
    except ProviderError as e:
        if e.code != "context_length_exceeded" or not isinstance(out, render.Responses):
            return _error(e)                        # (Codex knows a full window only as an event of the stream)
        return StreamingResponse(iter([_bytes(x) for x in out.fail(e)]), media_type="text/event-stream", headers=head)

    async def events() -> AsyncIterator[bytes]:
        quiet = 0
        try:
            for x in first:
                yield _bytes(x)
            async for pair in pairs:
                if pair is None:
                    quiet += 1
                    if quiet % COMMENT_TICKS == 0:
                        yield b": keep-alive\n\n"
                    if quiet % EVENT_TICKS == 0:
                        for x in out.alive():
                            yield _bytes(x)
                    continue
                quiet = 0
                for x in out.feed(*pair):
                    yield _bytes(x)
            for x in out.end():
                yield _bytes(x)
        except ProviderError as e:
            for x in out.fail(e):
                yield _bytes(x)
        except Gone:
            return
        finally:
            _later(pairs.aclose())
    return StreamingResponse(events(), media_type="text/event-stream", headers=head)
