from __future__ import annotations

import json as _json
import threading
import time
from typing import Any

import httpx
from fastapi import HTTPException

from . import account, config

HEALTH_TTL_S = 600
HEALTH_DOWN_TTL_S = 60
HEALTH_GOOD_KEEP_S = 86400
ERROR_BODY_MAX = 65_536

_NOT_SENT = (httpx.ConnectError, httpx.ConnectTimeout, httpx.PoolTimeout, httpx.UnsupportedProtocol)


class HubDown(Exception):
    """The hub did not take the request."""

    def __init__(self, message: str, maybe_received: bool = False, missing: bool = False):
        super().__init__(message)
        self.maybe_received = maybe_received
        self.missing = missing


class HubError(HTTPException):

    def __init__(self, status: int, code: str, message: str, data: Any = None):
        super().__init__(status, message or code or f"the hub answered {status}")
        self.status, self.code, self.message, self.data = status, code, message, data

    def __str__(self) -> str:
        return f"hub {self.status} {self.code or ''} {self.message or ''}".strip()


_lock = threading.Lock()
_http: httpx.Client | None = None
_transport: httpx.BaseTransport | None = None
_health: dict[str, Any] = {"at": 0.0, "doc": None, "fail": None, "last": {}, "last_at": 0.0,
                           "store": False, "data": {}, "good": {}, "good_at": 0.0,
                           "value": {"store": False, "sales": False, "payments": False, "unreachable": False}}


def set_transport(transport: httpx.BaseTransport | None) -> None:
    """Tests: every call goes to `transport` (httpx.MockTransport) — None restores the network."""
    global _http, _transport
    with _lock:
        if _http is not None:
            _http.close()
        _http, _transport = None, transport
        _health.update(at=0.0, store=False)


def _client() -> httpx.Client:
    global _http
    with _lock:
        if _http is None:
            _http = httpx.Client(timeout=httpx.Timeout(30, connect=10), transport=_transport)
        return _http


def key() -> str:
    k = account.p34_key()
    return k if k and not account.is_free_key(k) else ""


_member_key = key


def _detail(data: Any) -> tuple[str, str]:
    """(code, message) of a hub answer's `detail`: the store's {code, message}, or an older route's plain text."""
    d = data.get("detail") if isinstance(data, dict) else None
    if isinstance(d, dict):
        return str(d.get("code") or ""), str(d.get("message") or "")
    if isinstance(d, str):
        return "", d
    return "", ""


def _raise_for(r: httpx.Response, data: Any) -> None:
    code, message = _detail(data)
    if code:
        raise HubError(r.status_code, code, message, data)
    if r.status_code >= 500:
        raise HubDown(f"HyperC's hub answered {r.status_code}", maybe_received=r.status_code in (500, 504))
    if r.status_code == 404 and message == "Not Found":
        raise HubDown("HyperC's hub has no such route yet", missing=True)
    if r.status_code >= 400:
        raise HubError(r.status_code, "no_account" if r.status_code == 401 else "", message, data)


def call(method: str, path: str, *, json: Any = None, params: dict | None = None, timeout: float = 20,
         content: bytes | None = None, stream: bool = False, key: str | None = None,
         headers: dict | None = None) -> httpx.Response:
    k = _member_key() if key is None else key
    h = {"User-Agent": config.USER_AGENT, **(headers or {})}
    if k:
        h["Authorization"] = f"Bearer {k}"
    c = _client()
    try:
        req = c.build_request(method, f"{config.HUB_URL}{path}", json=json, params=params, content=content,
                              headers=h, timeout=timeout)
        r = c.send(req, stream=stream)
    except httpx.HTTPError as e:
        raise HubDown(f"HyperC's hub is unreachable ({type(e).__name__})",
                      maybe_received=not isinstance(e, _NOT_SENT)) from None
    if r.status_code < 400:
        return r
    try:
        if stream:
            body = b""
            for chunk in r.iter_bytes():
                body += chunk
                if len(body) > ERROR_BODY_MAX:
                    break
        else:
            body = r.content
    except httpx.HTTPError:
        body = b""
    finally:
        if stream:
            r.close()
    try:
        data = _json.loads(body.decode("utf-8", "replace")) if body else None
    except ValueError:
        data = None
    _raise_for(r, data)
    raise HubDown(f"HyperC's hub answered {r.status_code}", maybe_received=True)


def said(e: Exception, n: int = 600) -> str:
    if not isinstance(e, HubError):
        return ""
    d = e.data.get("detail") if isinstance(e.data, dict) else None
    errs = d.get("errors") if isinstance(d, dict) and isinstance(d.get("errors"), list) else []
    for x in [*errs, e.message]:
        if isinstance(x, str) and x.strip():
            return " ".join(x.split())[:n]
    return ""


def json_of(r: httpx.Response) -> dict:
    """The JSON object a 2xx answer carries — HubDown(maybe_received) when it is not one."""
    try:
        data = r.json()
    except ValueError:
        data = None
    if not isinstance(data, dict):
        raise HubDown("HyperC's hub sent an unreadable answer", maybe_received=True)
    return data


def _ask_health() -> None:
    now = time.time()
    doc: dict | None = None
    status: int | None = None
    try:
        doc = json_of(call("GET", "/health", timeout=8, key=""))
    except HubDown:
        pass
    except HubError as e:
        status = e.status
    if doc is not None:
        store = doc.get("store") is True
        data = doc if store else {}
        _health.update(at=now, doc=doc, fail=None, last=doc, last_at=now, store=store, data=data, good=data,
                       good_at=now, value={"store": store, "sales": doc.get("store_sales") is True,
                                           "payments": doc.get("payments") is True, "unreachable": False})
        return
    good = _health["good"] if now - _health["good_at"] < HEALTH_GOOD_KEEP_S else {}
    unreachable = status is None or status in (408, 429) or status >= 500
    _health.update(at=now, doc=None, fail={"status": status}, store=False, data={**good, "down": True},
                   value={"store": False, "sales": False, "payments": False, "unreachable": unreachable})


def health_state(force: bool = False) -> dict:
    failed = bool(_health.get("fail")) or bool((_health.get("data") or {}).get("down"))
    ttl = HEALTH_DOWN_TTL_S if failed else HEALTH_TTL_S
    if force or time.time() - float(_health.get("at") or 0.0) >= ttl:
        _ask_health()
    return _health


def health_doc(force: bool = False) -> dict:
    h = health_state(force)
    if h.get("doc") is not None:
        return dict(h["doc"])
    last = h.get("last") if time.time() - float(h.get("last_at") or 0.0) < HEALTH_GOOD_KEEP_S else None
    return {**(last or {}), "down": True}


_SCALARS = (bool, int, float, str)


def features(force: bool = False, *, ask: bool = True) -> dict:
    if ask:
        doc = health_doc(force)
    else:
        doc = _health.get("doc") or (_health.get("last") if time.time() - float(_health.get("last_at") or 0.0)
                                     < HEALTH_GOOD_KEEP_S else None) or {}
    f = doc.get("features")
    if not isinstance(f, dict):
        return {}
    return {str(k)[:64]: (v[:64] if isinstance(v, str) else v) for k, v in f.items()
            if isinstance(k, str) and isinstance(v, _SCALARS)}


def feature(name: str, force: bool = False) -> Any:
    return features(force).get(name)


def has(name: str, force: bool = False) -> bool:
    v = feature(name, force)
    if isinstance(v, str):
        return v.strip().lower() not in ("", "off", "0", "false", "no", "none")
    return bool(v)


def store_available(force: bool = False) -> bool:
    return bool(health_state(force)["store"])
