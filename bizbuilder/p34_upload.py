from __future__ import annotations

import base64
import contextlib
import hashlib
import http.client
import json
import os
from pathlib import Path
import ssl
import sys
import time
from urllib.parse import urlsplit

from . import fit_confidence

SLICE = 3 * (1 << 18)
MAX_REPLY = 8 << 20


def durable_json(path: Path, value: dict, default=None) -> None:
    """`value` written as JSON to `path` atomically and flushed to disk (the file and its directory entry)."""
    tmp = path.with_suffix(".tmp")
    with tmp.open("w") as f:
        json.dump(value, f, ensure_ascii=False, default=default)
        f.flush()
        os.fsync(f.fileno())
    os.replace(tmp, path)
    fd = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


PAID = {"/fit": "session_id", "/context": "context_id"}
UNAVAILABLE = 503
NGINX_REFUSED = "nginx refused the upload itself (its own HTTP 500 page) — P34 never received it"
EARLY_ANSWER_S = 10


def nginx_refused(status: int, raw: bytes) -> bool:
    page = raw[:2000].strip().lower()
    return status == 500 and page.startswith(b"<html") and b"<center>nginx" in page


def _early_refusal(conn: http.client.HTTPConnection) -> bytes | None:
    try:
        conn.sock.settimeout(EARLY_ANSWER_S)
        response = conn.getresponse()
        raw = response.read(MAX_REPLY + 1)
    except (OSError, http.client.HTTPException):
        return None
    return raw if nginx_refused(response.status, raw) else None


def _heads(manifest: dict) -> list[bytes]:
    return [(b'{"' if i == 0 else b'", "') + json.dumps(name)[1:-1].encode() + b'": "'
            for i, name in enumerate(manifest["files"])]


def _tail(manifest: dict) -> bytes:
    rest = json.dumps(manifest["rest"])
    if not manifest["files"]:
        return rest.encode()
    return b'", ' + rest[1:].encode() if rest != "{}" else b'"}'


CHANGED = "the prepared request changed on disk"
UNPREPARED = "the request was not prepared: only a kept request folder or a menu-only request is sent"


def menu_only(manifest: dict) -> bool:
    return manifest.get("part") == "menu" and list(manifest.get("files") or {}) == ["menus"]


PER_CALL = ("model", "mock", "confidence_correction", "max_updates", "context", "column_notes")


def _shared(manifest: dict) -> dict:
    return {k: v for k, v in (manifest.get("rest") or {}).items() if k not in PER_CALL}


def kept_hashes(manifest: dict, base: str | Path, root: str | Path | None = None) -> dict | None:
    try:
        folder = Path(manifest.get("folder") or base).resolve()
        if root is not None and Path(root).resolve() not in folder.parents:
            return None
        own = load(folder / "manifest.json")
        want = own.get("sha256")
        if not isinstance(want, dict) or not want or manifest.get("sha256") != want:
            return None
        if any(manifest.get(k) != own.get(k) for k in ("version", "request_id")) or _shared(manifest) != _shared(own):
            return None
        sent = {name: Path(path).resolve() for name, path in manifest["files"].items()}
        if sent != {name: Path(path).resolve() for name, path in own["files"].items()}:
            return None
        return want if all(folder in path.parents for path in sent.values()) else None
    except (OSError, ValueError, TypeError, KeyError, AttributeError):
        return None


def refusal(manifest: dict, base: str | Path, opened: dict | None = None,
            root: str | Path | None = None) -> str | None:
    if manifest.get("sha256") is None and menu_only(manifest):
        return None
    if kept_hashes(manifest, base, root) is None:
        return "not its kept folder's own request"
    return changed(manifest, opened)


def resolve(manifest: dict, base: str | Path) -> dict:
    root = Path(base)
    return {**manifest, "files": {name: str(path if Path(path).is_absolute() else root / path)
                                  for name, path in manifest["files"].items()}}


