"""Which addresses the router may call for the member's own models, and the clients that call them.

A base URL is https://, or http:// on this computer or a private network: a key never crosses the internet in the
clear. The app's own port and the gateway's are refused: through them an answer could reach the app's API or loop.
The name is resolved again for every connection, every address it gives is checked, and the connection goes to the
address that was checked, so a name that changes its mind after it was saved gets nowhere. Redirects are not
followed: the key would go along."""
from __future__ import annotations

import asyncio
import ipaddress
import os
import re
import socket
import ssl
import urllib.parse
import urllib.request
import weakref

import httpx

CONNECT_S = 10
READ_S = 900                    # a local model may read a long prompt for minutes before its first word
CGNAT = ipaddress.ip_network("100.64.0.0/10")           # private overlay networks hand these out
METADATA = {ipaddress.ip_address("fd00:ec2::254"), ipaddress.ip_address("169.254.169.254")}


class Refused(ValueError):
    """An address the router will not call; the text is for the member."""


def _plain(ip: str) -> ipaddress.IPv4Address | ipaddress.IPv6Address:
    a = ipaddress.ip_address(ip.split("%", 1)[0])
    if isinstance(a, ipaddress.IPv6Address):
        inner = a.ipv4_mapped or a.sixtofour or (ipaddress.ip_address(int(a) & 0xFFFFFFFF)
                                                 if a in ipaddress.ip_network("64:ff9b::/96") else None)
        return inner or a
    return a


def is_private(a: ipaddress.IPv4Address | ipaddress.IPv6Address) -> bool:
    return a.is_loopback or a.is_private or (a.version == 4 and a in CGNAT)


def own_ports() -> set[int]:
    """The app's port and the gateway's: from the environment host.py sets, and from ports.json."""
    from bizbuilder import config

    from .. import shared
    out = {int(config.PORT)}
    for raw in (os.environ.get("HCB_PORT"), urllib.parse.urlsplit(os.environ.get("P34_WS_DATAGW_URL") or "").netloc
                .rpartition(":")[2]):
        if raw and raw.isdigit():
            out.add(int(raw))
    saved = shared.read_json("ports.json", {})
    out |= {v for v in (saved.values() if isinstance(saved, dict) else []) if isinstance(v, int)}
    return out


def check_ip(ip: str, scheme: str, port: int) -> str:
    """The address itself, or Refused."""
    a = _plain(ip)
    if a.is_unspecified or a.is_multicast or a.is_link_local or a in METADATA or \
            (a.is_reserved and not a.is_loopback):
        raise Refused(f"{a} is not an address a model server can have. Use the server's own address.")
    if scheme == "http" and not is_private(a):
        raise Refused("This address is on the internet, so it must start with https://. Over http:// your key and "
                      "your robots' work could be read on the way.")
    if a.is_loopback and port in own_ports():
        raise Refused(f"Port {port} is Business Builder's own. Enter the port of your model server.")
    return ip


def split(url: str) -> tuple[str, str, int]:
    """(scheme, host, port) of a checked URL text, or Refused."""
    try:
        u = urllib.parse.urlsplit(url)
        port = u.port
    except ValueError:
        raise Refused("That is not a web address. It looks like https://example.com/v1") from None
    if u.scheme not in ("http", "https") or not u.hostname:
        raise Refused("The address must start with https:// (or http:// for a server on this computer or your own "
                      "network).")
    if u.username or u.password or u.query or u.fragment or re.search(r"[\s\\\x00-\x1f\x7f]", url):
        raise Refused("Leave the key, the user name and anything after ? out of the address. The key has its own "
                      "field.")
    return u.scheme, u.hostname, port or (443 if u.scheme == "https" else 80)


def clean_url(url: str) -> str:
    """The base URL as it is kept: no trailing slash, no endpoint name at its end; its host resolved and checked once
    now, so a mistake is said while the member looks. A name that does not resolve now is kept: a server at home may
    be off."""
    url = str(url or "").strip().rstrip("/")
    for tail in ("/chat/completions", "/responses", "/messages", "/models"):
        if url.endswith(tail):
            url = url[:-len(tail)].rstrip("/")
    if len(url) > 300:
        raise Refused("That address is too long.")
    scheme, host, port = split(url)
    try:
        found = {r[4][0] for r in socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)}
    except (OSError, UnicodeError):
        found = set()
    for ip in found:
        check_ip(ip, scheme, port)
    return url


