"""HyperC's data gateway on a member's own computer (DESIGN.md section 9).

The app calls `P34_WS_DATAGW_URL` without a key. Here that address is this bridge: it adds the member's key and passes the
call to HyperC's hub. The key goes to the paths below and nowhere else, whatever path a robot names (`hcb datagw`)."""
from __future__ import annotations

import asyncio
import json
import re
import threading
import time

import httpx

NAME = r"[A-Za-z0-9_-][A-Za-z0-9_.-]{0,119}"          # one path segment; never "." or ".."
# What the hub may offer (its own list is shorter and changes; it refuses the rest in words): what is
# one member's own.
GET = re.compile(rf"/v1/(sources|unlock|websearch|embed/models|resolve|quote|series|search|supply|demand"
                 rf"|dataset(/{NAME}){{1,4}}|reference(/{NAME}){{1,4}}"
                 rf"|requests/(new|cache|req_[A-Za-z0-9_-]{{1,80}}(/{NAME}){{0,2}}))")
POST = re.compile(r"/v1/embed")
MAX_BODY = 4 << 20                                    # the gateway's own limit
PASS_BACK = ("content-type", "content-disposition", "retry-after")
TIMEOUT = httpx.Timeout(150, connect=10)

WORDS = {
    "on": "HyperC's data gateway is on.",
    "signed_out": "HyperC's data gateway needs your HyperC account. Sign in to use it.",
    "plan": "HyperC's data gateway is not part of your plan. You can change the plan in your HyperC account.",
    "not_offered": "HyperC does not offer its data gateway to apps on your own computer yet. Robots collect data with "
                   "your computer's own connection.",
    "unreachable": "HyperC could not be reached, so its data gateway is not available now. Check your internet "
                   "connection. The app tries again by itself.",
}
TTL = {"on": 600.0, "plan": 300.0, "not_offered": 600.0, "unreachable": 45.0, "signed_out": 300.0}
_lock = threading.Lock()
_hub: dict = {"at": 0.0, "state": None, "words": "", "asking": False, "turn": 0}


def _key() -> str:
    from . import seams
    return seams._hyperc_key()


def _ask(key: str) -> tuple[str, str]:
    """(state, words): the hub's answer to "is the gateway offered to this key?". A hub without the route says 404."""
    from bizbuilder import config, outbound
    try:
        r = outbound.get(f"{config.HUB_URL}/v1/datagw/health", timeout=8,
                         headers={"User-Agent": config.USER_AGENT, "Authorization": f"Bearer {key}"})
        doc = r.json() if r.status_code == 200 else {}
    except (httpx.HTTPError, ValueError):
        return "unreachable", ""
    if r.status_code in (401, 404):
        return ("signed_out" if r.status_code == 401 else "not_offered"), ""
    said = doc.get("state") if isinstance(doc, dict) else None
    if said not in WORDS or (said == "on") != (doc.get("offered") is True):
        return "unreachable", ""
    words = doc.get("words")                          # (an empty wallet and a small plan are both "plan": it says which)
    return said, words[:400] if said == "plan" and isinstance(words, str) else ""


def _refresh(key: str, turn: int) -> None:
    said = ("unreachable", "")
    try:
        said = _ask(key)
    finally:
        with _lock:
            if _hub["turn"] == turn:                  # (else: the account changed meanwhile)
                _hub.update(at=time.monotonic(), state=said[0], words=said[1], asking=False)


def state(wait: float = 0.0) -> dict:
    """{state, words}, from the last look. An old one is renewed in the background: the app asks for its capabilities on
    every page load, and none of them waits for the network (`wait`: how long this caller does)."""
    key = _key()
    if not key:
        return _said("signed_out")
    with _lock:
        had = _hub["state"]
        if had is not None and time.monotonic() - _hub["at"] < TTL[had]:
            return _said(had)
        start, turn = not _hub["asking"], _hub["turn"]
        _hub["asking"] = True
    if start:
        threading.Thread(target=_refresh, args=(key, turn), daemon=True, name="datagw-look").start()
    end = time.monotonic() + wait
    while time.monotonic() < end and _hub["asking"]:
        time.sleep(0.05)
    return _said(_hub["state"] or "unreachable")


def _said(state: str) -> dict:
    return {"state": state, "words": state == _hub["state"] and _hub["words"] or WORDS[state]}