def load(path: str | Path) -> dict:
    """A manifest read from disk, its files resolved against the manifest's folder (`resolve`)."""
    path = Path(path)
    return resolve(json.loads(path.read_text()), path.parent)


def _sha256_of(f) -> str:
    h = hashlib.sha256()
    f.seek(0)
    while raw := f.read(1 << 20):
        h.update(raw)
    f.seek(0)
    return h.hexdigest()


def sha256(path: str | Path) -> str:
    with open(path, "rb") as f:
        return _sha256_of(f)


def open_files(manifest: dict) -> dict:
    opened: dict = {}
    try:
        for name, path in manifest["files"].items():
            opened[name] = open(path, "rb")
    except OSError:
        close_files(opened)
        raise
    return opened


def close_files(opened: dict | None) -> None:
    for f in (opened or {}).values():
        try:
            f.close()
        except OSError:
            pass


def changed(manifest: dict, opened: dict | None = None) -> str | None:
    want = manifest.get("sha256")
    if want is None and menu_only(manifest):
        return None
    if not isinstance(want, dict):
        return "no file hashes"
    for name, path in manifest["files"].items():
        try:
            if not want.get(name):
                return name
            got = _sha256_of(opened[name]) if opened and name in opened else sha256(path)
            if got != want[name]:
                return name
        except OSError:
            return name
    return None


def body(manifest: dict, opened: dict | None = None):
    for head, (name, path) in zip(_heads(manifest), manifest["files"].items()):
        yield head
        if opened and name in opened:
            f = opened[name]
            f.seek(0)
            while raw := f.read(SLICE):
                yield base64.b64encode(raw)
            continue
        with open(path, "rb") as f:
            while raw := f.read(SLICE):
                yield base64.b64encode(raw)
    yield _tail(manifest)


