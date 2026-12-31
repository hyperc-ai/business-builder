"""The steps to the member's own models (web/setup.js) in a real browser: a ChatGPT plan, a Claude plan with a second model,
a DeepSeek key, another provider, and what happens when a model cannot do the work. The backend is the real one; OpenAI,
DeepSeek and Claude Code are stand-ins."""
from __future__ import annotations

import contextlib
import json
import os
import re
import sqlite3

import pytest
from fastapi import Request
from fastapi.responses import JSONResponse

from test_core_agents import CLAUDE
from test_core_support import App
from test_models_chatgpt import openai
from test_models_support import OWN_KEY, FakeResponses, serve
from test_web_engine import CODE, PATH
from test_web_plans import sign_in
from test_web_support import ADA, Tab, chromium, console, provider, ready

MID = "own/deepseek/deepseek-flash"


def answers(good: bool):
    """A script for the stand-ins: the check's questions, answered as a good model does (or without its tools)."""
    def think(fake, results):
        if results:
            return [("text", f"The code word is {re.search(r'cobalt-[0-9]+', results[-1])[0]}.")]
        tools = [t.get("name") for t in getattr(fake, "tools", None) or fake.seen[-1]["body"].get("tools") or []]
        if tools and good:
            return [("call", tools[0], {"choice": "ship", "why": "paid"} if tools[0] == "decide" else {"name": "gate"})]
        return [("text", "I would ship it." if tools else "71 is larger.")]
    return think


class DeepSeek(FakeResponses):
    MODELS = ("deepseek-chat", "deepseek-flash")

    def __init__(self, good=True):
        super().__init__(lambda n, results: answers(self.good)(self, results), deepseek=True)
        self.good = good

    def listing(self, path):
        return {"object": "list", "data": [{"id": m, "context_window": 128_000} for m in self.MODELS]} if path == "models" else None

    async def handle(self, path: str, request: Request):
        if request.method == "GET" and self.key_of(request) != OWN_KEY:
            return JSONResponse({"error": {"message": "Authentication Fails"}}, 401)
        return await super().handle(path, request)


@pytest.fixture(scope="module")
def browser():
    with chromium() as b:
        yield b


@contextlib.contextmanager
def running(tmp_path):
    with console() as h, openai() as o, App(tmp_path, hyperc=h, code=CODE, env={
            "PYTHONPATH": PATH, "HCB_CHATGPT_AUTH_URL": o.url, "HCB_CHATGPT_API_URL": f"{o.url}/v1"}) as a:
        o.script = lambda n, results: answers(True)(o, results)
        a.hyperc, a.openai = h, o
        yield a


@pytest.fixture()
def app(tmp_path):
    with running(tmp_path) as a:
        yield a


@pytest.fixture()
def deepseek():
    f = DeepSeek()
    with serve(f.app) as port:
        f.url = f"http://127.0.0.1:{port}"
        yield f


@pytest.fixture()
def tab(browser, app, deepseek):
    t = Tab(browser, app)

    def here(route):                                  # (the page names no address: the preset's is DeepSeek's own)
        body = json.loads(route.request.post_data or "{}")
        if route.request.method == "POST" and body.get("kind") == "deepseek":
            assert body["base_url"] is None
            return route.continue_(post_data=json.dumps({**body, "base_url": deepseek.url}))
        return route.fallback()
    t.context.route(re.compile(r"/api/community/models/providers$"), here)
    yield t
    t.close()


def way(tab, key):
    return tab.page.locator(f'[data-way="{key}"]')


def step(tab, name):
    tab.page.locator(".hcbc-way .on", has_text=name).wait_for()
    if name == "Ready":
        tab.page.locator(".hcbc-setup .hcbc-fact").first.wait_for()             # (what it says is read first)


def key_in(tab, key, limit=""):
    p = tab.page
    p.get_by_label(re.compile("^Key")).fill(key)
    p.get_by_label("Daily limit in dollars").fill(limit)
    p.get_by_role("button", name="Continue", exact=True).click()


def roles(app):
    return app.http.get("/api/community/models").json()["roles"]


def providers(app):
    return app.http.get("/api/community/models").json()["providers"]


def shot(tab, name):
    if at := os.environ.get("WEB_SHOTS"):
        tab.page.screenshot(path=f"{at}/{name}.png", full_page=True)


def claude_here(app):
    b = app.home / "agents/claude/home/.local/bin/claude"
    b.parent.mkdir(parents=True)
    b.write_text(CLAUDE)
    b.chmod(0o755)


