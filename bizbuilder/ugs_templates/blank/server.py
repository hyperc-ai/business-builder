"""Blank HTTP API — a user-generated service to start from (standard library only)."""
from __future__ import annotations

import contextlib
import json
import os
import pathlib
import sqlite3
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import hyperc_ugs_settings as settings
import hyperc_ugs_sig as sig

HERE = pathlib.Path(__file__).resolve().parent
DATA = HERE / "data"
DATA.mkdir(exist_ok=True)
DB = DATA / "service.db"
SECRET = os.environ.get("HYPERC_UGS_SECRET", "")
IDS = {s for s in os.environ.get("HYPERC_UGS_SERVICE_IDS", "").split(",") if s}
OWNER = os.environ.get("HYPERC_OWNER_ACCOUNT", "")
BODY_MAX = 1_000_000
_lock = threading.Lock()


@contextlib.contextmanager
def db():
    """One transaction on the service's own SQLite file (closed after)."""
    with _lock:
        c = sqlite3.connect(DB, timeout=10)
        try:
            with c:
                c.execute("CREATE TABLE IF NOT EXISTS notes (account TEXT PRIMARY KEY, username TEXT, note TEXT, "
                          "updated REAL)")
                c.execute("CREATE TABLE IF NOT EXISTS calls (account TEXT, username TEXT, path TEXT, at REAL)")
                c.execute("CREATE INDEX IF NOT EXISTS calls_at ON calls (at)")
                yield c
        finally:
            c.close()


def day_start(now: float | None = None) -> float:
    """The start of the UTC day the limits count in."""
    now = time.time() if now is None else now
    return now - now % 86400


def over_limit(c: sqlite3.Connection, acct: str) -> tuple[int, dict, dict] | None:
    if settings.get("paused", False):
        return 503, {"error": "paused", "message": "The owner paused this service."}, {"Retry-After": "600"}
    since = day_start()
    retry = {"Retry-After": str(max(1, int(since + 86400 - time.time())))}
    mine = int(settings.get("per_caller_daily_calls", 0) or 0)
    if mine > 0:
        n = c.execute("SELECT COUNT(*) FROM calls WHERE account=? AND at>=?", (acct, since)).fetchone()[0]
        if n >= mine:
            return 429, {"error": "limit", "limit": "per_caller_daily_calls", "allowed": mine,
                         "message": "Your calls for today are used up."}, retry
    total = int(settings.get("daily_calls_total", 0) or 0)
    if total > 0:
        n = c.execute("SELECT COUNT(*) FROM calls WHERE account!=? AND at>=?", (OWNER, since)).fetchone()[0]
        if n >= total:
            return 429, {"error": "limit", "limit": "daily_calls_total", "allowed": total,
                         "message": "This service's calls for today are used up."}, retry
    return None


class Handler(BaseHTTPRequestHandler):
    server_version = "blank-ugs/0.1"

    def log_message(self, fmt, *args):
        print(f"{self.command} {self.path.split('?')[0]} {args[1] if len(args) > 1 else ''}", flush=True)

    def _send(self, status: int, doc, headers: dict | None = None) -> None:
        body = json.dumps(doc).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        for k, v in (headers or {}).items():
            self.send_header(k, v)
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)

    def _body(self) -> bytes:
        n = int(self.headers.get("Content-Length") or 0)
        return self.rfile.read(min(n, BODY_MAX)) if n > 0 else b""

    def _caller(self, body: bytes) -> dict | None:
        headers = {k: v for k, v in self.headers.items()}
        why = sig.verify_request(SECRET, self.command, self.path, headers, self.headers.get("Content-Type", ""), body) \
            if SECRET else "missing"
        if why:
            self._send(401, {"error": "unsigned", "why": why})
            return None
        if self.headers.get("X-HyperC-Service", "") not in IDS:
            self._send(403, {"error": "wrong_service"})
            return None
        acct = self.headers.get("X-HyperC-Account", "")
        owner = bool(OWNER) and acct == OWNER
        with db() as c:
            refusal = None if owner or not acct else over_limit(c, acct)
            if refusal is None:
                c.execute("INSERT INTO calls VALUES (?,?,?,?)", (acct, self.headers.get("X-HyperC-User", ""),
                                                                  self.path.split("?")[0], time.time()))
        if refusal is not None:
            self._send(*refusal)
            return None
        return {"account": acct, "username": self.headers.get("X-HyperC-User", ""), "owner": owner}

    def _route(self) -> None:
        path = self.path.split("?", 1)[0]
        if self.command == "GET" and path == "/health":
            return self._send(200, {"ok": True})
        if self.command == "GET" and path == "/openapi.json":
            try:
                return self._send(200, json.loads((HERE / "openapi.json").read_text()))
            except (OSError, ValueError):
                return self._send(404, {"error": "no openapi.json"})
        body = self._body()
        who = self._caller(body)
        if who is None:
            return
        if self.command == "GET" and path == "/hello":
            return self._send(200, {"hello": who["username"] or "there", "account": who["account"]})
        if path == "/note" and self.command in ("GET", "PUT"):
            with db() as c:
                if self.command == "PUT":
                    try:
                        note = str(json.loads(body or b"{}").get("note", ""))[:2000]
                    except (ValueError, AttributeError):
                        return self._send(422, {"error": "send {\"note\": \"…\"}"})
                    c.execute("INSERT INTO notes VALUES (?,?,?,?) ON CONFLICT(account) DO UPDATE SET note=excluded.note, "
                              "username=excluded.username, updated=excluded.updated",
                              (who["account"], who["username"], note, time.time()))
                row = c.execute("SELECT note, updated FROM notes WHERE account=?", (who["account"],)).fetchone()
            return self._send(200, {"note": row[0] if row else "", "updated": row[1] if row else None})
        if self.command == "GET" and path == "/admin/callers":
            if not who["owner"]:
                return self._send(404, {"error": "not found"})
            with db() as c:
                rows = c.execute("SELECT account, username, COUNT(*), SUM(at>=?), MAX(at) FROM calls "
                                 "GROUP BY account, username ORDER BY MAX(at) DESC LIMIT 200", (day_start(),)).fetchall()
            return self._send(200, {"rows": [{"account": a, "username": u, "calls": n, "today": d or 0, "last": t}
                                             for a, u, n, d, t in rows]})
        return self._send(404, {"error": "not found"})

    do_GET = do_PUT = do_POST = do_DELETE = do_PATCH = do_HEAD = _route


def main() -> None:
    port = int(os.environ.get("PORT") or 8080)
    srv = ThreadingHTTPServer(("127.0.0.1", port), Handler)
    print(f"listening on 127.0.0.1:{port}", flush=True)
    srv.serve_forever()


if __name__ == "__main__":
    main()
