"""The member's ChatGPT and Claude plans in a real browser: the first-run page, Settings and the Models page, against the
real backend, OpenAI's stand-in and a script in place of Claude Code."""
from __future__ import annotations

import os
import re

import pytest

from test_core_agents import CLAUDE
from test_core_support import App
from test_models_chatgpt import openai
from test_web_support import Tab, add_provider, chromium, console, provider, ready

MID = "own/chatgpt/gpt-6.2-sol"


@pytest.fixture(scope="module")
def browser():
    with chromium() as b:
        yield b


@pytest.fixture()
def app(tmp_path):
    with console() as h, openai() as o, App(tmp_path, hyperc=h, env={"HCB_CHATGPT_AUTH_URL": o.url, "HCB_CHATGPT_API_URL": f"{o.url}/v1"}) as a:
        a.hyperc, a.openai = h, o
        yield a


@pytest.fixture(params=["wide"])
def tab(browser, app, request):
    t = Tab(browser, app, request.param)
    yield t
    t.close()


def row(tab, key):
    return tab.page.locator(f'[data-choice="{key}"]')


def button(tab, key, name):
    return row(tab, key).get_by_role("button", name=name, exact=True)


def sign_in(tab, name="Continue with ChatGPT"):
    """Press it, and OpenAI's page (the stand-in allows at once) comes back to the app in the window that opened."""
    with tab.context.expect_page() as other:
        button(tab, "chatgpt", name).click()
    other.value.get_by_text("go back to Business Builder").wait_for()
    other.value.close()


def test_the_first_page_offers_two_equal_ways(tab, app):
    ready(app, welcome=False)
    p = tab.open("#/welcome").page
    row(tab, "own").wait_for()
    assert [r.get_attribute("data-choice") for r in p.locator("[data-choice]").all()] == ["own", "hyperc"]
    first = [r.locator(".btn").all() for r in p.locator("[data-choice]").all()]
    assert [[b.inner_text() for b in r] for r in first] == [["Set up my models"], ["Sign in to HyperC"]]
    assert len({r[0].get_attribute("class") for r in first}) == 1               # none is dressed as the better one
    said = p.get_by_role("region", name="What robots think with").inner_text()
    assert "ChatGPT or Claude plan, or a DeepSeek key" in said
    tab.no_dashes()
    if SHOTS := os.environ.get("WEB_SHOTS"):
        p.screenshot(path=f"{SHOTS}/welcome.png", full_page=True)
    tab.page.set_viewport_size({"width": 420, "height": 900})
    assert p.evaluate("document.documentElement.scrollWidth <= innerWidth")
    tab.clean()


def test_claudes_own_terms_are_said_where_it_is_connected(tab, app):
    ready(app)
    tab.open("#/settings")
    said = row(tab, "claude").inner_text()
    for words in ("Anthropic's own terms apply", "ordinary individual use", "robots run unattended", "need a second model", "this app never sees it"):
        assert words in said
    assert row(tab, "claude").get_by_role("link", name=re.compile("Anthropic's terms")).get_attribute("href") == "https://www.anthropic.com/legal/consumer-terms"
    tab.clean()