def claude_sign_in(tab):
    p = tab.page
    p.get_by_role("button", name="Sign in to Claude Code", exact=True).click()
    d = p.locator(".termov")
    d.get_by_text("Paste code here").first.wait_for()
    d.locator('input[type="password"]').fill("good")
    d.get_by_role("button", name="Send", exact=True).click()
    d.get_by_text("Signed in. Claude Code keeps the sign-in itself.").first.wait_for()
    d.get_by_role("button", name="Close", exact=True).click()


def test_deepseek_from_the_first_page_to_the_app(tab, app, deepseek):
    ready(app, welcome=False)
    p = tab.open("#/welcome").page
    p.get_by_role("link", name="Set up my models").click()
    tab.at("#/setup")
    step(tab, "Choose")
    assert [b.get_attribute("data-way") for b in p.locator("[data-way]").all()] == ["chatgpt", "claude", "deepseek"]
    shot(tab, "setup-choose")
    way(tab, "deepseek").click()
    step(tab, "Connect")
    key_in(tab, "sk-wrong-000000000000")
    p.get_by_text("DeepSeek did not accept this key. Paste it again.").wait_for()
    assert providers(app) == []                                                # a refused key leaves nothing behind
    shot(tab, "setup-key")
    key_in(tab, OWN_KEY, "-1")
    p.get_by_text("The daily limit must be a number of dollars.").wait_for()
    key_in(tab, OWN_KEY, "5")
    model = p.get_by_label("Model")
    model.wait_for()
    assert model.input_value() == "deepseek-flash"
    p.get_by_role("button", name="Continue", exact=True).click()
    step(tab, "Ready")
    text = p.locator(".hcbc-setup").inner_text()
    assert "from DeepSeek" in text and "scores the menus" in text and "a fit sends no table to anyone" in text
    shot(tab, "setup-ready")
    d = providers(app)[0]
    assert (d["daily_usd_limit"], d["key_set"], [m["model"] for m in d["models"]]) == (5, True, ["deepseek-flash"])
    assert roles(app)["robot"] == roles(app)["small"] == MID
    p.get_by_role("link", name="Continue").click()
    tab.welcome()
    p.locator('[data-choice="own"]').get_by_text("Runs the robots").wait_for()
    p.get_by_role("button", name="Open Business Builder").click()
    tab.at("#/")
    tab.no_dashes()
    assert OWN_KEY not in app.said + str(tab.requests)
    tab.clean("POST /api/community/models/providers/deepseek/discover")


def test_a_chatgpt_plan(tab, app):
    ready(app)
    p = tab.open("#/models").page
    p.get_by_role("link", name="Set up step by step").click()
    way(tab, "chatgpt").click()
    sign_in(tab)
    step(tab, "Ready")                                                         # (connected and checked by itself)
    assert "GPT-6.2 Sol, on your ChatGPT plan" in p.locator(".hcbc-setup").inner_text()
    assert roles(app)["robot"] == roles(app)["small"] == "own/chatgpt/gpt-6.2-sol"
    tab.no_dashes()
    p.get_by_role("button", name="Open Business Builder").click()
    tab.at("#/")
    tab.clean()


def test_a_claude_plan_and_a_second_model(tab, app):
    ready(app)
    claude_here(app)
    p = tab.open("#/setup").page
    way(tab, "claude").click()
    p.get_by_text("Anthropic's own terms apply").wait_for()
    shot(tab, "setup-claude")
    claude_sign_in(tab)
    p.get_by_role("heading", name="A second model").wait_for()
    assert app.state()["agents"]["robots"] == "claude"
    assert [b.get_attribute("data-way") for b in p.locator("[data-way]").all()] == ["chatgpt", "deepseek"]
    p.reload()                                                                 # the same question after a reload
    p.get_by_role("heading", name="A second model").wait_for()
    p.get_by_role("button", name="Not now").click()
    p.get_by_text("The supervisor and the Business chat have no model yet").wait_for()
    p.get_by_role("button", name="Choose one").click()
    way(tab, "deepseek").click()
    key_in(tab, OWN_KEY)
    p.get_by_label("Model").wait_for()
    p.get_by_role("button", name="Continue", exact=True).click()
    step(tab, "Ready")
    text = p.locator(".hcbc-setup").inner_text()
    assert "Robots run in Claude Code" in text and "newest Sonnet" in text and "from DeepSeek" in text
    assert app.state()["agents"]["robots"] == "claude" and roles(app)["small"] == MID
    # and from Claude to DeepSeek alone: one way through the steps changes who works
    p.get_by_role("link", name="Choose again").click()
    way(tab, "deepseek").click()
    p.get_by_label(re.compile("^Key .saved")).wait_for()
    p.get_by_role("button", name="Continue", exact=True).click()
    p.get_by_label("Model").wait_for()
    p.get_by_role("button", name="Continue", exact=True).click()
    step(tab, "Ready")
    assert app.state()["agents"]["robots"] == "hyperc"
    tab.no_dashes()
    tab.clean()


