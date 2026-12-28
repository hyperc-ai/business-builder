from __future__ import annotations

import asyncio
import hashlib
import hmac
import ipaddress
import json
import sqlite3
import tempfile
import threading
import time
from typing import Any
from urllib.parse import unquote_to_bytes

import anyio
import httpx
from fastapi import Request
from fastapi.responses import JSONResponse, Response, StreamingResponse
from starlette.background import BackgroundTask

from . import config, db, ugs, ugs_sig

PREFIX = b"/_ugs/"
REFUSAL = "X-HyperC-Ingress-Refusal"
MARK = ("x-hyperc-ingress", "served")
BODY_MAX = ugs.BODY_MAX
CONNECT_S, READ_S = 5.0, 120.0
DROP = {"host", "connection", "keep-alive", "proxy-connection", "transfer-encoding", "te", "trailer", "upgrade",
        "proxy-authorization", "proxy-authenticate", "content-length", "cookie", "authorization", "forwarded",
        "x-real-ip", "x-hyperc-viewer", "x-hyperc-ingress-refusal"}
DROP_PREFIX = ("x-forwarded-", "x-hcb-", "sec-fetch-")
KEEP_HYPERC = set(ugs_sig.SIGNED) | {"x-hyperc-signature"}
DROP_BACK = {"connection", "keep-alive", "transfer-encoding", "te", "trailer", "upgrade", "proxy-authenticate",
             "x-hyperc-ingress-refusal", "x-hyperc-ingress"}
FORWARD_HEADERS = ("x-forwarded-for", "x-real-ip", "forwarded")
MOVED_AWAY = (404, 405)
SPOOL_MEM = 1024 * 1024
SPOOL_DIR = "ugs-spool"
CHUNK = 64 * 1024
INFLIGHT_MAX = 32
REFUSAL_WORDS = {"stopped": "the service is stopped by its owner",
                 "held": "the service stopped after crashing repeatedly — its owner has to start it again",
                 "starting": "the service is starting — try again in a few seconds",
                 "not_running": "the service is not running"}
_inflight = {"n": 0}
_inflight_lock = threading.Lock()

_client: dict[str, Any] = {"loop": None, "http": None}


def refusal_code(r: dict, sid: str, doc: dict) -> str:
    if not r["published"]:
        return "starting" if sid and sid in {*r["service_ids"], *(doc.get("ids") or [])} else "not_running"
    if not r["enabled"]:
        return "stopped"
    if r.get("held"):
        return "held"
    return "starting" if ugs.starting(r) else "not_running"


def probe_paths(r: dict, sid: str, doc: dict) -> set[bytes]:
    v = (r.get("hub") or {}).get(sid)
    hub = v.get("health_path") if isinstance(v, dict) and isinstance(v.get("health_path"), str) else None
    return {(doc.get("health") or "/health").encode(), (hub or "/health").encode()}


def _http() -> httpx.AsyncClient:
    """The ingress's client, one per event loop (its pooled connections belong to the loop that opened them: a test's loops, a restarted server's)."""
    loop = asyncio.get_running_loop()
    if _client["http"] is None or _client["loop"] is not loop:
        _client.update(loop=loop, http=httpx.AsyncClient(
            timeout=httpx.Timeout(READ_S, connect=CONNECT_S), follow_redirects=False,
            limits=httpx.Limits(max_connections=64, max_keepalive_connections=16)))
    return _client["http"]


def wanted(path: str) -> bool:
    """Whether the gate hands this (decoded) path to the ingress: `/_ugs` itself or anything under it."""
    return path == "/_ugs" or path.startswith("/_ugs/")


def _norm(host: str) -> str:
    h = (host or "").strip()
    if h.lower().startswith("::ffff:"):
        h = h[7:]
    try:
        return str(ipaddress.ip_address(h))
    except ValueError:
        return h


def peer_ok(request: Request) -> bool:
    """The TCP peer is the gateway (config.UGS_GATEWAY_PEERS) and nothing forwarded an address."""
    if any(request.headers.get(h) for h in FORWARD_HEADERS):
        return False
    client = request.scope.get("client")
    host = _norm(client[0]) if client else ""
    return bool(host) and host in {_norm(p) for p in config.UGS_GATEWAY_PEERS}


def path_problem(raw: bytes) -> str | None:
    if not isinstance(raw, (bytes, bytearray)):
        return "bad_path"
    raw = bytes(raw)
    low = raw.lower()
    if any(c in raw for c in (b"\x00", b"\r", b"\n")) or any(e in low for e in (b"%00", b"%0d", b"%0a")):
        return "bad_path"
    path = raw.split(b"?", 1)[0]
    if b"\\" in path or b"%2f" in path.lower() or b"%5c" in path.lower():
        return "bad_path"
    for seg in path.split(b"/"):
        dec = unquote_to_bytes(seg)
        if dec in (b".", b"..") or seg in (b".", b".."):
            return "bad_path"
        if b"/" in dec or b"\\" in dec or b"\x00" in dec:
            return "bad_path"
    return None


