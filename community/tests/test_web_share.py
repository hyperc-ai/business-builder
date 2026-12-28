"""The switch "Help HyperC improve trading models" on the first-run page and on Settings: what it says, the example, what waits, and
taking it back (web/share.js)."""
from __future__ import annotations

import json
import pathlib
import time

import pytest

from fastapi.routing import APIRoute

from test_core_support import App, until
from test_web_support import Console, Tab, a_business, chromium, ready, serve

SECRET = "tulip-" + "hunter22"
SWITCH = "Help HyperC improve trading models"
NAMES = ["Business descriptions", "Code robots wrote", "Robots' conversations", "Market figures", "Trades on other members' markets", "Your agents' ideas for the product",
         "Problems with P34"]


@pytest.fixture(scope="module")
def browser():
    with chromium() as b:
        yield b


class Taker(Console):
    """HyperC. `takes`: it has the route for the data."""

    takes = False

    def _routes(self):
        app = super()._routes()
        app.router.routes[:0] = [APIRoute("/hub/health", lambda: {"ok": True, "features": {"community_data": 1} if self.takes else {}}, methods=["GET"])]
        return app


@pytest.fixture
def hyperc():
    h = Taker()
    with serve(h.app) as h.url:
        yield h


def filled(app: App) -> dict:
    """A business with a description and a program that hold a password."""
    b = a_business(app)
    folder = pathlib.Path(b["folder"])
    (folder / "business_description.md").write_text(f"Used lenses are offered every week.\nThe password is {SECRET}.\n", encoding="utf-8")
    (folder / "collectors").mkdir(exist_ok=True)
    (folder / "collectors" / "lenses.py").write_text(f'import os\nTOKEN = "{SECRET}"\nprint("looking")\n', encoding="utf-8")
    return b


def card(p):
    return p.get_by_role("region", name="What is sent to HyperC")


def switch(p):
    boxes = card(p).locator("label.switch input")
    boxes.first.wait_for(state="attached")
    assert boxes.count() == 1
    return card(p).get_by_label(SWITCH, exact=True)


@pytest.mark.parametrize("width", ["wide", "narrow"])
def test_on_the_first_page_one_switch_is_off_and_is_kept_at_once(browser, hyperc, tmp_path, width):
    with App(tmp_path, hyperc=hyperc) as a:
        ready(a, welcome=False)
        tab = Tab(browser, a, width)
        p = tab.open("#/welcome").page
        tab.welcome()
        assert switch(p).is_checked() is False
        words = card(p).inner_text()
        assert [e.inner_text().split(":")[0] for e in card(p).locator("li").all()] == NAMES and "Off. Nothing of this is sent." in words
        for said in ("It cannot find everything.", "to train and improve its models", "may publish those models", "these three for one year at most", "Your Business chat and HyperC Bot are never sent",
                     "The collected data is not sent", "Do not turn this on if"):
            assert said in words
        card(p).get_by_text("How it is sent, and how to take it back").click()
        for said in ("24 hours", "under a random number", "The terms of OpenAI and Anthropic", "cannot be taken back", "about two weeks", "storage server", "backups"):
            assert said in card(p).inner_text()
        tab.fits()
        tab.no_dashes()
        switch(p).focus()
        p.keyboard.press("Space")
        card(p).get_by_text("HyperC does not take descriptions, code and conversations now, so none of them is sent. Your choice is saved.").wait_for()
        card(p).get_by_text("On. You agreed to send all of this:").wait_for()
        assert all(a.http.get("/api/community/share").json()["kinds"].values()) and all(a.state()["privacy"].values())
        assert switch(p).is_checked() and p.evaluate("() => document.activeElement.type") == "checkbox"
        assert not a.state()["welcome"]["done"]
        p.reload()                                              # (what it says is there also when nothing was pressed)
        tab.welcome()
        card(p).get_by_text("so none of them is sent. Your choice is saved.").wait_for()
        assert switch(p).is_checked()
        switch(p).dispatch_event("click")
        card(p).get_by_text("Off. Nothing of this is sent.").wait_for()
        assert a.state()["share"]["switch"] == "off" and not any(a.state()["privacy"].values())
        tab.clean()
        tab.close()
    assert not [c for c in hyperc.calls if "community-data" in c["path"]]


def test_the_example_shows_real_data_without_its_secrets(browser, hyperc, tmp_path, monkeypatch):
    with App(tmp_path, hyperc=hyperc) as a:
        filled(ready(a))
        tab = Tab(browser, a)
        p = tab.open("#/settings").page
        switch(p).wait_for(state="attached")
        assert card(p).locator(".banner").count() == 0          # (an empty red box stood here once)
        card(p).get_by_role("button", name="See an example").click()
        box = p.locator(".hcbc-share-example")
        box.wait_for()
        words = box.inner_text()
        assert "Used lenses are offered every week." in words and 'print("looking")' in words and "Taken out: passwords and keys (1)" in words
        assert "There is nothing of this kind on this computer yet." in words and SECRET not in p.content()
        box.get_by_text("Everything that is sent, as it is").first.click()
        body = next(i for i in a.http.get("/api/community/share/preview").json()["items"] if i["kind"] == "description")["body"]
        shown = json.loads(box.locator("details pre").first.inner_text())
        assert {k: v for k, v in shown.items() if k != "business"} == {k: v for k, v in json.loads(body).items() if k != "business"}
        tab.no_dashes()
        box.get_by_role("button", name="Close").click()
        assert a.state()["share"]["on"] is False and not (a.home / "community" / "share.json").exists()
        tab.clean()
        tab.close()


# the desktop starts the same module; here its first look comes at once, not after a minute
SOON = "import sys, runpy; from hcb_community import share; share.FIRST_S = share.PASS_S = 0.5; runpy.run_module('hcb_community', run_name='__main__')"