def test_a_console_key_is_never_taken_for_the_plan(tab, app):
    """It is billed per use: only the member's own press lets the robots use it."""
    ready(app)
    claude_here(app)
    tab.answers_with("/api/community/state", lambda s: s["agents"]["claude"].update(signed_in=True, ready=True, reason="", via="key"))
    p = tab.open("#/setup").page
    way(tab, "claude").click()
    p.get_by_text("Anthropic bills it per use, not to your plan.").wait_for()
    p.wait_for_timeout(500)
    assert tab.calls("POST", "/api/agents/use") == 0 and p.get_by_role("button", name="Use it for robots").is_visible()
    tab.clean()


def test_a_model_that_cannot_do_the_work_is_not_used(tab, app, deepseek):
    ready(app)
    deepseek.good = False
    p = tab.open("#/setup").page
    way(tab, "deepseek").click()
    key_in(tab, OWN_KEY)
    p.get_by_label("Model").wait_for()
    p.get_by_role("button", name="Continue", exact=True).click()
    p.get_by_role("heading", name="The check found a problem").wait_for()
    assert "wrote text instead" in p.locator(".hcbc-steps").inner_text()
    shot(tab, "setup-problem")
    assert tab.calls("POST", "/api/community/models/roles") == 0
    assert "robot" in app.http.get("/api/community/models").json()["waits"]      # robots wait: none works with it
    deepseek.good = True
    p.get_by_role("button", name="Check again").click()
    step(tab, "Ready")
    assert roles(app)["robot"] == MID
    tab.no_dashes()
    tab.clean()


def test_another_provider(tab, app):
    ready(app)
    p = tab.open("#/setup").page
    with provider() as f:
        p.get_by_role("button", name="Another provider, or a model on this computer").click()
        d = p.locator("#overlay .modal")
        d.get_by_role("button", name=re.compile("^Other")).click()
        d.get_by_label("Address").fill(f"{f.url}/v1")
        d.get_by_label(re.compile("^Key")).fill(OWN_KEY)
        d.get_by_label("Name").fill("My server")
        d.get_by_role("button", name="Add", exact=True).click()
        d.get_by_text("Large", exact=True).click()
        d.get_by_role("button", name="Add 1 model").click()
        step(tab, "Ready")
        assert "Large, from My server" in p.locator(".hcbc-setup").inner_text()
        assert roles(app)["robot"].endswith("maker/large")
    tab.clean()


def test_signed_in_the_choice_moves_the_robots_off_hypercs_model(tab, app):
    ready(app, key=ADA)
    assert not (roles(app)["robot"] or "").startswith("own/")
    p = tab.open("#/setup").page
    way(tab, "deepseek").click()
    key_in(tab, OWN_KEY)
    p.get_by_label("Model").wait_for()
    p.get_by_role("button", name="Continue", exact=True).click()
    step(tab, "Ready")
    assert roles(app)["robot"] == roles(app)["small"] == MID
    tab.clean()


def test_leaving_during_the_check_chooses_nothing(tab, app, deepseek):
    ready(app, key=ADA)
    before = roles(app)
    held = []
    tab.context.route(re.compile("/api/community/models/test$"), held.append)
    p = tab.open("#/setup").page
    way(tab, "deepseek").click()
    key_in(tab, OWN_KEY)
    p.get_by_label("Model").wait_for()
    p.get_by_role("button", name="Continue", exact=True).click()
    step(tab, "Check")
    shot(tab, "setup-check")
    tab.go("#/models")
    p.get_by_role("heading", name="Models", exact=True).wait_for()
    held[0].continue_()
    p.wait_for_timeout(1500)
    assert tab.calls("POST", "/api/community/models/roles") == 0 and roles(app) == before
    tab.clean()


