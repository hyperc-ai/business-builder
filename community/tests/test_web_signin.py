"""The sign-in page and the first-run page, in a real browser against the real backend and a strict fake of HyperC."""
from __future__ import annotations

import os

import pytest

from test_core_support import App, fake_codex, start_business, until
from test_web_support import ADA, Tab, chromium, console, ready


@pytest.fixture(scope="module")
def browser():
    with chromium() as b:
        yield b


@pytest.fixture()
def hc():
    with console() as h:
        yield h


@pytest.fixture()
def app(tmp_path, hc):
    with App(tmp_path, hyperc=hc) as a:
        yield a


@pytest.fixture()
def tab(browser, app):
    t = Tab(browser, app)
    yield t
    t.close()


def sign_in_page(tab):
    """Press the button: HyperC's page, in a tab of its own."""
    with tab.context.expect_page() as opened:
        tab.page.get_by_role("button", name="Sign in with HyperC").click()
    tab.page.get_by_text("Waiting for you to sign in").wait_for()
    return opened.value


def test_first_start_shows_only_the_choice(tab):
    p = tab.open().page
    tab.at("#/login")
    assert p.get_by_role("heading", level=1).all_text_contents() == ["Business Builder"]
    for gone in (".sidebar", "#mainnav", ".topright", ".console"):
        assert not p.locator(gone).first.is_visible(), gone
    assert p.locator(".hcbc-page").count() == 1 and not p.locator("#hcbc-key").is_visible()
    tab.no_dashes()
    tab.fits()
    tab.clean()


def test_sign_in_with_hyperc(tab, app, hc):
    tab.open("#/store/a-market")                                # (a market's link, opened while signed out)
    tab.at("#/login")
    theirs = sign_in_page(tab)
    assert app.state()["signin"]["state"] == "waiting"
    assert tab.page.evaluate("document.activeElement.textContent") == "Open the page again"
    theirs.get_by_role("button", name="Allow").click()
    tab.welcome()                                         # the app's page follows by itself
    tab.page.get_by_role("button", name="Open Business Builder").wait_for()
    s = app.state()
    assert s["signed_in"] and s["account"] == {"username": "ada"} and len(hc.live_app_keys()) == 1
    assert not s["welcome"]["done"] and not any(s["privacy"].values())
    tab.page.get_by_role("button", name="Open Business Builder").click()
    tab.at("#/store/a-market")                                  # where the member wanted to go
    assert app.state()["welcome"]["done"]
    key = hc.live_app_keys()[0]
    assert key not in tab.page.content()
    tab.bad = [b for b in tab.bad if "a-market" not in b]       # (there is no such market: the app's own page says so)
    tab.clean()


def test_cancel_here_and_at_hyperc(tab, app):
    p = tab.open().page
    sign_in_page(tab).close()
    p.get_by_role("button", name="Cancel").click()
    p.get_by_role("button", name="Sign in with HyperC").wait_for()
    assert app.state()["signin"]["state"] == "idle"
    theirs = sign_in_page(tab)
    theirs.get_by_role("button", name="Cancel").click()
    p.get_by_text("The sign-in was cancelled").wait_for()
    assert p.get_by_role("button", name="Sign in with HyperC").is_visible() and not app.state()["signed_in"]
    tab.at("#/login")
    tab.clean()


def test_reload_while_waiting_and_open_again(tab, app):
    p = tab.open().page
    first = sign_in_page(tab)
    p.reload()
    p.get_by_text("Waiting for you to sign in").wait_for()
    with tab.context.expect_page() as opened:
        p.get_by_role("button", name="Open the page again").click()
    second = opened.value
    p.get_by_role("button", name="Copy the address").wait_for()
    assert second.url != first.url
    second.get_by_role("button", name="Allow").click()
    tab.welcome()
    assert app.state()["signed_in"]
    tab.clean()


