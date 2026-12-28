"""Who may use the app on this computer: this account only, and no other page around it.

Other people who use the same computer are refused: the app trusts whoever reaches it on 127.0.0.1, and that is every
account of the machine. And no page may show the app in a frame, where it could lay its own picture over the app's
buttons and let the member press them: every page says so (`unframed`).

The kernel says who opened a connection (/proc/net/tcp has the owner's user id; on Windows our layer makes that table,
winposix/procfs.py). It is read once per connection. Where it cannot be read (macOS, a hardened /proc) nobody is
refused: the app then works as it did."""
from __future__ import annotations

import ipaddress
import json
import os
import sys

NET = "/proc/net"
LISTEN = "0A"
WORDS = "This app belongs to another user of this computer. Start your own copy of Business Builder."


def _hex(host: str) -> set[str]:
    """The ways /proc/net/tcp and tcp6 write an address: 32-bit words, each in the machine's byte order."""
    try:
        ip = ipaddress.ip_address(host)
    except ValueError:
        return set()

    def words(b: bytes) -> str:
        return "".join((b[i:i + 4][::-1] if sys.byteorder == "little" else b[i:i + 4]).hex()
                       for i in range(0, len(b), 4)).upper()
    if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped:
        ip = ip.ipv4_mapped
    if isinstance(ip, ipaddress.IPv4Address):
        return {words(ip.packed), words(ipaddress.IPv6Address("::ffff:" + str(ip)).packed)}
    return {words(ip.packed)}


def foreign(client: tuple[str, int], server: tuple[str, int]) -> bool:
    """The connection client -> server was opened by somebody else, or by nobody who can still be named (a caller that
    hung up at once has no answer to lose). False whenever the kernel's table does not show our own side of it."""
    if not hasattr(os, "getuid"):
        return False
    me = [f"{a}:{int(client[1]):04X}" for a in _hex(client[0])]
    it = [f"{a}:{int(server[1]):04X}" for a in _hex(server[0])]
    port = f":{int(server[1]):04X}"
    seen_us = False
    for name in ("tcp", "tcp6"):
        try:
            with open(f"{NET}/{name}", encoding="ascii", errors="replace") as fh:
                rows = fh.read().splitlines()[1:]
        except OSError:
            continue
        for row in rows:
            f = row.split()
            if len(f) < 10:
                continue
            if f[3] == LISTEN and f[1].endswith(port):
                seen_us = True
            if f[1] in me and f[2] in it and f[9] != "0":
                return f[7] != str(os.getuid())
    return seen_us


def unframed(send):
    """`send` of an answer: a page gets the headers that forbid a frame, unless it has its own."""
    async def out(m):
        if m["type"] == "http.response.start":
            have = [(k.lower(), v.lower()) for k, v in m.get("headers") or ()]
            if any(k == b"content-type" and v.startswith((b"text/html", b"application/xhtml", b"image/svg")) for k, v in have):
                more = []
                if not any(k == b"x-frame-options" for k, _ in have):
                    more.append((b"x-frame-options", b"DENY"))
                if not any(k == b"content-security-policy" and b"frame-ancestors" in v for k, v in have):
                    more.append((b"content-security-policy", b"frame-ancestors 'none'"))
                m = {**m, "headers": [*(m.get("headers") or ()), *more]}
        await send(m)
    return out


class Mine:
    """ASGI: only this user's own connections pass. One look per connection, kept by the client's port. uvicorn hands
    every request of a connection the same address object, and another connection from that port has its own."""

    def __init__(self, app):
        self.app = app
        self.known: dict[int, tuple[object, bool]] = {}

    def refused(self, scope) -> bool:
        client, server = scope.get("client"), scope.get("server")
        if not client or not server or not client[1] or not server[1]:
            return False
        had = self.known.get(client[1])
        if had is not None and had[0] is client:
            return had[1]
        try:
            no = foreign(client, server)
        except Exception:  # noqa: BLE001 - a table we cannot make sense of is no reason to lock the member out
            no = False
        if len(self.known) > 4096:
            self.known.clear()
        self.known[client[1]] = (client, no)
        return no

    async def __call__(self, scope, receive, send):
        if scope["type"] not in ("http", "websocket") or not self.refused(scope):
            return await self.app(scope, receive, unframed(send) if scope["type"] == "http" else send)
        if scope["type"] == "websocket":
            await receive()
            return await send({"type": "websocket.close", "code": 1008})
        body = json.dumps({"detail": WORDS}).encode()
        await send({"type": "http.response.start", "status": 403, "headers": [
            (b"content-type", b"application/json"), (b"content-length", str(len(body)).encode())]})
        await send({"type": "http.response.body", "body": body})