@pytest.mark.parametrize("size", [{"width": 420, "height": 900}, {"width": 800, "height": 900}])
def test_it_fits_a_small_window(tab, app, size):
    ready(app)
    tab.page.set_viewport_size(size)
    p = tab.open("#/setup").page
    way(tab, "deepseek").wait_for()
    tab.fits()
    way(tab, "deepseek").click()
    p.get_by_label("Daily limit in dollars").wait_for()
    tab.fits()
    p.get_by_role("button", name="Back").click()
    way(tab, "claude").click()
    p.get_by_text("Anthropic's own terms apply").wait_for()
    tab.fits()
    tab.clean()


def to_ready(tab, key=OWN_KEY):
    """DeepSeek, from the first step to the last."""
    p = tab.page
    way(tab, "deepseek").click()
    key_in(tab, key)
    p.get_by_label("Model").wait_for()
    p.get_by_role("button", name="Continue", exact=True).click()
    step(tab, "Ready")


def test_the_older_deepseek_switch_gives_way(tab, app):
    """The app takes no own model while it is on."""
    ready(app, key=ADA)
    with sqlite3.connect(app.home / "state.db", timeout=20) as con:
        con.execute("INSERT OR REPLACE INTO settings(key,value) VALUES('llm_provider','\"byok\"')")
    tab.open("#/setup")
    to_ready(tab)
    assert app.http.get("/api/settings").json()["llm_provider"] == "hub" and roles(app)["robot"] == MID
    tab.clean()


def test_going_back_while_a_model_is_added_chooses_nothing(tab, app):
    ready(app, key=ADA)
    before, held = roles(app), []
    tab.context.route(re.compile("/providers/deepseek/models$"), held.append)
    p = tab.open("#/setup").page
    way(tab, "deepseek").click()
    key_in(tab, OWN_KEY)
    p.get_by_label("Model").wait_for()
    p.get_by_role("button", name="Continue", exact=True).click()
    p.wait_for_timeout(300)
    p.get_by_role("button", name="Back").click()
    way(tab, "chatgpt").click()
    p.get_by_role("heading", name="Connect your ChatGPT plan").wait_for()
    held[0].continue_()
    p.wait_for_timeout(1200)
    assert p.get_by_role("heading", name="Connect your ChatGPT plan").is_visible()
    assert tab.calls("POST", "/api/community/models/test") == 0 and roles(app) == before
    tab.clean()


def test_a_wrong_new_key_leaves_the_saved_one(tab, app):
    ready(app)
    p = tab.open("#/setup").page
    to_ready(tab)
    p.get_by_role("link", name="Choose again").click()
    way(tab, "deepseek").click()
    key_in(tab, "sk-wrong-000000000000", "7")
    p.get_by_text("DeepSeek did not accept this key. Paste it again.").wait_for()
    assert providers(app)[0]["daily_usd_limit"] is None
    key_in(tab, "", "7")                                                       # the saved one still works
    p.get_by_label("Model").wait_for()
    assert providers(app)[0]["daily_usd_limit"] == 7
    tab.clean("POST /api/community/models/providers/deepseek/discover")


def test_a_key_first_tried_without_a_connection_is_not_kept_when_it_is_wrong(tab, app):
    ready(app)
    p = tab.open("#/setup").page
    off = re.compile("/providers/deepseek/discover$")
    tab.context.route(off, lambda r: r.fulfill(status=502, json={"detail": "DeepSeek cannot be reached.", "code": ""}))
    way(tab, "deepseek").click()
    key_in(tab, "sk-wrong-000000000000")
    p.get_by_text("DeepSeek cannot be reached.").wait_for()
    assert len(providers(app)) == 1
    tab.context.unroute(off)
    p.get_by_role("button", name="Continue", exact=True).click()
    p.get_by_text("DeepSeek did not accept this key. Paste it again.").wait_for()
    assert providers(app) == []
    tab.clean("POST /api/community/models/providers/deepseek/discover")


def test_a_closed_dialog_is_forgotten(tab, app):
    ready(app)
    p = tab.open("#/setup").page
    p.get_by_role("button", name="Another provider, or a model on this computer").click()
    p.locator("#overlay .modal").wait_for()
    p.keyboard.press("Escape")
    to_ready(tab)
    p.get_by_role("link", name="Choose again").click()
    way(tab, "chatgpt").wait_for()
    p.wait_for_timeout(500)
    assert tab.calls("POST", "/api/community/models/test") == 1 and way(tab, "chatgpt").is_visible()
    tab.clean()