def not_found() -> Response:
    return JSONResponse({"detail": "Not Found"}, status_code=404, headers={REFUSAL: "not_gateway"})


def refuse(status: int, code: str, message: str, headers: dict | None = None) -> Response:
    return JSONResponse({"detail": {"code": code, "message": message}}, status_code=status,
                        headers={REFUSAL: code, "Cache-Control": "no-store", **(headers or {})})


def _log(request_id: str, local: str, h: dict, method: str, path: str) -> bool:
    """Record the request id — False when it was seen before (a replay)."""
    row = {"request_id": request_id, "ts": time.time(), "local_name": local,
           "service_id": h.get("x-hyperc-service", "")[:60], "account_id": h.get("x-hyperc-account", "")[:20],
           "username": h.get("x-hyperc-user", "")[:60], "method": method, "path": path[:500]}
    with db._write_lock:
        conn = db.connect()
        try:
            cur = conn.execute(f"INSERT OR IGNORE INTO ugs_ingress_log ({','.join(row)}) "
                               f"VALUES ({','.join('?' * len(row))})", tuple(row.values()))
            conn.commit()
        except sqlite3.Error:
            conn.rollback()
            raise
    return cur.rowcount == 1


def _logged(request_id: str, status: int, ms: int) -> None:
    db.x("UPDATE ugs_ingress_log SET status=?, ms=? WHERE request_id=?", (status, ms, request_id))


def sign_digest(secret: str, method: str, raw_path_qs: str, headers: dict, content_type: str, body_hex: str) -> str:
    low = {k.lower(): v for k, v in headers.items()}
    fields = [low.get(h, "") for h in ugs_sig.SIGNED] + [method.upper(), raw_path_qs, content_type or "", body_hex]
    canon = (ugs_sig.VERSION + "\n" + json.dumps(fields, separators=(",", ":"), ensure_ascii=True)).encode()
    return f"{ugs_sig.VERSION}={hmac.new(secret.encode('ascii'), canon, hashlib.sha256).hexdigest()}"


def verify_digest(secret: str, method: str, raw_path_qs: str, headers: dict, content_type: str, body_hex: str, *,
                  now: float | None = None) -> str | None:
    """ugs_sig.verify_request over the body's digest: None when valid, else `missing`, `stale` or `bad_signature`."""
    low = {k.lower(): v for k, v in headers.items()}
    sig, ts = low.get("x-hyperc-signature", ""), low.get("x-hyperc-timestamp", "")
    if not sig or not ts:
        return "missing"
    try:
        if abs((time.time() if now is None else now) - int(ts)) > ugs_sig.WINDOW_S:
            return "stale"
    except ValueError:
        return "stale"
    want = sign_digest(secret, method, raw_path_qs, low, content_type, body_hex)
    return None if hmac.compare_digest(want, sig) else "bad_signature"


def _admit() -> bool:
    with _inflight_lock:
        if _inflight["n"] >= INFLIGHT_MAX:
            return False
        _inflight["n"] += 1
        return True


def _release() -> None:
    with _inflight_lock:
        _inflight["n"] = max(0, _inflight["n"] - 1)


def _spool():
    d = config.HOME / SPOOL_DIR
    d.mkdir(parents=True, exist_ok=True)
    return tempfile.SpooledTemporaryFile(max_size=SPOOL_MEM, dir=str(d))