def test_a_wrong_key_then_the_right_one(tab, app):
    p = tab.open().page
    p.get_by_text("Use a P34 key instead").click()
    field = p.get_by_label("P34 key")
    go = p.get_by_role("button", name="Use this key")
    go.click()
    assert p.get_by_role("alert").text_content() == "Paste your key first."
    field.fill("hello")
    field.press("Enter")
    p.get_by_text("This is not a P34 key.").wait_for()
    assert field.input_value() == "hello" and p.evaluate("document.activeElement.id") == "hcbc-key"
    field.fill("test-" + "Z" * 32)
    go.click()
    p.get_by_text("HyperC does not know this key.").wait_for()
    assert not app.state()["signed_in"]
    field.fill(ADA)
    go.click()
    tab.welcome()
    assert app.state()["account"] == {"username": "ada"}
    assert ADA not in p.content() and not any(ADA in u for _m, u in tab.requests)
    tab.clean("422 POST /api/login", "401 POST /api/login")


def test_not_offered(browser, hc, tmp_path):
    hc.console_on = False                                       # HyperC without this sign-in: the key field is there
    with App(tmp_path, hyperc=hc) as app:
        tab = Tab(browser, app)
        p = tab.open().page
        p.get_by_text("Signing in from the app is not available yet.").wait_for()
        field = p.get_by_label("P34 key")
        assert field.is_visible() and p.get_by_role("button", name="Sign in with HyperC").count() == 0
        field.fill("test-half")
        p.wait_for_timeout(13_000)                              # it asks again by itself, and what is typed stays
        assert field.input_value() == "test-half" and tab.calls("GET", "/api/community/state") >= 2
        field.fill(ADA)
        field.press("Enter")
        tab.welcome()
        tab.clean()
        tab.close()


def test_hyperc_out_of_reach(browser, tmp_path):
    away = {"P34_API_URL": "http://127.0.0.1:9/v1", "HCB_HUB_URL": "http://127.0.0.1:9/hub",
            "HCB_CONNECT_URL": "http://127.0.0.1:9/app/connect"}
    with App(tmp_path, env=away) as app:
        tab = Tab(browser, app)
        p = tab.open().page
        p.get_by_text("HyperC could not be reached").wait_for()
        p.get_by_label("P34 key").fill(ADA)
        p.get_by_role("button", name="Use this key").click()
        p.get_by_role("alert").wait_for()
        words = p.get_by_role("alert").text_content()
        assert "Traceback" not in words and "HTTPConnection" not in words and len(words) < 200, words
        p.get_by_role("button", name="Continue without an account").click()       # that works all the same
        tab.welcome()
        tab.no_dashes()
        tab.clean("POST /api/login")
        tab.close()


def test_the_app_stopped(tab, app):
    p = tab.open().page
    p.get_by_role("button", name="Sign in with HyperC").wait_for()
    app.stop()
    p.get_by_role("button", name="Sign in with HyperC").click()
    p.get_by_text("Failed to fetch").or_(p.get_by_text("did not answer")).first.wait_for()
    assert p.get_by_role("button", name="Sign in with HyperC").is_enabled()


def test_without_an_account(tab, app):
    p = tab.open().page
    p.get_by_role("button", name="Continue without an account").click()
    tab.welcome()
    boxes = p.get_by_role("region", name="What is sent to HyperC").get_by_role("checkbox")
    boxes.first.wait_for(state="attached")
    assert [b.is_checked() for b in boxes.all()] == [False, False, False]
    p.get_by_text("Report repeated P34 failures to HyperC").click()
    p.get_by_role("button", name="Next: choose a model").click()
    tab.at("#/setup")
    p.get_by_role("heading", name="What should your robots think with?").wait_for()
    s = app.state()
    assert s["privacy"] == {"telemetry": False, "improvements_send": False, "auto_escalate": True} and s["welcome"]["done"]
    tab.go("#/models")                                          # once only
    p.reload()
    p.get_by_text("You have not added a provider yet.").wait_for()
    tab.go("#/welcome")
    p.get_by_role("heading", name="Before you start").wait_for()
    tab.no_dashes()
    tab.go("#/login")
    p.get_by_role("button", name="Go on without an account").wait_for()
    tab.clean()