def test_the_model_in_use_is_offered_first(tab, app):
    ready(app)
    p = tab.open("#/setup").page
    way(tab, "deepseek").click()
    key_in(tab, OWN_KEY)
    p.get_by_label("Model").select_option("deepseek-chat")
    p.get_by_role("button", name="Continue", exact=True).click()
    step(tab, "Ready")
    p.get_by_role("link", name="Choose again").click()
    way(tab, "deepseek").click()
    key_in(tab, "")
    p.get_by_label("Model").wait_for()
    assert p.get_by_label("Model").input_value() == "deepseek-chat"
    tab.clean()


def test_a_chatgpt_plan_without_a_model_gets_one_and_an_ended_sign_in_is_asked_for_again(tab, app):
    ready(app)
    p = tab.open("#/setup").page
    way(tab, "chatgpt").click()
    sign_in(tab)
    step(tab, "Ready")
    app.http.delete("/api/community/models/providers/chatgpt/models", params={"model": "gpt-6.2-sol", "force": 1}).raise_for_status()
    tab.open("#/models").open("#/setup")
    way(tab, "chatgpt").click()
    step(tab, "Ready")
    assert roles(app)["robot"] == "own/chatgpt/gpt-6.2-sol"
    refused = {"key": "answer", "ok": False, "ms": 5, "words": "Your ChatGPT sign-in has ended."}
    tab.context.route(re.compile("/api/community/models/test$"), lambda r: r.fulfill(json={"checks": [refused], "roles": {"robot": False, "small": False}}))
    tab.answers_with("/api/community/state", lambda s: s["chatgpt"].update(state="ended", words="Your ChatGPT sign-in has ended."))
    p.get_by_role("link", name="Choose again").click()
    way(tab, "chatgpt").click()
    p.get_by_role("heading", name="The check found a problem").wait_for()
    p.get_by_role("button", name="Back").click()
    way(tab, "chatgpt").click()
    p.get_by_role("button", name="Continue with ChatGPT").wait_for()
    tab.clean()


def test_a_model_taken_away_meanwhile_is_not_checked(tab, app):
    ready(app)
    p = tab.open("#/setup").page
    way(tab, "chatgpt").click()
    sign_in(tab)
    step(tab, "Ready")
    gone = roles(app)["robot"]
    tab.answers_with("/api/community/state", lambda s: s["chatgpt"].update(model=gone))
    app.http.delete("/api/community/models/providers/chatgpt/models", params={"model": "gpt-6.2-sol", "force": 1}).raise_for_status()
    p.get_by_role("link", name="Choose again").click()
    way(tab, "chatgpt").click()
    step(tab, "Ready")
    assert roles(app)["robot"] == gone
    tab.clean()


def test_a_second_model_that_failed_is_not_shown_as_working(tab, app, deepseek):
    ready(app)
    claude_here(app)
    deepseek.good = False
    p = tab.open("#/setup").page
    way(tab, "claude").click()
    claude_sign_in(tab)
    p.get_by_role("heading", name="A second model").wait_for()
    way(tab, "deepseek").click()
    key_in(tab, OWN_KEY)
    p.get_by_text("Robots stay in Claude Code.").wait_for()
    p.get_by_role("button", name="Continue", exact=True).click()
    p.get_by_role("heading", name="The check found a problem").wait_for()
    p.get_by_role("button", name="Back").click()
    p.get_by_role("button", name="Not now").click()
    p.get_by_role("heading", name="One thing is still missing").wait_for()
    p.get_by_text("The supervisor and the Business chat wait").wait_for()
    p.reload()
    p.get_by_role("heading", name="A second model").wait_for()                 # (still asked for)
    tab.go("#/")
    p.get_by_text("Robots still need").wait_for()
    tab.no_dashes()
    tab.clean()


def test_with_an_account_and_claude_the_page_says_what_hyperc_charges(tab, app):
    ready(app, key=ADA)
    claude_here(app)
    p = tab.open("#/setup").page
    way(tab, "claude").click()
    claude_sign_in(tab)
    p.get_by_text("The supervisor uses HyperC's model").wait_for()
    p.get_by_role("button", name="Choose one").click()
    p.get_by_role("heading", name="Robots run in Claude Code").wait_for()
    tab.go("#/welcome")
    p.locator('[data-choice="hyperc"]').get_by_role("button", name="Choose it").click()       # and back to HyperC's robots
    p.locator('[data-choice="hyperc"]').get_by_text("Runs the robots").wait_for()
    assert app.state()["agents"]["robots"] == "hyperc"
    tab.clean()


