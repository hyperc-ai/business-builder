"""What the test_core_* files share: a stand-in for HyperC (P34, the hub, the console's sign-in) that is as strict as the
real one, and the app started the way the desktop starts it. No tests in this file."""
from __future__ import annotations

import base64
import contextlib
import hashlib
import json
import os
import pathlib
import re
import secrets
import shutil
import sqlite3
import subprocess
import sys
import threading
import time
from urllib.parse import parse_qs, urlencode, urlsplit

import httpx
import pytest
import uvicorn
from fastapi import FastAPI, Form, Request
from fastapi.responses import HTMLResponse, JSONResponse, Response

from conftest import COMMUNITY, ROOT

LINUX = sys.platform.startswith("linux")
linux_only = pytest.mark.skipif(not LINUX, reason="Linux only")
UI = {"X-HCB-UI": "1"}
_APPARMOR = shutil.which("aa-exec") and pathlib.Path("/sys/kernel/security/apparmor").exists()
# How the app is started: as this process may, and outside every AppArmor profile, where Ubuntu refuses the user
# namespaces a jail needs. (A shell that has them by its profile would hide what most members see.)
PROFILES = [pytest.param((), id="as-started"),
            pytest.param(("aa-exec", "-p", "unconfined", "--"), id="unconfined",
                         marks=pytest.mark.skipif(not _APPARMOR, reason="no AppArmor here"))]


# ---------------------------------------------------------------------------------------------------------------------
# HyperC
# ---------------------------------------------------------------------------------------------------------------------