def test_chatgpt_from_settings_to_the_sign_out(tab, app):
    ready(app)
    p = tab.open("#/settings").page
    sign_in(tab)
    p.get_by_text("You're using your ChatGPT plan.").wait_for()
    assert "Using ChatGPT plan of ada@example.com" in row(tab, "chatgpt").inner_text()
    assert row(tab, "chatgpt").get_by_text("Runs the robots").is_visible()             # the first model of a new home
    assert row(tab, "chatgpt").get_by_role("link", name=re.compile("Manage usage")).get_attribute("href") == "https://chatgpt.com/settings/usage"
    button(tab, "chatgpt", "Got it").click()
    p.get_by_text("You're using your ChatGPT plan.").wait_for(state="detached")

    tab.go("#/models")
    card = p.locator('article[data-provider="chatgpt"]')
    card.wait_for()
    text = card.inner_text()
    assert "Counts toward your plan" in text and "$" not in text and "No price" not in text and "daily limit" not in text
    assert not p.get_by_role("heading", name="What your own models cost").is_visible()
    assert p.locator("#hcbc-role-robot").input_value() == MID
    card.locator(f'[data-at="medit:{MID}"]').click()
    assert p.locator("#overlay .modal").get_by_text("Prices in dollars").count() == 0
    p.keyboard.press("Escape")
    button(tab, "chatgpt", "Sign out").click()
    button(tab, "chatgpt", "Continue with ChatGPT").wait_for()
    assert app.openai.revoked and app.state()["chatgpt"]["state"] == "out"
    p.locator("#hcbc-role-robot option", has_text="not signed in to ChatGPT").first.wait_for(state="attached")
    tab.no_dashes()
    # neither a token nor the code came to the page's requests, or into the app's output
    assert not re.search(r"\b(at|rt)\.[0-9a-f]{32}|code-[0-9a-f]{32}", app.said + str(tab.requests))
    tab.clean()


def test_waiting_can_be_ended_and_a_refusal_is_said(tab, app):
    ready(app)
    p = tab.open("#/settings").page
    app.openai.say["deny"] = True
    with tab.context.expect_page() as other:
        button(tab, "chatgpt", "Continue with ChatGPT").click()
    other.value.get_by_text("was not allowed").wait_for()
    row(tab, "chatgpt").get_by_role("status").filter(has_text="Nothing was changed").wait_for()
    # a page that nobody finishes
    tab.context.route("**/api/accounts/authorize**", lambda r: r.fulfill(body="<p>OpenAI", content_type="text/html"))
    button(tab, "chatgpt", "Continue with ChatGPT").click()
    p.get_by_text("Waiting for you to sign in").wait_for()
    assert button(tab, "chatgpt", "Open the page again").is_visible() and button(tab, "chatgpt", "Copy the address").is_visible()
    button(tab, "chatgpt", "Cancel").click()
    button(tab, "chatgpt", "Continue with ChatGPT").wait_for()
    tab.no_dashes()
    tab.clean()


def test_a_plan_that_was_not_shared_a_used_up_one_and_an_ended_one(tab, app):
    ready(app)
    state = {"state": "no_plan", "failed": False, "words": "You are signed in, but this app may not use your ChatGPT plan.", "email": "ada@example.com",
             "known": True, "notice": False, "model": MID, "trouble": None, "usage": "https://chatgpt.com/settings/usage"}
    tab.answers_with("/api/community/state", lambda s: s.update(chatgpt=state))
    p = tab.open("#/settings").page
    with tab.context.expect_page() as other:
        button(tab, "chatgpt", "Allow it on OpenAI's page").click()
    other.value.close()
    assert app.openai.asked[-1]["prompt"] == "consent"
    state.update(state="on", trouble={"kind": "limit", "words": "Your plan's limit is reached. It starts again at 14:00."})
    tab.open("#/settings")
    p.reload()
    p.get_by_text("Usage limit reached.").wait_for()
    assert "14:00" in row(tab, "chatgpt").inner_text() and row(tab, "chatgpt").get_by_role("link", name=re.compile("Manage usage")).count() == 1
    state.update(state="ended", trouble=None, words="Your ChatGPT sign-in has ended.")
    p.reload()
    row(tab, "chatgpt").get_by_text("Your ChatGPT sign-in has ended.").wait_for()
    assert button(tab, "chatgpt", "Continue with ChatGPT").is_visible()
    tab.clean()