def refusal() -> str | None:
    """Why the app does not call the gateway now, None when it may."""
    s = state()
    return None if s["state"] == "on" else s["words"]


def forget() -> None:
    """Another account, or a test: look again."""
    with _lock:
        _hub.update(at=0.0, state=None, words="", asking=False, turn=_hub["turn"] + 1)


def allowed(method: str, path: str) -> bool:
    """`path` as it came over the wire. Nothing encoded, so nothing hides a slash or a dot from the pattern."""
    return bool((POST if method == "POST" else GET if method == "GET" else re.compile("(?!)")).fullmatch(path))


class Bridge:
    """ASGI, mounted by gateway.py: the path is the gateway's own (/v1/...)."""

    def __init__(self) -> None:
        self.client: httpx.AsyncClient | None = None

    async def close(self) -> None:
        if self.client is not None:
            await self.client.aclose()

    async def __call__(self, scope, receive, send):
        method, path = scope["method"], scope["raw_path"].decode("latin-1")
        if path == "/health":
            return await _say(send, 200, "OK", "the bridge on this computer")
        if not allowed(method, path):
            return await _say(send, 404, "NOT_FOUND", f"{method} {path[:80]} is not offered here")
        body = b""
        while True:
            m = await receive()
            if m["type"] == "http.disconnect":
                return
            body += m.get("body", b"")
            if len(body) > MAX_BODY:
                return await _say(send, 413, "BAD_REQUEST", "The request is larger than 4 MB. Send it in parts.")
            if not m.get("more_body"):
                break
        key = await asyncio.to_thread(_key)
        if not key:
            return await _say(send, 401, "INVALID_KEY", WORDS["signed_out"])
        said = await asyncio.to_thread(state, 9.0)
        if said["state"] == "not_offered":            # (every other refusal is the hub's own, about this call)
            return await _say(send, 503, "SOURCE_UNAVAILABLE", said["words"])
        await self.forward(method, path, scope.get("query_string", b""), body, key, send)

    async def forward(self, method: str, path: str, query: bytes, body: bytes, key: str, send) -> None:
        from bizbuilder import config
        if self.client is None:
            self.client = httpx.AsyncClient(timeout=TIMEOUT)
        url = f"{config.HUB_URL}/v1/datagw{path}" + (f"?{query.decode('latin-1')}" if query else "")
        headers = {"Authorization": f"Bearer {key}", "User-Agent": config.USER_AGENT, "Accept-Encoding": "identity"}
        if method == "POST":
            headers["Content-Type"] = "application/json"
        started = False
        try:
            async with self.client.stream(method, url, content=body or None, headers=headers) as r:
                if r.status_code == 404 and not await _from_gateway(r):
                    forget()                          # the hub has no such route: ask its health page again
                    return await _say(send, 503, "SOURCE_UNAVAILABLE", WORDS["not_offered"])
                await send({"type": "http.response.start", "status": r.status_code, "headers": [
                    (k.encode(), v.encode("latin-1")) for k, v in r.headers.items()
                    if k in PASS_BACK or k.startswith("x-p34-")]})
                started = True
                if r.is_stream_consumed:
                    await send({"type": "http.response.body", "body": r.content})
                    return
                async for chunk in r.aiter_raw():
                    await send({"type": "http.response.body", "body": chunk, "more_body": True})
                await send({"type": "http.response.body", "body": b""})
        except httpx.HTTPError as e:
            if started:
                raise                                 # cut off: the caller must not take a part for the whole
            await _say(send, 502, "SOURCE_UNAVAILABLE", f"{WORDS['unreachable']} ({type(e).__name__})")


async def _from_gateway(r: httpx.Response) -> bool:
    """A 404 of the data gateway names its error; the hub's own for an unknown route does not."""
    await r.aread()
    try:
        return isinstance((r.json().get("error") or {}).get("code"), str)
    except (ValueError, AttributeError):
        return False


async def _say(send, status: int, code: str, detail: str) -> None:
    """The gateway's own shape of an error: the app reads `error.code`."""
    body = json.dumps({"error": {"code": code, "detail": detail}} if status >= 400 else {"ok": True}).encode()
    await send({"type": "http.response.start", "status": status, "headers": [
        (b"content-type", b"application/json"), (b"content-length", str(len(body)).encode())]})
    await send({"type": "http.response.body", "body": body})