def test_what_waits_is_read_removed_and_all_of_it_taken_back(browser, hyperc, tmp_path):
    hyperc.takes = True
    with App(tmp_path, hyperc=hyperc, code=SOON) as a:
        b = filled(ready(a))
        tab = Tab(browser, a)
        p = tab.open("#/settings").page
        switch(p).dispatch_event("click")
        card(p).get_by_text("On. You agreed to send all of this:").wait_for()
        assert until(lambda: len(a.http.get("/api/community/share/items").json()["items"]) == 2)
        p.reload()
        card(p).get_by_text("2 items wait").wait_for()
        assert "The next one goes in 23h" in card(p).inner_text() or "in 1d" in card(p).inner_text()
        card(p).get_by_role("button", name="What is waiting and what was sent").click()
        box = p.locator(".hcbc-outbox")
        code = box.locator("li").filter(has_text="Code robots wrote")
        code.get_by_role("button", name="Read").click()
        p.get_by_text('print("looking")').wait_for()
        assert SECRET not in p.content()
        p.locator(".modal").get_by_role("button", name="Back", exact=True).last.click()
        code.get_by_role("button", name="Remove").click()
        code.wait_for(state="detached")
        assert box.locator("li").count() == 1
        tab.no_dashes()
        box.get_by_role("button", name="Close").click()
        card(p).get_by_text("1 item waits").wait_for()
        time.sleep(1.2)                                         # (two more passes: it is not made again)
        assert [i["kind"] for i in a.http.get("/api/community/share/items").json()["items"]] == ["description"]
        card(p).get_by_text("Leave out a business").click()
        card(p).get_by_label(b["name"]).check()
        card(p).get_by_text("1 item waits").wait_for(state="detached")
        assert a.http.get("/api/community/share").json()["excluded"] == [b["id"]]
        card(p).get_by_role("button", name="Turn off and delete what was sent").click()
        p.get_by_role("button", name="Turn off and delete", exact=True).click()
        p.get_by_text("It is off, and nothing waits any more.").wait_for()
        assert switch(p).is_checked() is False and not any(a.state()["privacy"].values())
        v = a.http.get("/api/community/share").json()
        assert v["share_id"] is None and v["waiting"]["n"] == 0
        tab.fits()
        tab.clean()
        tab.close()
    assert not [c for c in hyperc.calls if "community-data" in c["path"]]


def test_a_choice_that_was_not_kept_is_said_and_not_shown(browser, hyperc, tmp_path):
    with App(tmp_path, hyperc=hyperc) as a:
        ready(a)
        tab = Tab(browser, a)
        p = tab.open("#/settings").page
        p.route("**/api/community/share", lambda r: r.fulfill(status=409, json={"detail": "What is sent has changed."}) if r.request.method == "POST" else r.fallback())
        switch(p).dispatch_event("click")
        card(p).get_by_text("What is sent has changed.").wait_for()
        assert switch(p).is_checked() is False
        tab.clean("409 POST")
        tab.close()


def test_an_earlier_choice_of_a_part_is_said_and_the_apps_own_switches_are_gone(browser, hyperc, tmp_path):
    with App(tmp_path, hyperc=hyperc) as a:
        ready(a)
        assert a.post("/api/settings", {"telemetry": True}).status_code == 200
        tab = Tab(browser, a)
        p = tab.open("#/settings").page
        said = card(p).get_by_text("Only a part is on. Not sent now: Business descriptions, Code robots wrote, Robots' conversations, Your agents' ideas for the product, Problems with P34.")
        said.wait_for()
        assert switch(p).is_checked()
        p.get_by_text("Market figures belong to “Help HyperC improve trading models” at the top of this page.").wait_for()
        for own in ("Send market telemetry", "Escalate repeated P34-side failures", "Your agents send improvement proposals"):
            one = p.locator("label.switch").filter(has_text=own)
            assert one.count() == 1 and not one.is_visible(), own
        card(p).get_by_role("button", name="Send all of it").click()
        card(p).get_by_text("On. You agreed to send all of this:").wait_for()
        assert a.state()["share"]["switch"] == "on" and all(a.state()["privacy"].values())
        tab.fits()
        tab.no_dashes()
        tab.clean()
        tab.close()


def test_what_the_card_says_follows_what_is_kept(browser, hyperc, tmp_path):
    """A robot turned it off, and a call that failed half-way: the switch shows what is so, not what was drawn before."""
    with App(tmp_path, hyperc=hyperc) as a:
        ready(a)
        tab = Tab(browser, a)
        p = tab.open("#/settings").page
        assert switch(p).is_checked() is False
        assert a.post("/api/community/share", {"on": True, "version": 2}).status_code == 200
        p.route("**/api/community/share", lambda r: r.fulfill(status=500, json={"detail": "It was not kept."}) if r.request.method == "POST" else r.fallback())
        switch(p).dispatch_event("click")
        card(p).get_by_text("It was not kept.").wait_for()
        card(p).get_by_text("On. You agreed to send all of this:").wait_for()
        assert switch(p).is_checked()
        assert a.post("/api/community/share", {"on": False, "version": 2}).status_code == 200
        tab.go("#/models")
        tab.go("#/settings")
        card(p).get_by_text("Off. Nothing of this is sent.").wait_for()
        assert switch(p).is_checked() is False
        assert a.post("/api/settings", {"improvements_send": True, "auto_escalate": True}).status_code == 200
        tab.go("#/models")
        tab.go("#/settings")
        card(p).get_by_text("Robots' conversations, Market figures, Trades on other members' markets.").wait_for()
        tab.clean("500 POST")
        tab.close()