def test_a_free_key(tab, app):
    """It signs in, and HyperC's models cannot be charged to it: the member is told to add one."""
    free = "free-" + "F" * 32
    p = tab.open().page
    p.get_by_text("Use a P34 key instead").click()
    p.get_by_label("P34 key").fill(free)
    p.get_by_role("button", name="Use this key").click()
    p.get_by_role("button", name="Next: choose a model").click()
    tab.at("#/setup")
    tab.go("#/models")
    p.get_by_text("Your free P34 key cannot pay for HyperC's models.").wait_for()
    tab.go("#/tasks")
    p.locator(".hcbc-missing").get_by_text("A model to think with").wait_for()
    tab.go("#/settings")
    p.get_by_text("There is no model yet. Robots need one.").wait_for()
    p.locator(".acctbtn").first.click()
    p.locator(".acctmenu").get_by_text("Sign out").click()       # there is a key to remove
    tab.at("#/login")
    p.get_by_role("button", name="Sign in with HyperC").wait_for()
    assert not app.state()["signed_in"]
    tab.clean()


def test_the_first_run_page_comes_before_the_others(tab, app):
    ready(app, welcome=False)
    p = tab.open("#/settings").page
    tab.welcome()
    tab.go("#/models")                                          # (ours as well)
    tab.welcome()
    p.reload()
    p.get_by_role("heading", name="Before you start").wait_for()
    tab.welcome()
    tab.clean()


def test_sign_out_from_the_menu(tab, app, hc):
    p = tab.open().page
    sign_in_page(tab).get_by_role("button", name="Allow").click()
    tab.welcome()
    p.get_by_role("button", name="Open Business Builder").click()
    tab.at("#/")
    p.locator("#acctbtn, .acctbtn").first.click()
    menu = p.locator(".acctmenu")
    assert menu.get_by_role("menuitem", name="Models").count() == 1
    menu.get_by_text("Sign out").click()
    tab.at("#/login")
    p.get_by_role("heading", name="With a HyperC account").wait_for()
    p.locator(".banner.info").wait_for()                         # what became of the key at HyperC
    assert not hc.live_app_keys() and not app.state()["signed_in"]
    assert tab.calls("POST", "/api/logout") == 1                # (the app's own handler did not run as well)
    assert "ada" not in p.inner_text("body")
    p.reload()
    p.get_by_role("heading", name="With a HyperC account").wait_for()
    assert p.locator(".banner.info").count() == 0               # said once
    tab.clean()


def test_with_a_robot_at_work(browser, hc, tmp_path):
    """A real robot runs on HyperC's model: its folder opens from the console, and signing out asks before it stops it."""
    codex = fake_codex(tmp_path / "codex", "sleep 300")
    manager, opened = tmp_path / "bin" / "xdg-open", tmp_path / "opened"
    manager.parent.mkdir()
    manager.write_text(f'#!/bin/sh\necho "$1" >> "{opened}"\n')
    manager.chmod(0o755)
    env = {"HCB_CODEX_BIN": str(codex), "PATH": f"{manager.parent}:{os.environ['PATH']}"}
    with App(tmp_path, hyperc=hc, env=env) as app:
        ready(app, key=ADA)
        folder = start_business(app)
        assert until(lambda: app.state()["hyperc_runs"] == 1, 40), app.said[-2000:]
        tab = Tab(browser, app)
        p = tab.open("#/settings").page
        p.locator("#console .chline").get_by_role("button", name="Open the folder").click()
        p.get_by_text("The folder opens in your file manager.").wait_for()
        assert opened.read_text().split() == [str(folder)]

        def press():
            p.locator(".acctbtn").first.click()
            p.locator(".acctmenu").get_by_text("Sign out").click()
            p.get_by_text("1 robot works on HyperC's models. Signing out stops it.").wait_for()
            assert p.locator(".acctmenu").count() == 0
            tab.no_dashes()
            return p.locator("#overlay .modal")
        press().get_by_role("button", name="Stay signed in").click()
        p.locator("#overlay .modal").wait_for(state="detached")
        assert app.state()["signed_in"] and app.state()["hyperc_runs"] == 1
        press().get_by_role("button", name="Sign out").click()
        tab.at("#/login")
        p.get_by_role("heading", name="With a HyperC account").wait_for()
        assert not app.state()["signed_in"] and app.state()["hyperc_runs"] == 0
        tab.clean("409 POST /api/logout")
        tab.close()


