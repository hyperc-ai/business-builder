"""The second listener, on 127.0.0.1 and its own thread: the model router and the data gateway bridge.

It is apart from the app because the app calls it (a request that waits for its own server can wait for ever). The router
takes a bearer. The bridge cannot ask for one, because the app calls the data gateway without: its address starts with a
random path instead, new at every start. The router's address goes into error texts a member reads and sends on, so there
is no secret in it."""
from __future__ import annotations

import re
import secrets
import socket
import sys
import threading
import time

from . import peers, shared

_running: dict = {"server": None, "thread": None, "port": None}


def bind(port: int) -> socket.socket:
    """A listening address of ours, kept from here on. Port 0: any free one."""
    s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    try:
        if sys.platform == "win32":
            s.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)       # (REUSEADDR would share it there)
        else:
            s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        s.bind(("127.0.0.1", port))
    except BaseException:
        s.close()
        raise
    return s


def address(path: str) -> str:
    return f"http://127.0.0.1:{_running['port']}/{path}"


def unnamed(text: str) -> str:
    """`text` without this gateway's addresses: they say nothing to the member, and the bridge's is a key."""
    if "://127.0.0.1:" not in text:
        return text
    # (Codex: "..., url: http://...", httpx: "... for url 'http://...'")
    text = re.sub(rf"(?:, url: | for url ')http://127\.0\.0\.1:{_running['port']}/[^\s'\"\\]*'?", "", text)
    return text.replace(shared.gateway_secrets()["path"], "[hidden]")


class Gateway:
    """ASGI: /llm/... to the router, /p34/... to the P34 on this computer, /<secret>/datagw/... to the bridge, nothing else."""

    def __init__(self, secret: str, router, bridge, p34):
        self.secret, self.router, self.bridge, self.p34 = secret, router, bridge, p34

    async def __call__(self, scope, receive, send):
        if scope["type"] == "lifespan":
            try:
                return await self.router(scope, receive, send)      # (the router's own start and stop, when it has one)
            finally:
                await self.bridge.close()
        if scope["type"] != "http":
            return await send({"type": "websocket.close", "code": 1008})
        host = next((v for k, v in scope["headers"] if k == b"host"), b"").decode("latin-1").split(":")[0]
        # (a name that points to 127.0.0.1 is how a web page would get in: only the number is taken)
        if host != "127.0.0.1":
            return await _nothing(send)
        raw = (scope.get("raw_path") or scope["path"].encode()).decode("latin-1")
        if raw.startswith("/llm/"):
            return await self.router(scope, receive, send)
        if raw.startswith("/p34/"):
            return await self.p34(scope, receive, send)
        _, said, rest = (raw.split("/", 2) + ["", ""])[:3]
        if rest.startswith("datagw/") and secrets.compare_digest(said.encode(), self.secret.encode()):
            return await self.bridge({**scope, "raw_path": rest[len("datagw"):].encode("latin-1")}, receive, send)
        return await _nothing(send)


async def _nothing(send) -> None:
    await send({"type": "http.response.start", "status": 404, "headers": [(b"content-length", b"0")]})
    await send({"type": "http.response.body", "body": b""})


def start(sock: socket.socket) -> None:
    """Serve on `sock` from now on. Raises when it does not come up."""
    import uvicorn

    from . import datagw
    from .p34_local.api import app as p34
    from .models.router import app as router          # (a missing part of the package fails the start, loudly)
    _running["port"] = sock.getsockname()[1]
    app = peers.Mine(Gateway(shared.gateway_secrets()["path"], router, datagw.Bridge(), p34))
    server = uvicorn.Server(uvicorn.Config(app, log_config=None, access_log=False, timeout_graceful_shutdown=3,
                                           proxy_headers=False, server_header=False))
    t = threading.Thread(target=server.run, kwargs={"sockets": [sock]}, daemon=True, name="community-gateway")
    t.start()
    end = time.monotonic() + 20
    while not server.started:
        if not t.is_alive() or time.monotonic() > end:
            raise RuntimeError("the gateway on this computer did not start")
        time.sleep(0.02)
    _running.update(server=server, thread=t)


def stop(wait: float = 4.0) -> None:
    server, t = _running["server"], _running["thread"]
    if server is not None:
        server.should_exit = True
        t.join(wait)
    _running.update(server=None, thread=None)
