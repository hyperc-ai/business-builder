"""The routes below /p34/ of the gateway: P34's own, as far as the app needs them for a fit (DESIGN.md section 11).

Two rules hold the app's bookkeeping together. A request is read to its end before anything is answered: an earlier answer looks like a
lost connection, and the app then holds the business because the fit might be running. And 503 is the only answer that means "nothing was
taken, try again"."""
from __future__ import annotations

import asyncio
import json
import os
import pathlib
import secrets
import shutil
import sys

from .. import shared
from . import result, service, sessions

NOT_FOUND = b'{"detail":"Not Found"}'                 # (the app reads exactly this as "not offered here")
ROOM = 300 << 20                                      # what stays free on the disk


async def app(scope, receive, send) -> None:
    path = (scope.get("raw_path") or scope["path"].encode()).decode("latin-1").removeprefix("/p34/")
    version, _, rest = path.partition("/")
    method, rest = scope["method"], rest.rstrip("/")
    ours = version in ("v1", "v2")
    post = ours and method == "POST" and (rest == "validate" or rest == "fit" and version == "v2")
    if not _allowed(scope):
        await _read(receive)
        return await _say(send, 401, {"detail": "This address belongs to the app on this computer."})
    if post:
        return await _post(scope, rest, receive, send)
    if not await _read(receive):
        return
    if ours and method == "GET" and rest in ("", "models"):
        return await _say(send, 200, {"api_version": "v2", "models": list(service.MODELS)})
    if ours and method == "GET" and rest == "health":
        return await _say(send, 200, {"ok": service.ready(), **service.state()})
    what, _, sid = rest.partition("/")
    if ours and method == "GET" and what == "result" and sid:
        doc = await asyncio.to_thread(service.document, sid)
        return await _say(send, 200, doc) if doc else await _say(send, 404, {"detail": "no such session"})
    if ours and method == "DELETE" and what == "session" and sid:
        stopped = await asyncio.to_thread(service.cancel, sid)
        return await _say(send, 200, {"ok": True, "session_id": sid, "canceled": {"grounding": False, "calculation": stopped}})
    await _raw(send, 404, NOT_FOUND)


def _allowed(scope) -> bool:
    said = next((v for k, v in scope["headers"] if k == b"authorization"), b"")
    return secrets.compare_digest(said, f"Bearer {shared.gateway_secrets()['p34']}".encode())


async def _read(receive, take=None) -> bool:
    """The whole body, each piece given to `take`. False: the caller hung up."""
    while True:
        m = await receive()
        if m["type"] == "http.disconnect":
            return False
        if take is not None and m.get("body"):
            take(m["body"])
        if not m.get("more_body"):
            return True


class _File:
    """The body on the disk. What no longer fits there is read and let go: the caller hears so at the end."""

    def __init__(self, path: pathlib.Path):
        self.path, self.f, self.why = path, None, None
        try:
            self.f = open(path, "xb")
        except OSError as e:
            self.why = e

    def take(self, piece: bytes) -> None:
        if self.why is None:
            try:
                self.f.write(piece)
            except OSError as e:
                self.why = e

    def close(self) -> None:
        try:
            if self.f:
                self.f.close()
        except OSError as e:
            self.why = self.why or e


def _length(scope) -> int:
    try:
        return int(next((v for k, v in scope["headers"] if k == b"content-length"), b"0"))
    except ValueError:
        return 0


async def _post(scope, what: str, receive, send) -> None:
    f = None
    try:
        path = sessions.root() / f"{secrets.token_hex(8)}.part"
        if shutil.disk_usage(path.parent).free < 2 * _length(scope) + ROOM:
            raise service.Busy(service.WORDS["full"])
        f = _File(path)
    except (OSError, service.Busy) as e:              # (read on all the same: see the top)
        if not await _read(receive):
            return
        return await _say(send, 503, {"detail": str(e) if isinstance(e, service.Busy) else service.WORDS["full"]})
    try:
        if not await _read(receive, f.take):
            return
        f.close()
        if f.why is not None:
            raise service.Busy(service.WORDS["full"])
        if what == "validate":
            said = await asyncio.to_thread(service.read, path)
            errors = said.get("refused") or []
            return await _say(send, 200, {"ok": not errors, "errors": errors, "warnings": said.get("warnings") or [],
                                          "counts": said.get("counts") or {}, "report": said.get("report") or {}, "checked": "this computer"})
        gone = asyncio.ensure_future(receive())       # (the next message can only be that the caller hung up)
        try:
            said = await asyncio.to_thread(service.take, path, lambda: not gone.done())
        finally:
            gone.cancel()
        if said.get("refused"):
            return await _say(send, 422, {"detail": " ".join(x["detail"] for x in said["refused"])})
        return await _say(send, 200, result.ack(said))
    except service.Busy as e:
        await _say(send, 503, {"detail": str(e)})
    except Exception as e:  # noqa: BLE001 - nothing was taken, whatever it was
        print(f"the P34 on this computer: {type(e).__name__}: {e}", file=sys.stderr)
        await _say(send, 503, {"detail": service.WORDS["intake"]})
    finally:
        f.close()
        try:
            os.unlink(path)
        except OSError:
            pass


async def _say(send, status: int, doc: dict) -> None:
    await _raw(send, status, json.dumps(doc, ensure_ascii=False).encode())


async def _raw(send, status: int, body: bytes) -> None:
    await send({"type": "http.response.start", "status": status, "headers": [(b"content-type", b"application/json"),
                                                                            (b"content-length", str(len(body)).encode())]})
    await send({"type": "http.response.body", "body": body})