def body_size(manifest: dict, opened: dict | None = None) -> int:
    """The body's length in bytes (its Content-Length) — of the open files' sizes when `opened` (open_files) is given."""
    sizes = [os.fstat(opened[name].fileno()).st_size if opened and name in opened else os.stat(path).st_size
             for name, path in manifest["files"].items()]
    return (sum(len(h) for h in _heads(manifest)) + len(_tail(manifest)) +
            sum(4 * ((n + 2) // 3) for n in sizes))


def run(job: dict) -> dict:
    manifest = load(job["manifest"])
    journal = Path(job["journal"]) if job.get("journal") else None
    state = json.loads((journal / "state.json").read_text()) if journal else {}
    sent = False
    conn = None
    opened: dict | None = None
    paid = job["path"] in PAID
    id_field = job.get("id_field") or PAID.get(job["path"], "session_id")

    def record(out: dict, status: str) -> dict:
        out["sent"] = manifest["stats"]
        if journal:
            durable_json(journal / "response.json", out)
            state.update(state=status, updated_at=time.time())
            if out.get("ok") and isinstance(out.get("data"), dict):
                state[id_field] = out["data"].get(id_field)
            durable_json(journal / "state.json", state)
        return out

    try:
        if job.get("send_by") and time.time() >= float(job["send_by"]):
            return record({"error": "late", "message": "its menu expired before upload"}, "not_sent")
        if manifest.get("sha256") is None and not menu_only(manifest):
            return record({"error": "other", "kind": "Unprepared", "message": UNPREPARED}, "not_sent")
        try:
            opened = open_files(manifest)
        except OSError:
            if manifest.get("sha256") is None:
                raise
            return record({"error": "value", "message": CHANGED}, "not_sent")
        if refusal(manifest, Path(job["manifest"]).parent, opened, job.get("root")) is not None:
            return record({"error": "value", "message": CHANGED}, "not_sent")
        url = urlsplit(job["url"] + job["path"])
        if url.scheme not in ("http", "https") or not url.hostname or url.username or url.password:
            raise ValueError("invalid P34 API URL")
        connection = http.client.HTTPSConnection if url.scheme == "https" else http.client.HTTPConnection
        conn = connection(url.hostname, url.port, timeout=float(job.get("timeout") or 300),
                          **({"context": ssl.create_default_context()} if url.scheme == "https" else {}))
        conn.connect()
        if job.get("send_by") and time.time() >= float(job["send_by"]):
            return record({"error": "late", "message": "its menu expired before upload"}, "not_sent")
        guard = job.get("risk_guard")
        if not guard and job["path"] in ("/fit", "/context", "/validate"):
            return record({"error": "value", "message": "Missing Risk guard"}, "not_sent")
        conn.putrequest("POST", url.path + ("?" + url.query if url.query else ""))
        for key, value in (job.get("headers") or {}).items():
            conn.putheader(key, value)
        conn.putheader("Content-Type", "application/json")
        conn.putheader("Content-Length", str(body_size(manifest, opened)))
        try:
            with (fit_confidence.sending(guard, manifest["rest"]) if guard else contextlib.nullcontext()):
                sent_at = time.time()
                if job.get("send_by") and sent_at >= float(job["send_by"]):
                    return record({"error": "late", "message": "its menu expired before upload"}, "not_sent")
                if journal:
                    state.update(state="sending", updated_at=sent_at)
                    if guard:
                        if state.get("context") is None:
                            state["context"] = {}
                        state["context"]["risk_confidence"] = {**guard["expected"], "sent_at": sent_at}
                    durable_json(journal / "state.json", state)
                sent = True
                conn.endheaders()
        except fit_confidence.Changed as exc:
            return record({"error": "deferred", "message": str(exc)}, "not_sent")
        except ValueError as exc:
            if sent:
                raise
            return record({"error": "value", "message": str(exc)}, "not_sent")
        try:
            for chunk in body(manifest, opened):
                conn.send(chunk)
        except (ConnectionError, ssl.SSLError):
            if _early_refusal(conn) is None:
                raise
            return record({"error": "p34", "status": 500, "detail": NGINX_REFUSED}, "rejected")
        response = conn.getresponse()
        raw = response.read(MAX_REPLY + 1)
        if len(raw) > MAX_REPLY:
            raise ValueError("P34 reply exceeds the response limit")
        if nginx_refused(response.status, raw):
            return record({"error": "p34", "status": 500, "detail": NGINX_REFUSED}, "rejected")
        try:
            data = json.loads(raw)
        except ValueError:
            data = {"detail": raw[:2000].decode(errors="replace")}
        if paid and response.status != UNAVAILABLE and (response.status >= 500 or response.status == 408):
            return record({"error": "unknown", "kind": "HTTPStatus", "status": response.status,
                           "message": f"P34 HTTP {response.status}: acceptance could not be confirmed",
                           "body": raw[:2000].decode(errors="replace")}, "unknown")
        if response.status >= 400:
            out = {"error": "p34", "status": response.status,
                   "detail": data.get("detail", data) if isinstance(data, dict) else data}
            if response.status in (404, 405) and len(raw) <= 2000:
                out["body"] = data
            return record(out, "rejected")
        if response.status >= 300:
            raise ValueError(f"unexpected P34 HTTP status {response.status}")
        if paid and (not isinstance(data, dict) or not data.get(id_field)):
            raise ValueError(f"P34 replied without a {id_field}")
        return record({"ok": True, "data": data, "risk_sent_at": sent_at}, "acknowledged")
    except Exception as e:
        uncertain = sent and paid
        return record({"error": "unknown" if uncertain else "transport",
                       "kind": type(e).__name__, "message": str(e)[:500]}, "unknown" if uncertain else "not_sent")
    finally:
        if conn:
            conn.close()
        close_files(opened)


def main() -> None:
    from .p34_child import oom_first
    oom_first()
    try:
        out = run(json.loads(sys.stdin.read()))
    except Exception as e:
        out = {"error": "other", "kind": type(e).__name__, "message": str(e)[:500]}
    print(json.dumps(out, default=str), flush=True)


if __name__ == "__main__":
    main()