def test_claude_code_is_signed_in_to_in_its_own_terminal_and_runs_the_robots(tab, app):
    ready(app)
    b = app.home / "agents/claude/home/.local/bin/claude"
    b.parent.mkdir(parents=True)
    b.write_text(CLAUDE)
    b.chmod(0o755)
    p = tab.open("#/settings").page
    button(tab, "claude", "Sign in to Claude Code").click()
    d = p.locator(".termov")
    d.get_by_text("Claude Code keeps the sign-in itself").wait_for()
    d.locator('input[type="password"]').fill("good")
    d.get_by_role("button", name="Send", exact=True).click()
    d.get_by_text("Signed in. Claude Code keeps the sign-in itself.").first.wait_for()
    d.get_by_role("button", name="Close", exact=True).click()
    button(tab, "claude", "Use it for robots").click()
    row(tab, "claude").get_by_text("Runs the robots").wait_for()
    assert app.state()["agents"]["robots"] == "claude"
    tab.no_dashes()
    # the app's own Agents section says whose terms count
    tab.go("#/settings?s=agents")
    p.locator(".agcard [data-claude-terms]").first.wait_for(state="attached")
    assert p.locator(".agcard [data-claude-terms]").count() == 1
    tab.clean()


def test_a_console_key_is_not_called_the_plan(tab, app):
    """Who pays is said, and the way to the plan stays open."""
    ready(app)
    b = app.home / "agents/claude/home/.local/bin/claude"
    b.parent.mkdir(parents=True)
    b.write_text(CLAUDE)
    b.chmod(0o755)
    said = {"via": "key"}
    tab.answers_with("/api/community/state", lambda s: s["agents"]["claude"].update(signed_in=True, ready=True, reason="", **said))
    p = tab.open("#/settings").page
    row(tab, "claude").get_by_text("Claude Code uses your Claude Console key. Anthropic bills it per use, not to your plan.").wait_for()
    assert "Claude Code is signed in" not in row(tab, "claude").inner_text() and button(tab, "claude", "Use it for robots").is_visible()
    tab.no_dashes()
    button(tab, "claude", "Sign in with your plan instead").click()
    p.locator(".termov").get_by_text("Claude Code keeps the sign-in itself").wait_for()
    p.locator(".termov").get_by_role("button", name=re.compile("Close|Stop")).first.click()
    said["via"] = "plan"
    p.reload()
    row(tab, "claude").get_by_text("Claude Code is signed in.").wait_for()
    assert button(tab, "claude", "Sign in with your plan instead").count() == 0
    tab.clean()


def test_from_claude_back_to_chatgpt(tab, app):
    """One press changes both: who runs the robots, and the model they think with."""
    ready(app)
    with provider() as f:
        add_provider(app, f)
        tab.open("#/settings")
        sign_in(tab)
        with_claude = {"on": True}
        tab.answers_with("/api/community/state", lambda s: with_claude["on"] and s["agents"].update(robots="claude"))
        tab.page.reload()
        button(tab, "chatgpt", "Use it for robots").click()
        with_claude["on"] = False
        tab.page.wait_for_function("() => document.body.textContent.includes('It is used from the next run')")
        assert tab.calls("POST", "/api/agents/use") == 1 and tab.calls("POST", "/api/community/models/roles") == 1
        assert app.state()["agents"]["model"] == MID
    tab.clean()


def test_hyperc_from_the_first_page(tab, app):
    ready(app, welcome=False)
    p = tab.open("#/welcome").page
    with tab.context.expect_page() as other:
        button(tab, "hyperc", "Sign in to HyperC").click()
    other.value.get_by_role("button", name="Allow").click()
    row(tab, "hyperc").get_by_text("You are signed in.").wait_for()
    assert p.evaluate("location.hash") == "#/welcome"
    tab.clean()


def test_where_claude_code_cannot_run_nothing_speaks_of_it(tab, app):
    ready(app, welcome=False)
    tab.answers_with("/api/community/state", lambda s: s["hidden"].append("claude"))
    p = tab.open("#/welcome").page
    row(tab, "own").wait_for()
    assert "Claude" not in p.locator('section[aria-label="What robots think with"]').inner_text()
    tab.go("#/setup")
    p.locator('[data-way="chatgpt"]').wait_for()
    assert p.locator('[data-way="claude"]').count() == 0 and "Claude" not in p.locator(".hcbc-setup").inner_text()
    tab.clean()