async def serve(request: Request) -> Response:
    t0 = time.monotonic()
    raw: bytes = request.scope.get("raw_path") or request.scope["path"].encode()
    raw = raw.split(b"?", 1)[0]
    if not raw.startswith(PREFIX):
        return not_found()
    query: bytes = request.scope.get("query_string") or b""
    why = path_problem(raw) or (path_problem(b"/?" + query) if query else None)
    if why:
        return refuse(400, why, "the path has a . or .. segment, an encoded slash or a control character")
    local_b, sep, rest = raw[len(PREFIX):].partition(b"/")
    try:
        local = local_b.decode("ascii")
    except UnicodeDecodeError:
        local = ""
    if not sep or not ugs.valid_local(local):
        return refuse(404, "unknown_service", "no such service here")
    r = await anyio.to_thread.run_sync(ugs.row, local)
    if not r:
        return refuse(404, "unknown_service", "no such service here")
    h = {k.lower(): v for k, v in request.headers.items()}
    doc = await anyio.to_thread.run_sync(ugs.read_manifest, local)
    if not r["published"] and h.get("x-hyperc-service", "") in set(r["service_ids"]) | set(doc.get("ids") or []):
        ugs.sync_soon(local)
    if not r["published"] or not ugs.live(local) or not r.get("port") or r["state"] not in ("running", "starting"):
        code = refusal_code(r, h.get("x-hyperc-service", ""), doc)
        return refuse(503, code, REFUSAL_WORDS[code], {"Retry-After": "5" if code == "starting" else "60"})
    if h.get("x-hyperc-service", "") not in {*r["service_ids"], *(doc.get("ids") or []), *ugs.pending_ids(r)}:
        ugs.sync_soon(local)
        return refuse(403, "wrong_service", "this service does not serve that id")
    probe = h.get("x-hyperc-via", "") == "probe"
    if probe and (request.method not in ("GET", "HEAD") or query or b"/" + rest
                  not in probe_paths(r, h.get("x-hyperc-service", ""), doc)):
        return refuse(403, "probe_path", "a health probe reaches the health path only")
    moved = probe and b"/" + rest != (doc.get("health") or "/health").encode()
    if not _admit():
        return refuse(503, "busy", "the service is busy — try again in a few seconds", {"Retry-After": "5"})
    spool, served = None, False
    try:
        spool = _spool()
        digest, size = hashlib.sha256(), 0
        async for chunk in request.stream():
            size += len(chunk)
            if size > BODY_MAX:
                return refuse(413, "too_large", f"the body is over {BODY_MAX // (1024 * 1024)} MB")
            digest.update(chunk)
            spool.write(chunk)
        target = b"/" + rest + (b"?" + query if query else b"")
        target_s = target.decode("latin-1")
        if not h.get("x-hyperc-signature") or not h.get("x-hyperc-timestamp"):
            return refuse(401, "missing", "the request is not signed")
        secret = await anyio.to_thread.run_sync(ugs.secret_for, local, h.get("x-hyperc-key-gen", ""))
        if not secret:
            try:
                newer = int(h.get("x-hyperc-key-gen", "0")) > int(r["secret_gen"] or 0)
            except ValueError:
                newer = False
            if newer:
                threading.Thread(target=ugs.refetch_secret, args=(local,), daemon=True,
                                 name=f"ugs-refetch-{local}").start()
            return refuse(401, "stale_key", "the signing key's generation is not this service's")
        bad = verify_digest(secret, request.method, target_s, h, h.get("content-type", ""), digest.hexdigest())
        if bad:
            return refuse(401, bad, "the request's signature does not verify")
        rid = h.get("x-hyperc-request-id", "")
        if not ugs.REQUEST_ID_RE.match(rid):
            return refuse(401, "missing", "no request id")
        if not await anyio.to_thread.run_sync(_log, rid, local, h, request.method, target_s.split("?", 1)[0]):
            return refuse(409, "replay", "this request was already received")
        fwd = {}
        for k, v in request.headers.items():
            lk = k.lower()
            if lk in DROP or lk.startswith(DROP_PREFIX):
                continue
            if lk.startswith("x-hyperc-") and lk not in KEEP_HYPERC:
                continue
            fwd[k] = v
        spool.seek(0)
        if size <= SPOOL_MEM:
            content: Any = spool.read()
        else:
            fwd["Content-Length"] = str(size)

            async def content_iter(f=spool):
                while True:
                    chunk = f.read(CHUNK)
                    if not chunk:
                        return
                    yield chunk
            content = content_iter()
        client = _http()
        try:
            req = client.build_request(request.method, f"http://127.0.0.1:{int(r['port'])}{target_s}", headers=fwd,
                                       content=content)
            resp = await client.send(req, stream=True)
        except httpx.TimeoutException:
            await anyio.to_thread.run_sync(_logged, rid, 504, int((time.monotonic() - t0) * 1000))
            return refuse(504, "timeout", "the service did not answer in time")
        except httpx.HTTPError:
            await anyio.to_thread.run_sync(_logged, rid, 503, int((time.monotonic() - t0) * 1000))
            if ugs.starting(r):
                return refuse(503, "starting", REFUSAL_WORDS["starting"], {"Retry-After": "5"})
            return refuse(503, "not_running", "the service did not answer", {"Retry-After": "60"})
        await anyio.to_thread.run_sync(_logged, rid, resp.status_code, int((time.monotonic() - t0) * 1000))
        if moved and resp.status_code in MOVED_AWAY:
            await resp.aclose()
            return refuse(403, "probe_path", "the health check moved: HyperC probes the new path once the member "
                                             "confirms the move")
        back = [(k, v) for k, v in resp.headers.multi_items() if k.lower() not in DROP_BACK] + [MARK]

        state = {"open": True}

        async def finish(f=spool):
            if not state["open"]:
                return
            state["open"] = False
            try:
                await resp.aclose()
            finally:
                f.close()
                _release()

        async def body_iter():
            try:
                async for chunk in resp.aiter_raw():
                    yield chunk
            except httpx.HTTPError:
                return
            finally:
                await finish()

        out = StreamingResponse(body_iter(), status_code=resp.status_code, background=BackgroundTask(finish))
        out.raw_headers = [(k.lower().encode("latin-1"), v.encode("latin-1")) for k, v in back]
        served = True
        return out
    finally:
        if not served:
            if spool is not None:
                spool.close()
            _release()
