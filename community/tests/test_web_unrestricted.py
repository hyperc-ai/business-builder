"""The question about the Business chat without a closed space, where it is asked, and the switch in Settings."""
from __future__ import annotations

import sys

import pytest

from test_core_support import App, fake_codex
from test_web_support import ADA, Tab, a_business, chromium, console, ready

pytestmark = pytest.mark.skipif(not sys.platform.startswith("linux"), reason="a Linux without a jail stands in for Windows")
OPEN = {"HCB_UGS_BWRAP": "off"}
WINDOWS = "from hcb_community import host, unjailed\nunjailed.prominent = lambda: True\nhost.main()"
TITLE = "Turn on the Business chat?"
SWITCH = "Run them without a closed space"


@pytest.fixture(scope="module")
def browser():
    with chromium() as b:
        yield b


@pytest.fixture(scope="module")
def lab(tmp_path_factory):
    """An app that offers it as on Windows, signed in, with a business."""
    folder = tmp_path_factory.mktemp("offered")
    env = {**OPEN, "HCB_CODEX_BIN": str(fake_codex(folder / "bin", "exit 1"))}
    with console() as h, App(folder, hyperc=h, env=env, code=WINDOWS) as a:
        ready(a, key=ADA)
        a.bid = a_business(a)["id"]
        yield a


@pytest.fixture
def off(lab):
    assert lab.post("/api/community/unrestricted", {"on": False, "v": 1}).status_code == 200
    return lab


def test_the_chat_button_asks_once(browser, off):
    """One question, nothing before the box is ticked, and then the chat is there and open."""
    tab = Tab(browser, off)
    p = tab.open(f"#/b/{off.bid}").page
    p.locator("#chatbtn").click()
    box = p.get_by_role("dialog").filter(has_text=TITLE)
    box.wait_for()
    assert p.locator(".bch-whypop").count() == 0
    words = box.inner_text()
    for said in ("no closed space", "read, change and delete your files", "can mislead it", "company that runs its model", "backup"):
        assert said in words, said
    go = box.get_by_role("button", name="Turn on")
    assert go.is_disabled()
    tab.no_dashes()
    tab.fits()
    box.get_by_role("button", name="Not now").click()
    box.wait_for(state="detached")
    assert tab.calls("POST", "/api/community/unrestricted") == 0 and not off.state()["unrestricted"]["on"]
    p.locator("#chatbtn").click()
    box.wait_for()
    box.get_by_label("I understand, and I use it at my own risk.").check()
    with p.expect_navigation():
        go.click()
    p.locator("#bizchat .bch-foot, #bizchat").first.wait_for()
    p.get_by_text("can reach everything on this computer").first.wait_for()
    assert off.state()["unrestricted"]["on"] and tab.calls("POST", "/api/community/unrestricted") == 1
    p.reload()                                                  # never asked again
    p.get_by_text("can reach everything on this computer").first.wait_for()
    assert p.get_by_role("dialog").filter(has_text=TITLE).count() == 0
    tab.clean()
    tab.close()


@pytest.mark.parametrize("width", ["wide", "narrow"])
def test_the_switch_in_settings(browser, off, width):
    tab = Tab(browser, off, width)
    p = tab.open("#/settings").page
    card = p.get_by_role("region", name="Business chat")
    switch = card.get_by_label(SWITCH)
    switch.wait_for(state="attached")
    assert not switch.is_checked()
    press = card.locator("label").filter(has_text=SWITCH)
    press.click()
    box = p.get_by_role("dialog").filter(has_text=TITLE)
    box.get_by_role("button", name="Not now").click()
    box.wait_for(state="detached")
    assert not switch.is_checked() and not off.state()["unrestricted"]["on"]
    press.click()
    box.get_by_label("I understand, and I use it at my own risk.").check()
    box.get_by_role("button", name="Turn on").click()
    card.get_by_text("On since").wait_for()
    assert switch.is_checked() and off.state()["unrestricted"]["on"]
    card.get_by_text("The chat uses").wait_for()
    tab.fits()
    tab.no_dashes()
    press.click()
    card.get_by_text("On since").wait_for(state="detached")
    assert not switch.is_checked() and not off.state()["unrestricted"]["on"]
    tab.clean()
    tab.close()


def test_off_that_could_not_be_saved_shows_as_off(browser, off):
    assert off.post("/api/community/unrestricted", {"on": True, "v": 1}).status_code == 200
    tab = Tab(browser, off)
    p = tab.open("#/settings").page
    card = p.get_by_role("region", name="Business chat")
    card.get_by_text("On since").wait_for()
    kept = off.home / "community"
    kept.chmod(0o500)
    try:
        card.locator("label").filter(has_text=SWITCH).click()
        p.get_by_text("It is off now, but this could not be saved. It may be on again after a restart.").wait_for()
        card.get_by_text("On since").wait_for(state="detached")
        assert not card.get_by_label(SWITCH).is_checked() and not off.state()["unrestricted"]["on"]
    finally:
        kept.chmod(0o700)
    tab.bad = [b for b in tab.bad if "/api/community/share" not in b]      # (that card keeps files in the same folder)
    tab.clean("500 POST /api/community/unrestricted")
    tab.close()