class HyperC:
    """One server for all three. Tests change its attributes and read `calls`."""

    LOOPBACK = re.compile(r"http://127\.0\.0\.1:([1-9][0-9]{3,4})/community/signed-in")

    def __init__(self) -> None:
        self.accounts = {"test-" + "A" * 32: (7, "ada"), "test-" + "B" * 32: (8, "bob")}      # pasted keys
        self.app_keys: dict[str, tuple[int, str, str]] = {}                 # key -> (account, name, install)
        self.revoked: set[str] = set()
        self.calls: list[dict] = []
        self.who = (7, "ada")                                               # who is signed in to the console
        self.console_on, self.too_many, self.p34_down, self.revoke_down = True, False, False, False
        self.token_wait: threading.Event | None = None
        self.datagw = {"offered": True, "state": "on", "words": "on", "code": None, "paths": []}
        self.datagw_on = True
        self.codes: dict[str, dict] = {}
        self.app = self._routes()
        self.url = ""

    def account(self, request: Request):
        key = (request.headers.get("authorization") or "").removeprefix("Bearer ")
        return None if key in self.revoked else self.accounts.get(key) or self.app_keys.get(key)

    def live_app_keys(self) -> list[str]:
        return [k for k in self.app_keys if k not in self.revoked]

    def allow(self, address: str, answer: str = "allow") -> str:
        """The member presses Allow or Cancel on the page at `address`: where the browser goes next."""
        q = {k: v[0] for k, v in parse_qs(urlsplit(address).query, strict_parsing=True).items()}
        assert urlsplit(address).path == "/app/connect" and self._asked(q), address
        if answer != "allow":
            return f"{q['redirect_uri']}?{urlencode({'error': 'access_denied', 'state': q['state']})}"
        code = secrets.token_urlsafe(32)
        self.codes[code] = {**q, "who": self.who, "until": time.monotonic() + 60, "used": False, "key": None}
        return f"{q['redirect_uri']}?{urlencode({'code': code, 'state': q['state']})}"

    def _asked(self, q: dict) -> bool:
        return bool(q.get("client_id") == "business-builder-community" and q.get("response_type") == "code"
                    and q.get("code_challenge_method") == "S256" and self.LOOPBACK.fullmatch(q.get("redirect_uri") or "")
                    and re.fullmatch(r"[A-Za-z0-9_-]{43}", q.get("code_challenge") or "")
                    and re.fullmatch(r"[A-Za-z0-9_-]{22,128}", q.get("state") or ""))

    def _routes(self) -> FastAPI:
        app = FastAPI()

        def refuse(code: str, status: int = 400):
            return JSONResponse({"error": code, "error_description": "A sentence for the member."}, status)

        @app.middleware("http")
        async def log(request: Request, call_next):
            body = await request.body()
            self.calls.append({"method": request.method, "path": request.scope["raw_path"].decode(),
                               "query": request.url.query, "body": body, "headers": dict(request.headers)})
            return await call_next(request)

        @app.get("/v1/account/balance")
        def balance(request: Request):
            if self.p34_down:
                return Response(status_code=503)
            if not self.account(request):
                return JSONResponse({"detail": "invalid API key"}, 401)
            return {"plan": "base", "balance": 5.0, "available": 5.0, "monthly_grant": 0.0}

        @app.get("/hub/health")
        def health():
            return {"ok": True, "features": {}}

        @app.get("/hub/v1/account")
        def account(request: Request):
            who = self.account(request)
            return {"account_id": who[0], "username": who[1]} if who else JSONResponse({"detail": "unknown key"}, 401)

        @app.get("/hub/llm/v1/models")
        def models(request: Request):
            flash = {"id": "deepseek-flash", "object": "model", "pricing_usd_per_mtok": {"hit": 0.01, "miss": 0.3, "out": 1.2}}
            return {"object": "list", "data": [flash]} if self.account(request) else JSONResponse({"detail": "no"}, 401)

        @app.get("/hub/v1/datagw/health")
        def datagw_health(request: Request):
            if not self.datagw_on:
                return JSONResponse({"detail": "Not Found"}, 404)
            if not self.account(request):
                return JSONResponse({"error": {"code": "INVALID_KEY", "detail": "no", "state": "signed_out"}}, 401)
            return self.datagw

        @app.api_route("/hub/v1/datagw/v1/{path:path}", methods=["GET", "POST"])
        async def datagw(path: str, request: Request):
            if not self.datagw_on:
                return JSONResponse({"detail": "Not Found"}, 404)
            if not self.account(request):
                return JSONResponse({"error": {"code": "INVALID_KEY", "detail": "no"}}, 401)
            if path == "requests/req_nothing":
                return JSONResponse({"error": {"code": "NOT_FOUND", "detail": "no such request"}}, 404)
            return JSONResponse({"data": {"path": path, "query": request.url.query,
                                          "body": (await request.body()).decode()}},
                                headers={"x-p34-cost": "0.01", "set-cookie": "a=b", "x-internal": "1"})

        @app.get("/app/connect")
        def connect(request: Request):
            if not self.console_on:
                return JSONResponse({"detail": "Not Found"}, 404)
            ok = self._asked(dict(request.query_params))
            return HTMLResponse("<p>Allow?" if ok else "<p>not valid", 200 if ok else 400)

        @app.post("/app/connect/token")
        def token(grant_type: str = Form(""), client_id: str = Form(""), code: str = Form(""),
                  redirect_uri: str = Form(""), code_verifier: str = Form(""), install_id: str = Form("")):
            if self.token_wait is not None:
                self.token_wait.wait(20)
            if not self.console_on:
                return JSONResponse({"detail": "Not Found"}, 404)
            if grant_type != "authorization_code":
                return refuse("unsupported_grant_type")
            if client_id != "business-builder-community":
                return refuse("invalid_client", 401)
            if not (re.fullmatch(r"[A-Za-z0-9_-]{43}", code) and re.fullmatch(r"[A-Za-z0-9._~-]{43,128}", code_verifier)
                    and re.fullmatch(r"[A-Za-z0-9_-]{16,64}", install_id)):
                return refuse("invalid_request")
            row = self.codes.get(code)
            challenge = base64.urlsafe_b64encode(hashlib.sha256(code_verifier.encode()).digest()).rstrip(b"=").decode()
            proved = row and row["redirect_uri"] == redirect_uri and row["code_challenge"] == challenge
            if row and row["used"] and proved and row["key"]:
                self.revoked.add(row["key"])                                # the same exchange twice ends the key
            if not row or row["used"]:
                return refuse("invalid_grant")
            row["used"] = True                                              # (one try spends it, a wrong one too)
            if not proved or time.monotonic() > row["until"]:
                return refuse("invalid_grant")
            for k, (acct, _n, install) in self.app_keys.items():            # one key per computer and account
                if acct == row["who"][0] and install == install_id:
                    self.revoked.add(k)
            if self.too_many:
                return refuse("too_many_apps", 409)
            key = "test-" + secrets.token_urlsafe(24)
            row["key"] = key
            self.app_keys[key] = (*row["who"], install_id)
            return {"token_type": "bearer", "access_token": key,
                    "account": {"id": row["who"][0], "username": row["who"][1]}}

        @app.post("/app/connect/revoke")
        def revoke(request: Request):
            key = (request.headers.get("authorization") or "").removeprefix("Bearer ")
            if self.revoke_down:
                return Response(status_code=503)
            if key not in self.app_keys:
                return refuse("not_an_app_key") if self.console_on else JSONResponse({"detail": "Not Found"}, 404)
            self.revoked.add(key)
            return {"revoked": True}
        return app


@contextlib.contextmanager
def serve(app):
    """`app` on a free port of this computer."""
    server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=0, log_level="error", lifespan="off",
                                           timeout_graceful_shutdown=1))
    t = threading.Thread(target=server.run, daemon=True)
    t.start()
    end = time.monotonic() + 15
    while not server.started and time.monotonic() < end:
        time.sleep(0.01)
    try:
        yield f"http://127.0.0.1:{server.servers[0].sockets[0].getsockname()[1]}"
    finally:
        server.should_exit = True
        t.join(5)


@contextlib.contextmanager
def hyperc():
    h = HyperC()
    with serve(h.app) as h.url:
        yield h


# ---------------------------------------------------------------------------------------------------------------------
# the app, as the desktop starts it
# ---------------------------------------------------------------------------------------------------------------------

