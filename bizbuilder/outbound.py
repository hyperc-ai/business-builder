from __future__ import annotations

import http.cookiejar
import threading

import httpx

KEEPALIVE_MAX = 20
KEEPALIVE_S = 5.0

_lock = threading.Lock()
_http: httpx.Client | None = None
_transport: httpx.BaseTransport | None = None


def set_transport(transport: httpx.BaseTransport | None) -> None:
    """Tests: every call goes to `transport` (httpx.MockTransport) — None restores the network."""
    global _http, _transport
    with _lock:
        old, _http, _transport = _http, None, transport
    if old is not None:
        old.close()


def client() -> httpx.Client:
    """THE client, made on first use."""
    global _http
    with _lock:
        if _http is None:
            _http = httpx.Client(
                transport=_transport,
                cookies=http.cookiejar.CookieJar(http.cookiejar.DefaultCookiePolicy(allowed_domains=[])),
                limits=httpx.Limits(max_connections=None, max_keepalive_connections=KEEPALIVE_MAX,
                                    keepalive_expiry=KEEPALIVE_S))
        return _http


def get(url: httpx.URL | str, **kw) -> httpx.Response:
    return client().get(url, **kw)


def post(url: httpx.URL | str, **kw) -> httpx.Response:
    return client().post(url, **kw)


def request(method: str, url: httpx.URL | str, **kw) -> httpx.Response:
    return client().request(method, url, **kw)


def stream(method: str, url: httpx.URL | str, **kw):
    return client().stream(method, url, **kw)