def test_a_privacy_switch_is_saved_when_pressed(tab, app):
    ready(app, welcome=False)
    p = tab.open().page
    tab.welcome()
    with p.expect_response("**/api/settings"):
        p.get_by_text("Report repeated P34 failures to HyperC").click()
    p.get_by_text("Only what is turned on below is sent.").wait_for()
    s = app.state()
    assert s["privacy"] == {"telemetry": False, "improvements_send": False, "auto_escalate": True} and not s["welcome"]["done"]
    p.reload()                                                  # the page was left without its button
    tab.welcome()
    boxes = p.get_by_role("region", name="What is sent to HyperC").get_by_role("checkbox")
    boxes.first.wait_for(state="attached")
    assert [b.is_checked() for b in boxes.all()] == [False, False, True]
    tab.clean()


def test_what_hyperc_s_engine_is(tab):
    p = tab.open().page
    p.get_by_text("HyperC's engine, called P34, learns from your past offers and results, then picks what to buy and how much.").wait_for()
    p.get_by_text("HyperC's engine is not there.").wait_for()
    tab.no_dashes()


def test_sign_out_that_hyperc_did_not_hear(tab, app, hc):
    p = tab.open().page
    sign_in_page(tab).get_by_role("button", name="Allow").click()
    tab.welcome()
    hc.revoke_down = True
    tab.go("#/login")
    p.get_by_text("You are signed in as @ada.").wait_for()
    p.get_by_role("button", name="Sign out").click()
    banner = p.locator(".banner.info")
    banner.wait_for()
    assert "remove" in banner.inner_text().lower() or "revoke" in banner.inner_text().lower(), banner.inner_text()
    assert not app.state()["signed_in"]
    tab.clean()


def test_signed_out_elsewhere_while_a_tab_is_open(tab, app):
    ready(app, key=ADA)
    p = tab.open("#/settings").page
    p.get_by_role("heading", name="This computer").wait_for()
    assert app.post("/api/logout").status_code == 200
    p.reload()
    tab.at("#/login")
    p.get_by_role("button", name="Sign in with HyperC").wait_for()
    tab.clean()


# ---- Settings: the card "HyperC connection"

def connection(tab):
    return tab.page.get_by_role("region", name="HyperC connection")


def allow(tab, button):
    with tab.context.expect_page() as opened:
        connection(tab).get_by_role("button", name=button).click()
    connection(tab).get_by_text("Waiting for you to sign in").wait_for()
    opened.value.get_by_role("button", name="Allow").click()


@pytest.mark.parametrize("width", ["wide", "narrow"])
def test_the_connection_card(browser, app, hc, width):
    tab = Tab(browser, app, width)
    ready(app, key=ADA)
    p, card = tab.open("#/settings").page, connection(tab)
    card.get_by_text("Connected with a P34 key that was pasted here").wait_for()
    assert p.locator(".hcbc-settings > section").first.get_attribute("aria-label") == "HyperC connection"
    allow(tab, "Sign in again")
    card.get_by_text("Signed in on HyperC's page").wait_for()
    tab.at("#/settings")
    p.get_by_text("Connected as @").first.wait_for()
    # another account, and back out of it
    with tab.context.expect_page():
        card.get_by_role("button", name="Use another account").click()
    card.get_by_text("press “Not you? Use another account” first").wait_for()
    tab.no_dashes(); tab.fits()
    card.get_by_role("button", name="Cancel").click()
    # a key in place of it: a wrong one changes nothing
    card.get_by_role("button", name="Replace the key").click()
    p.get_by_label("P34 key", exact=True).fill("nonsense")
    card.get_by_role("button", name="Use this key").click()
    card.get_by_text("This is not a P34 key.").wait_for()
    tab.fits()
    p.get_by_label("P34 key", exact=True).fill("test-" + "B" * 32)
    card.get_by_role("button", name="Use this key").click()
    card.get_by_text("Connected with a P34 key that was pasted here").wait_for()
    assert not hc.live_app_keys()
    tab.no_dashes()
    tab.clean("422 POST /api/login")
    card.get_by_role("button", name="Sign out").click()
    tab.at("#/login")
    tab.close()