def test_its_heading_is_level_with_its_neighbours(browser, off):
    """A part of its own on the first-run page (h2), one of the cards on Settings (h3)."""
    tab = Tab(browser, off)
    p = tab.open("#/welcome").page
    heading = lambda n: p.get_by_role("heading", name="Business chat and deep mode", level=n)  # noqa: E731
    heading(2).wait_for()
    tab.go("#/settings")
    heading(3).wait_for()
    assert heading(2).count() == 0
    tab.clean()
    tab.close()


def test_a_refusal_is_said_in_the_dialog(browser, off):
    tab = Tab(browser, off)
    tab.answers_with("/api/community/state", lambda s: s["unrestricted"].update(v=0))
    p = tab.open("#/settings").page
    card = p.get_by_role("region", name="Business chat")
    card.locator("label").filter(has_text=SWITCH).click()
    box = p.get_by_role("dialog").filter(has_text=TITLE)
    box.get_by_label("I understand, and I use it at my own risk.").check()
    box.get_by_role("button", name="Turn on").click()
    box.get_by_text("The text has changed").wait_for()
    assert not off.state()["unrestricted"]["on"]
    tab.clean("409 POST /api/community/unrestricted")
    tab.close()


def test_a_chat_without_a_model_leads_to_the_models(browser, lab):
    """The robots work in an agent the chat cannot use: it says so, and HyperC's model is used after a yes only."""
    assert lab.post("/api/community/unrestricted", {"on": True, "v": 1}).status_code == 200
    why = "Your robots work in Claude Code, and the Business chat cannot use it."

    def needs(s):
        s["unrestricted"]["model"].update(why=why, ask=True)
    tab = Tab(browser, lab)
    tab.answers_with("/api/community/state", needs)
    tab.answers_with(f"/api/businesses/{lab.bid}/chat", lambda s: s.update(available=False, why=why, chats=[], chat=None))
    p = tab.open(f"#/b/{lab.bid}").page
    pop = p.locator(".bch-whypop")
    for _ in range(30):                                          # (the app does nothing on a click before it knows the chat)
        p.locator("#chatbtn").click()
        if pop.count():
            break
        p.wait_for_timeout(500)
    pop.get_by_text(why).wait_for()
    assert pop.get_by_role("link", name="Open Models").get_attribute("href") == "#/models"
    assert not lab.state()["unrestricted"]["model"]["hyperc"]
    with p.expect_navigation():
        pop.get_by_role("button", name="Use HyperC's model").click()
    assert lab.state()["unrestricted"]["model"]["hyperc"] is True
    tab.go("#/settings")
    p.get_by_role("region", name="Business chat").get_by_role("button", name="Do not allow it").click()
    p.wait_for_function("() => fetch('/api/community/state').then(r => r.json()).then(s => s.unrestricted.model.hyperc === false)")
    tab.clean()
    tab.close()


def test_older_chats_show_the_way_back(browser, off):
    """With chats of before, the panel is open although the chat is off: the way back is a button beside the reason."""
    off.post("/api/community/unrestricted", {"on": True, "v": 1})
    assert off.post(f"/api/businesses/{off.bid}/chats").status_code == 200
    off.post("/api/community/unrestricted", {"on": False, "v": 1})
    tab = Tab(browser, off)
    p = tab.open(f"#/b/{off.bid}").page
    if not p.locator("#bizchat .hcbc-chatways").first.is_visible():
        p.locator("#chatbtn").click()
    p.locator("#bizchat .hcbc-chatways").get_by_role("button", name="Turn it on").click()
    p.get_by_role("dialog").filter(has_text=TITLE).wait_for()
    tab.clean()
    tab.close()


def test_a_linux_without_a_jail_has_it_in_settings_only(browser, tmp_path):
    with console() as h, App(tmp_path, hyperc=h, env=OPEN) as a:
        ready(a, key=ADA)
        bid = a_business(a)["id"]
        tab = Tab(browser, a)
        p = tab.open(f"#/b/{bid}").page
        p.get_by_role("heading", name="Used lenses").first.wait_for()
        assert not p.locator("#chatbtn").is_visible()
        tab.go("#/settings")
        card = p.get_by_role("region", name="Business chat")
        card.get_by_label(SWITCH).wait_for(state="attached")
        p.get_by_role("region", name="This computer").get_by_text("You can turn them on below").wait_for()
        tab.clean()
        tab.close()


def test_with_a_jail_there_is_nothing_to_ask(browser, off):
    tab = Tab(browser, off)
    tab.answers_with("/api/community/state", lambda s: s["unrestricted"].update(offered=False, on=False))
    p = tab.open("#/settings").page
    p.get_by_role("region", name="This computer").wait_for()
    assert not p.get_by_role("region", name="Business chat").is_visible()
    tab.clean()
    tab.close()
