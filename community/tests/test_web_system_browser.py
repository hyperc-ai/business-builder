"""The installed browser on the pages: the card on Settings, and the Browser tab while a window is the member's."""
from __future__ import annotations

import pytest

from test_core_support import App, serve, until
from test_core_system_browser import Site, display, running, with_real
from test_web_support import Tab, a_business, chromium, ready


@pytest.fixture(scope="module")
def browser():
    with chromium() as b:
        yield b


@with_real
@pytest.mark.parametrize("width", ["wide", "narrow"])
def test_the_switch_and_whose_robots_use_it(browser, tmp_path, width):
    with display() as d, App(tmp_path, env={"DISPLAY": d}) as a:
        ready(a)
        lens, maps = a_business(a), a_business(a, "Old maps")
        tab = Tab(browser, a, width)
        p = tab.open("#/settings").page
        card = p.get_by_role("region", name="Installed browser")
        for said in ("upload files", "separate profile", "do not see your own tabs"):
            assert said in card.inner_text()
        assert card.locator("select").count() == 0
        card.get_by_text("Let robots use a browser").click()
        card.get_by_label("Businesses").wait_for()
        assert a.state()["system_browser"]["on"] is True and a.state()["system_browser"]["only"] is None
        card.get_by_label("Businesses").select_option("some")
        card.get_by_label("Old maps").focus()
        p.keyboard.press("Space")
        assert until(lambda: len(a.state()["system_browser"]["only"] or ()) == 1)
        assert a.state()["system_browser"]["only"] == [lens["id"]]
        p.wait_for_timeout(300)
        assert p.evaluate("document.activeElement.dataset.at") == maps["id"]            # (the card was drawn anew)
        tab.fits()
        tab.no_dashes()
        for bid, there in ((maps["id"], 0), (lens["id"], 1)):
            tab.go(f"#/b/{bid}/browser")
            p.locator(".hcbc-window").wait_for(state="attached")
            assert p.get_by_role("button", name="Sign in without the robot").count() == there
        tab.go("#/settings")
        card.get_by_text("Let robots use a browser").click()
        assert until(lambda: not a.state()["system_browser"]["on"])
        tab.clean()


@with_real
def test_a_sign_in_without_the_robot_from_the_browser_tab(browser, tmp_path):
    site = Site()
    with display() as d, serve(site.app) as url, App(tmp_path, env={"DISPLAY": d}) as a:
        ready(a)
        bid = a_business(a)["id"]
        a.post("/api/community/system-browser", {"on": True, "only": None, "which": ""}).raise_for_status()
        a.http.post(f"/api/businesses/{bid}/browser/input", json={"type": "open", "url": url + "/login"}).raise_for_status()
        tab = Tab(browser, a)
        p = tab.open(f"#/b/{bid}/browser").page
        p.get_by_role("button", name="Sign in without the robot").click()
        p.get_by_role("heading", name="The window is yours").wait_for(timeout=60000)
        assert not p.locator(".livebrowser").is_visible() and running(a, "window-")[0].endswith("/login")
        p.get_by_role("button", name="Give back to the robot").click()
        p.locator(".livebrowser").wait_for()
        p.get_by_role("button", name="Sign in without the robot").wait_for()
        assert a.http.get(f"/api/businesses/{bid}/browser/state").json()["control"]["who"] == "robot"
        assert a.state()["system_browser"]["yours"] == {}
        tab.clean()


def test_what_the_pages_say_in_every_state(browser, tmp_path):
    """The states a real browser gets into rarely: put into the app's own answer."""
    with App(tmp_path, env={"PLAYWRIGHT_BROWSERS_PATH": str(tmp_path / "none")}) as a:
        ready(a)
        bid = a_business(a)["id"]
        both = [{"id": "chrome", "name": "Google Chrome"}, {"id": "edge", "name": "Microsoft Edge"}]
        fine = {"on": True, "which": "chrome", "only": None, "found": both, "name": "Google Chrome", "why": "", "able": True, "trouble": "",
                "yours": {}, "fell": [], "elsewhere": []}
        mine, saved = {}, []
        tab = Tab(browser, a)

        def answer(route):
            r = route.fetch()
            route.fulfill(response=r, json={**r.json(), "system_browser": {**fine, **mine}})

        def save(route):
            saved.append(route.request.post_data_json)
            route.fulfill(json={**a.state(), "system_browser": {**fine, **mine}})
        tab.page.route("**/api/community/state", answer)
        tab.page.route("**/api/community/system-browser", save)

        def look(at: str, **now) -> str:
            mine.clear()
            mine.update(now)
            tab.go("#/services")
            p = tab.open(at).page
            p.reload()
            p.wait_for_timeout(1500)
            return p.locator("main").inner_text()
        page, here = f"#/b/{bid}/browser", "Robots of this business work in a Google Chrome window"
        assert here in look(page)
        assert tab.page.locator(".hcbc-nobrowser").count() == 0
        said = look(page, fell=[bid], trouble="Google Chrome could not be opened: it said no. Robots use their own browser instead.")
        assert here not in said and "it said no" in said and tab.page.locator(".hcbc-nobrowser").count() == 1
        assert here not in look(page, elsewhere=[bid], fell=[bid]) and "could not be opened" not in tab.page.locator("main").inner_text()
        assert tab.page.locator(".hcbc-nobrowser").count() == 0 and tab.page.locator(".livebrowser").is_visible()
        # it works, does not start, and works again, while the member looks at it
        look(page)
        for now, cards in (({"fell": [bid], "trouble": "It said no."}, 1), ({}, 0), ({"fell": [bid], "trouble": "It said no."}, 1), ({"elsewhere": [bid]}, 0)):
            mine.clear()
            mine.update(now)
            tab.page.evaluate("""() => import("/community/web/shared.js").then(m => m.loadState())""")
            tab.page.wait_for_timeout(300)
            assert tab.page.locator(".hcbc-nobrowser").count() == cards and tab.page.locator(".livebrowser").is_visible() is (not cards), now
        assert "Sign in in the Microsoft Edge window" in look(page, yours={bid: "Microsoft Edge"})
        assert "Robots still need" not in look("#/") or "The robots' browser" not in tab.page.locator(".hcbc-missing").inner_text()
        assert "The robots' browser" in look("#/", only=[])
        assert "HyperC Bot needs this one" in look("#/settings")
        # the chosen one was uninstalled: there is a way on, whether the switch is on or off
        gone = {"which": "edge", "found": both[:1], "name": ""}
        look("#/settings", **gone, why="Microsoft Edge was not found on this computer any more. Robots use their own browser.")
        card = tab.page.get_by_role("region", name="Installed browser")
        card.get_by_label("Browser", exact=True).select_option("chrome")
        tab.page.wait_for_timeout(300)
        assert saved[-1]["which"] == "chrome" and saved[-1]["on"] is True
        look("#/settings", **gone, on=False)
        assert card.locator("input").first.is_enabled()
        look("#/settings", on=False, found=[], name="", able=False, why="No Chrome, Edge, Brave or Chromium was found on this computer.")
        assert card.locator("input").first.is_disabled()