def test_a_check_that_reached_nobody_claims_nothing(tab, app):
    ready(app)
    checks = [{"key": k, "ok": False, "ms": 0, "words": "DeepSeek cannot be reached."} for k in ("answer", "tool", "stream", "context")]
    tab.context.route(re.compile("/api/community/models/test$"), lambda r: r.fulfill(
        json={"id": MID, "ok": False, "reached": False, "checks": checks, "roles": {"robot": False, "small": False}}))
    p = tab.open("#/setup").page
    way(tab, "deepseek").click()
    key_in(tab, OWN_KEY)
    p.get_by_label("Model").wait_for()
    p.get_by_role("button", name="Continue", exact=True).click()
    p.get_by_text("The model could not be checked.").wait_for()
    assert "Robots do not work with this model" not in p.locator(".hcbc-setup").inner_text()
    tab.clean()


def test_a_daily_limit_and_a_model_without_a_price(tab, app):
    ready(app)
    p = tab.open("#/setup").page
    way(tab, "deepseek").click()
    key_in(tab, OWN_KEY, "5")
    p.get_by_label("Model").select_option("deepseek-chat")
    p.get_by_role("button", name="Continue", exact=True).click()
    p.get_by_text("The app does not know what deepseek-chat costs").wait_for()
    tab.clean("POST /api/community/models/providers/deepseek/models")


def test_a_provider_left_without_a_model_is_offered_again(tab, app):
    ready(app)
    p = tab.open("#/setup").page
    with provider() as f:
        p.get_by_role("button", name="Another provider, or a model on this computer").click()
        d = p.locator("#overlay .modal")
        d.get_by_role("button", name=re.compile("^Other")).click()
        d.get_by_label("Address").fill(f"{f.url}/v1")
        d.get_by_label(re.compile("^Key")).fill(OWN_KEY)
        d.get_by_label("Name").fill("My server")
        d.get_by_role("button", name="Add", exact=True).click()
        d.get_by_text("Large", exact=True).wait_for()
        p.keyboard.press("Escape")
        p.get_by_text("My server is saved.").wait_for()
        p.get_by_role("button", name="Choose its models").click()
        d.get_by_text("Large", exact=True).click()
        d.get_by_role("button", name="Add 1 model").click()
        step(tab, "Ready")
        assert len(providers(app)) == 1 and roles(app)["robot"].endswith("maker/large")
    tab.clean()


def test_claude_code_that_is_not_ready_is_said(tab, app):
    ready(app)
    tab.answers_with("/api/community/state", lambda s: s["agents"].update(robots="claude"))
    p = tab.open("#/setup").page
    to_ready(tab)
    p.get_by_text("Robots are set to Claude Code, which is not ready").wait_for()
    assert p.get_by_role("heading", name="Your robots cannot start yet").is_visible()
    p.get_by_role("button", name="Connect Claude").click()
    p.get_by_role("heading", name="Connect your Claude plan").wait_for()
    tab.no_dashes()
    tab.clean()


def test_a_reload_during_the_second_models_check_keeps_claude(tab, app):
    ready(app)
    claude_here(app)
    p = tab.open("#/setup").page
    way(tab, "claude").click()
    claude_sign_in(tab)
    p.get_by_role("heading", name="A second model").wait_for()
    test = re.compile("/api/community/models/test$")
    tab.context.route(test, lambda r: None)
    way(tab, "deepseek").click()
    key_in(tab, OWN_KEY)
    p.get_by_label("Model").wait_for()
    p.get_by_role("button", name="Continue", exact=True).click()
    step(tab, "Check")
    tab.context.unroute(test)
    p.reload()
    p.get_by_role("heading", name="A second model").wait_for()
    way(tab, "deepseek").click()
    key_in(tab, "")
    p.get_by_label("Model").wait_for()
    p.get_by_role("button", name="Continue", exact=True).click()
    step(tab, "Ready")
    assert app.state()["agents"]["robots"] == "claude" and roles(app)["small"] == MID


def test_a_state_that_cannot_be_read_can_be_asked_for_again(tab, app):
    ready(app)
    at = re.compile("/api/community/state$")
    tab.context.route(at, lambda r: r.fulfill(status=500, json={"detail": "It broke."}))
    p = tab.open("#/setup").page
    p.get_by_role("button", name="Try again").wait_for()
    tab.context.unroute(at)
    p.get_by_role("button", name="Try again").click()
    way(tab, "deepseek").wait_for()