def alive(pid: int) -> bool:
    try:
        with open(f"/proc/{pid}/stat", "rb") as f:
            return f.read().rpartition(b")")[2].split()[0] not in (b"Z", b"X")
    except OSError:
        return False


def until(what, seconds: float = 20.0, every: float = 0.05):
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        got = what()
        if got:
            return got
        time.sleep(every)
    return what()


class App:
    """`python -m hcb_community` with its stdin held open. `first`: the line it says first, taken apart."""

    def __init__(self, folder: pathlib.Path, *args: str, hyperc: HyperC | None = None, env: dict | None = None,
                 prefix: tuple = (), code: str | None = None, wait: float = 60.0):
        self.folder = folder
        self.home, self.work, self.user = folder / "app", folder / "work", folder / "user"
        self.user.mkdir(parents=True, exist_ok=True)
        e = {k: v for k, v in os.environ.items() if k not in ("HCB_HOME", "HCB_WORKDIR", "HCB_WORKSPACE", "HCB_EDITION")}
        e.update(HOME=str(self.user), PYTHONPATH=f"{ROOT}{os.pathsep}{COMMUNITY}", HCB_STOP_ON_STDIN_EOF="1")
        if hyperc:
            e.update(P34_API_URL=f"{hyperc.url}/v1", HCB_HUB_URL=f"{hyperc.url}/hub",
                     HCB_CONNECT_URL=f"{hyperc.url}/app/connect")
        e.update(env or {})
        run = ["-c", code] if code else ["-m", "hcb_community"]
        self.err = open(folder / "stderr.txt", "ab")
        self.p = subprocess.Popen([*prefix, sys.executable, "-X", "utf8", *run, "--home", str(self.home), "--work",
                                   str(self.work), *args], env=e, cwd=folder, stdin=subprocess.PIPE,
                                  stdout=subprocess.PIPE, stderr=self.err, text=True, encoding="utf-8")
        self.lines: list[str] = []
        self._reader = threading.Thread(target=self._read, daemon=True)
        self._reader.start()
        self.word, self.first = "", {}
        if wait:
            until(lambda: self.lines or self.p.poll() is not None, wait)
            self._reader.join(0.2)
            if self.lines:
                self.word, _, doc = self.lines[0].partition(" ")
                self.first = json.loads(doc)
        if self.word == "HCB_READY":
            self.url = self.first["url"].rstrip("/")
            self.http = httpx.Client(base_url=self.url, headers=UI, timeout=60, trust_env=False)

    def _read(self) -> None:
        for line in self.p.stdout:
            self.lines.append(line.rstrip("\n"))

    @property
    def said(self) -> str:
        return (self.folder / "stderr.txt").read_text(encoding="utf-8", errors="replace")

    def state(self) -> dict:
        return self.http.get("/api/community/state").raise_for_status().json()

    def post(self, path: str, body: dict | None = None) -> httpx.Response:
        return self.http.post(path, json=body or {})

    def exit(self, seconds: float = 25.0) -> tuple[int, float]:
        """(exit code, seconds until it came)."""
        t = time.monotonic()
        code = self.p.wait(seconds)
        self._reader.join(2)
        return code, time.monotonic() - t

    def stop(self) -> tuple[int, float]:
        self.p.stdin.close()
        return self.exit()

    def __enter__(self) -> App:
        return self

    def __exit__(self, *_exc) -> None:
        with contextlib.suppress(OSError):
            self.p.stdin.close()
        try:
            self.p.wait(25)
        except subprocess.TimeoutExpired:
            self.p.kill()
            self.p.wait()
        self.err.close()


def fake_codex(folder: pathlib.Path, script: str) -> pathlib.Path:
    """A robot program that runs `script` (a shell's) in the business folder, in place of Codex."""
    folder.mkdir(parents=True, exist_ok=True)
    p = folder / "codex"
    p.write_text("#!/bin/bash\ncase \"$*\" in *--version*|debug*) echo codex-cli 0.153.4; exit 0;; esac\n"
                 f"cat > /dev/null &\n{script}\n")
    p.chmod(0o755)
    return p


def start_business(app: App, name: str = "Used lenses", key: str | None = "test-" + "A" * 32) -> pathlib.Path:
    """Sign in with a pasted key (None: go on without an account) and start a business: its folder. Its robot starts by
    itself."""
    with sqlite3.connect(app.home / "state.db", timeout=20) as c:       # (a full disk of the test machine is no failure)
        c.executemany("INSERT OR REPLACE INTO settings(key, value) VALUES(?, ?)",
                      [("disk_warn_pct", "0.1"), ("disk_warn_gb", "0.1")])
    assert (app.post("/api/login", {"p34_key": key}) if key else app.post("/api/skip")).status_code == 200
    m = app.post("/api/byom", {"name": name, "description": "Used lenses are offered every week. I choose which lens "
                               "and how many. The outcome is the resale price 14 days later."}).raise_for_status().json()
    b = app.post("/api/businesses", {"market_id": m["id"], "start": True})
    assert b.status_code == 200, b.text
    return pathlib.Path(b.json()["folder"])