def test_the_connection_card_without_an_account(tab, app):
    ready(app)
    tab.open("#/settings")
    connection(tab).get_by_text("Not connected").wait_for()
    connection(tab).get_by_role("link", name="Sign in to HyperC").click()
    tab.at("#/login")
    tab.clean()


def ended(browser, tmp_path, act):
    """Signed in, a page open; HyperC's dashboard ends the key; `act(page)` before the app notices it."""
    from test_core_signin import QUICK
    with console() as h, App(tmp_path, hyperc=h, code=QUICK) as app:
        ready(app, key=ADA)
        tab = Tab(browser, app)
        tab.open("#/settings")
        allow(tab, "Sign in again")
        connection(tab).get_by_text("Signed in on HyperC's page").wait_for()
        act(tab.page)
        h.revoked.update(h.live_app_keys())
        assert until(lambda: not app.state()["signed_in"], 10)
        tab.page.evaluate("() => document.dispatchEvent(new Event('visibilitychange'))")       # the member comes back
        yield tab
        tab.close()


def test_an_ended_key_is_noticed_by_the_open_page(browser, tmp_path):
    for tab in ended(browser, tmp_path, lambda p: None):
        tab.at("#/login")
        tab.page.get_by_text("was ended there").first.wait_for()


def test_an_ended_key_does_not_throw_away_what_is_typed(browser, tmp_path):
    def typing(p):
        connection_card = p.get_by_role("region", name="HyperC connection")
        connection_card.get_by_role("button", name="Replace the key").click()
        p.get_by_label("P34 key", exact=True).press_sequentially("test-half")
    for tab in ended(browser, tmp_path, typing):
        note = tab.page.locator(".hcbc-ended")
        note.wait_for()
        assert "was ended there" in note.inner_text() and tab.page.evaluate("location.hash") == "#/settings"
        note.get_by_role("button", name="Sign in again").click()
        tab.at("#/login")


# ---- what this computer has, in the sign-in page's words

def without(tab):
    return tab.page.get_by_role("region", name="Without an account")


def test_web_signin_promises_the_claude_plan_only_where_it_is(tab):
    tab.open()
    without(tab).get_by_text("Robots think with your ChatGPT or Claude plan, a key of your own").wait_for()
    tab.answers_with("/api/community/state", lambda s: s.update(hidden=[*s["hidden"], "claude"]))       # (as on Windows)
    tab.page.reload()
    without(tab).get_by_text("Robots think with your ChatGPT plan, a key of your own").wait_for()
    assert "Claude" not in without(tab).inner_text()
    tab.no_dashes()
    tab.clean()


@pytest.mark.parametrize("state, words", [("missing", "The model's files are not here. Install the app again."),
                                          ("failed", "The model on this computer did not start. Settings says what to do.")])
def test_web_signin_does_not_promise_a_broken_model(tab, state, words):
    engine = {"state": "ready", "words": ""}
    tab.answers_with("/api/community/state", lambda s: s["engine"].update(in_force="local", local={**s["engine"]["local"], **engine}))
    p = tab.open().page
    without(tab).get_by_text("A new model on this computer picks what to buy").wait_for()
    assert "the model on this computer does this for free" in p.locator("#main").inner_text()
    engine.update(state=state, words="The model's files are not here. Install the app again." if state == "missing" else "Press Try again.")
    p.reload()
    without(tab).get_by_text(words).wait_for()
    said = p.locator("#main").inner_text()
    for untrue in ("free", "A new model", "A simple model", "Try again"):
        assert untrue not in said, untrue
    tab.no_dashes()
    tab.clean()
