"""What the test_web_* files share: HyperC's fake with a sign-in page that can be pressed, a fake model provider, and a
page that remembers everything that went wrong in it. No tests in this file.

The app, its backend, the router and the browser are the real ones. The browser is Playwright's (PLAYWRIGHT_BROWSERS_PATH,
see conftest.py); without it these tests are skipped."""
from __future__ import annotations

import contextlib
import html
import pathlib
import re
import shutil
import sqlite3

import pytest
from fastapi import Request
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse
from fastapi.routing import APIRoute

from test_core_support import App, HyperC, serve
from test_models_support import OWN_KEY, FakeChat

ADA = "test-" + "A" * 32
WIDTHS = {"wide": {"width": 1280, "height": 900}, "narrow": {"width": 800, "height": 900}}


# ---------------------------------------------------------------------------------------------------------------------
# HyperC and the providers
# ---------------------------------------------------------------------------------------------------------------------

class Console(HyperC):
    """HyperC, whose sign-in page has the two buttons a member presses. `models_off`: its list of models fails."""

    models_off = False

    def _routes(self):
        app = super()._routes()
        app.router.routes[:0] = [APIRoute("/app/connect", self._page, methods=["GET"]),
                                 APIRoute("/app/connect/press", self._press, methods=["GET"])]

        @app.middleware("http")
        async def before(request: Request, call_next):
            if request.url.path == "/v1/account/balance" and "Bearer free-" in request.headers.get("authorization", ""):
                return JSONResponse({"detail": "free tier"}, 429)       # (P34's answer to a free key nobody registered)
            down = self.models_off and request.url.path == "/hub/llm/v1/models"
            return JSONResponse({"detail": "down"}, 503) if down else await call_next(request)
        return app

    def _page(self, request: Request):
        if not self.console_on:
            return HTMLResponse("Not Found", 404)
        kept = "".join(f'<input type="hidden" name="{html.escape(k)}" value="{html.escape(v)}">'
                       for k, v in request.query_params.items())
        return HTMLResponse(f'<title>HyperC</title><form action="/app/connect/press">{kept}<p>Allow Business Builder on '
                            'this computer?</p><button name="answer" value="allow">Allow</button>'
                            '<button name="answer" value="no">Cancel</button></form>')

    def _press(self, request: Request):
        q = dict(request.query_params)
        answer = q.pop("answer")
        return RedirectResponse(self.allow(str(request.url.replace(path="/app/connect", query="").include_query_params(**q)),
                                           answer))


@contextlib.contextmanager
def console():
    h = Console()
    with serve(h.app) as h.url:
        yield h


class Provider(FakeChat):
    """A provider with a list of models. `good`: they answer the test's questions as a good model does."""

    MODELS = ({"id": "maker/large", "name": "Large", "context_length": 200_000},
              {"id": "maker/short", "name": "Short", "context_length": 32_000},
              *({"id": f"maker/other-{i:02}", "name": f"Other {i:02}", "context_length": 128_000} for i in range(12)))

    def __init__(self, good: bool = True, **modes):
        super().__init__(self.think, **modes)
        self.good, self.wait, self.has_list = good, 0.0, True

    def listing(self, path: str):
        return {"object": "list", "data": list(self.MODELS)} if self.has_list else None

    async def handle(self, path: str, request: Request):
        if request.method == "GET" and self.modes.get("key", True) and self.key_of(request) != OWN_KEY:
            return JSONResponse({"error": {"message": "Incorrect API key provided."}}, 401)
        return await super().handle(path, request)

    def think(self, n: int, results: list[str]):
        first = [("wait", self.wait)] if self.wait else []
        body = self.seen[-1]["body"]
        usage = [("usage", {"prompt_tokens": 1000, "completion_tokens": 500, "total_tokens": 1500})]
        if results:
            said = re.search(r"cobalt-\d+", results[-1])
            return [*first, ("text", f"The code word is {said[0] if said else 'unknown'}."), *usage]
        tools = [t["function"]["name"] for t in body.get("tools") or []]
        if tools and self.good:
            return [*first, ("call", tools[0], {"choice": "ship", "why": "paid"} if tools[0] == "decide" else {"name": "gate"}), *usage]
        return [*first, ("text", "71 is larger." if not tools else "I would ship it."), *usage]


@contextlib.contextmanager
def provider(good: bool = True, **modes):
    p = Provider(good, **modes)
    with serve(p.app) as p.url:
        yield p


# ---------------------------------------------------------------------------------------------------------------------
# the browser
# ---------------------------------------------------------------------------------------------------------------------

@contextlib.contextmanager
def chromium():
    api = pytest.importorskip("playwright.sync_api")
    with api.sync_playwright() as p:
        try:
            b = p.chromium.launch()
        except api.Error as e:
            pytest.skip(f"no browser for the tests: {str(e).splitlines()[0]}")
        yield b
        b.close()


# what the page itself reports: an error nobody caught, a promise nobody handled, a handler that ran twice
WATCH = """
window.__bad = [];
addEventListener("error", e => window.__bad.push("error: " + (e.message || (e.target && e.target.src))));
addEventListener("unhandledrejection", e => window.__bad.push("rejection: " + String(e.reason && e.reason.message || e.reason)));
"""