def _proxy_for(scheme: str, host: str) -> str | None:
    """The member's own proxy for a remote host, as the rest of the app uses it; never for a local address."""
    if urllib.request.proxy_bypass(host):
        return None
    got = urllib.request.getproxies()
    p = got.get(scheme) or got.get("all")
    return p if p and p.startswith(("http://", "https://")) else None


async def lookup(host: str, port: int) -> list[str]:
    got = await asyncio.get_running_loop().getaddrinfo(host, port, type=socket.SOCK_STREAM)
    return list(dict.fromkeys(i[4][0] for i in got))


class Guarded(httpx.AsyncBaseTransport):
    """Connects one provider's host, to an address checked for this very connection. The TLS name and the Host header
    stay the member's: only the place the bytes go to is pinned."""

    def __init__(self) -> None:
        self._ctx: ssl.SSLContext | None = None
        self._pools: dict[str, httpx.AsyncHTTPTransport] = {}

    def _pool(self, scheme: str, proxy: str | None) -> httpx.AsyncHTTPTransport:
        k = proxy or ""
        if k not in self._pools:
            if self._ctx is None and scheme == "https":
                self._ctx = httpx.create_ssl_context(trust_env=True)
            self._pools[k] = httpx.AsyncHTTPTransport(
                verify=self._ctx or True, proxy=proxy, trust_env=False,
                limits=httpx.Limits(max_connections=64, max_keepalive_connections=8, keepalive_expiry=30))
        return self._pools[k]

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        scheme, host = request.url.scheme, request.url.host
        port = request.url.port or (443 if scheme == "https" else 80)
        proxy = None
        try:
            literal = str(ipaddress.ip_address(host))
        except ValueError:
            literal = ""
            proxy = _proxy_for(scheme, host) if scheme == "https" else None
        try:
            addrs = await lookup(host, port)
        except (OSError, UnicodeError) as e:
            if not proxy:
                raise httpx.ConnectError(f"the name {host} was not found") from e
            addrs = []
        try:
            for ip in addrs:
                check_ip(ip, scheme, port)
        except Refused as e:
            raise httpx.UnsupportedProtocol(str(e)) from e
        pool = self._pool(scheme, proxy)
        if proxy:
            return await pool.handle_async_request(request)
        last: Exception | None = None
        for ip in addrs:                       # localhost is often ::1 first and the server on 127.0.0.1 only
            pinned = httpx.Request(request.method, request.url.copy_with(host=ip), headers=request.headers,
                                   stream=request.stream, extensions={
                                       **request.extensions, **({} if literal else {"sni_hostname": host})})
            try:
                return await pool.handle_async_request(pinned)
            except (httpx.ConnectError, httpx.ConnectTimeout) as e:
                last = e
        raise last or httpx.ConnectError(f"the name {host} has no address")

    async def aclose(self) -> None:
        for p in self._pools.values():
            await p.aclose()
        self._pools.clear()


_clients: "weakref.WeakKeyDictionary[asyncio.AbstractEventLoop, dict[str, httpx.AsyncClient]]" = \
    weakref.WeakKeyDictionary()


def client(pid: str, base_url: str) -> httpx.AsyncClient:
    """This loop's client for one provider. One client per host: two providers behind one address must never share a
    connection whose certificate was checked for the other."""
    mine = _clients.setdefault(asyncio.get_running_loop(), {})
    k = f"{pid} {urllib.parse.urlsplit(base_url).netloc}"
    if k not in mine:
        mine[k] = httpx.AsyncClient(transport=Guarded(), follow_redirects=False, trust_env=False,
                                    timeout=httpx.Timeout(READ_S, connect=CONNECT_S, pool=60))
    return mine[k]


async def close() -> None:
    """Close this loop's clients: for a loop that lives for one job (api.py)."""
    for c in _clients.pop(asyncio.get_running_loop(), {}).values():
        await c.aclose()