class Tab:
    """One browser profile with the app open. `clean()` says nothing went wrong in any page of it."""

    def __init__(self, browser, app: App, width: str = "wide", **options):
        self.app = app
        self.context = browser.new_context(viewport=WIDTHS[width], **options)
        self.context.set_default_timeout(15_000)
        self.context.add_init_script(WATCH)
        self.bad: list[str] = []
        self.requests: list[tuple[str, str]] = []
        self.page = self.context.new_page()
        self.page.on("pageerror", lambda e: self.bad.append(f"page error: {e}"))
        self.page.on("console", self._console)
        self.page.on("request", lambda r: self.requests.append((r.method, r.url.replace(app.url, ""))))
        self.page.on("response", lambda r: self.bad.append(f"{r.status} {r.request.method} {r.url.replace(app.url, '')}")
                     if r.status >= 400 else None)

    def _console(self, m) -> None:
        # ("Failed to load resource" repeats an answer that is in `bad` already; the GL lines are the test machine's)
        if m.type in ("error", "warning") and "Failed to load resource" not in m.text and "GL Driver" not in m.text:
            self.bad.append(f"{m.type}: {m.text}")

    def open(self, hash_: str = "") -> Tab:
        assert self.app.word == "HCB_READY", (self.app.lines, self.app.p.poll(), self.app.said[-2000:])
        self.page.goto(f"{self.app.url}/{hash_}")
        self.page.wait_for_selector("#main > *", state="attached")
        return self

    def go(self, hash_: str) -> Tab:
        self.page.evaluate("h => { location.hash = h; }", hash_)
        return self

    def at(self, hash_: str) -> None:
        self.page.wait_for_function("h => location.hash === h", arg=hash_)

    def welcome(self) -> None:
        """The first-run page, drawn: a sign-in starts the page anew, so its address alone comes too early."""
        self.at("#/welcome")
        self.page.get_by_role("heading", name="Before you start").wait_for()

    def calls(self, method: str, path: str) -> int:
        return sum(1 for m, p in self.requests if m == method and p.split("?")[0] == path)

    def answers_with(self, path: str, change) -> None:
        """GET `path` answers what the backend says after change(answer) put something else in it."""
        def answer(route):
            if route.request.method != "GET":
                return route.fallback()
            r = route.fetch()
            said = r.json()
            change(said)
            return route.fulfill(response=r, json=said)
        self.page.route(re.compile(re.escape(path) + r"(\?.*)?$"), answer)

    def clean(self, *expected: str) -> None:
        """Nothing went wrong but what the test expects (a piece of its text each)."""
        self.bad += self.page.evaluate("() => (window.__bad || []).splice(0)")
        left = [b for b in self.bad if not any(x in b for x in expected)]
        missing = [x for x in expected if not any(x in b for b in self.bad)]
        self.bad = []
        assert not left and not missing, (left, missing)

    def no_dashes(self) -> None:
        """Our own words have no em dash; the app's own pages are not ours."""
        text = self.page.evaluate("() => [...document.querySelectorAll('.hcbc-page, .hcbc-dialog, .hcbc-settings, .hcbc-missing, "
                                  ".hcbc-services')].map(e => e.textContent).join(' ')")
        assert "—" not in text and "–" not in text, text

    def fits(self) -> None:
        """Nothing sticks out of the page to the right."""
        over = self.page.evaluate("""() => { const w = innerWidth, out = [];
          for (const e of document.querySelectorAll('.hcbc-page *, .hcbc-dialog *, .hcbc-settings *, #mainnav *')) {
            const r = e.getBoundingClientRect(); if (r.width && r.right > w + 1) out.push(e.outerHTML.slice(0, 90)); }
          return out; }""")
        assert not over, over

    def close(self) -> None:
        self.context.close()


def ready(app: App, *, welcome: bool = True, key: str | None = None) -> App:
    """The app past its first pages: signed in with `key`, or without an account."""
    app.http.headers["X-HCB-Client"] = "app"                    # (the member's own screen: caller.py)
    r = app.post("/api/login", {"p34_key": key}) if key else app.post("/api/skip")
    assert r.status_code == 200, r.text
    if welcome:
        assert app.post("/api/community/welcome", {"telemetry": False, "improvements_send": False,
                                                   "auto_escalate": False}).status_code == 200
    return app


def add_provider(app: App, fake: Provider, **more) -> dict:
    r = app.post("/api/community/models/providers", {"kind": "custom", "label": "My server", "base_url": f"{fake.url}/v1",
                                                     "key": OWN_KEY, **more})
    assert r.status_code == 200, r.text
    return r.json()


def own_model(app: App, fake: Provider, **more) -> tuple[str, str]:
    """A provider and a tested model of the member's own, used for everything: (provider id, model id)."""
    pid = add_provider(app, fake)["id"]
    r = app.post(f"/api/community/models/providers/{pid}/models", {"model": "maker/large", "label": "Large", "context_window": 200_000,
                                                                   "prices": {"miss": 2, "out": 10}, **more})
    assert r.status_code == 200, r.text
    mid = r.json()["models"][0]["id"]
    assert app.post("/api/community/models/test", {"id": mid}).json()["ok"]
    assert app.post("/api/community/models/roles", {"robot": mid, "small": mid}).status_code == 200
    return pid, mid


def a_business(app: App, name: str = "Used lenses") -> dict:
    """A business that is not started: no robot works on it."""
    with sqlite3.connect(app.home / "state.db", timeout=20) as c:       # (a full disk of the test machine is no failure)
        c.executemany("INSERT OR REPLACE INTO settings(key, value) VALUES(?, ?)", [("disk_warn_pct", "0.1"), ("disk_warn_gb", "0.1")])
    m = app.post("/api/byom", {"name": name, "description": "Used lenses are offered every week. I choose which lens "
                               "and how many. The outcome is the resale price 14 days later."}).raise_for_status().json()
    return app.post("/api/businesses", {"market_id": m["id"], "start": False}).raise_for_status().json()


def empty_browser_folder(folder: pathlib.Path) -> pathlib.Path:
    shutil.rmtree(folder, ignore_errors=True)
    folder.mkdir(parents=True)
    return folder
