"""What the community edition changes on the app's own pages, how its pages live beside the app's router, and what happens
when the app is not the one they were written for."""
from __future__ import annotations

import pathlib
import re
import sqlite3

import pytest

from test_core_support import App
from test_web_support import ADA, Tab, a_business, add_provider, chromium, console, empty_browser_folder, own_model, provider, ready


@pytest.fixture(scope="module")
def browser():
    with chromium() as b:
        yield b


@pytest.fixture(scope="module")
def skipped(tmp_path_factory):
    with console() as h, App(tmp_path_factory.mktemp("skipped"), hyperc=h) as a:
        yield ready(a)


@pytest.fixture(scope="module")
def signed_in(tmp_path_factory):
    with console() as h, App(tmp_path_factory.mktemp("signed-in"), hyperc=h) as a:
        yield ready(a, key=ADA)


@pytest.fixture(params=["wide", "narrow"])
def width(request):
    return request.param


def test_reload_and_history(browser, skipped, width):
    tab = Tab(browser, skipped, width)
    p = tab.open("#/models").page
    heads = {"#/models": "Models", "#/login": "Business Builder", "#/welcome": "Before you start", "#/setup": "Set up your own models", "#/settings": "Settings"}
    for hash_, head in heads.items():
        tab.go(hash_)
        p.get_by_role("heading", name=head, exact=True).first.wait_for()
        p.reload()
        p.get_by_role("heading", name=head, exact=True).first.wait_for()
        assert p.locator(".hcbc-page").count() == (hash_ != "#/settings")
        tab.fits()
        tab.no_dashes()
    for hash_ in list(heads)[-2::-1]:
        p.go_back()
        tab.at(hash_)
        p.get_by_role("heading", name=heads[hash_], exact=True).first.wait_for()
        assert p.locator(".hcbc-page").count() == 1
    p.go_forward()
    p.get_by_role("heading", name="Business Builder", exact=True).wait_for()
    for _ in range(3):                                          # faster than a page can load
        for hash_ in heads:
            tab.go(hash_)
    p.get_by_role("heading", name="Settings", exact=True).wait_for()
    p.wait_for_timeout(1500)
    assert p.locator(".hcbc-page").count() == 0 and p.locator(".hcbc-settings").count() == 1
    tab.clean()
    tab.close()


def test_no_flicker(browser, skipped):
    """The app's own sign-in form and its "Not found" are never painted."""
    tab = Tab(browser, skipped)
    p = tab.open("#/tasks").page
    p.evaluate("""() => { window.__seen = []; const look = () => {
        const m = document.getElementById("main");
        if (/Not found|Log in with your P34/i.test(m.innerText) || (m.querySelector('input[type=password]') && !m.querySelector('.hcbc-page'))) window.__seen.push(m.innerText.slice(0, 80));
        window.__raf = requestAnimationFrame(look); }; look(); }""")
    for hash_ in ("#/login", "#/models", "#/setup", "#/welcome", "#/models", "#/login"):
        tab.go(hash_)
        p.wait_for_timeout(400)
    assert p.evaluate("window.__seen") == []
    tab.clean()
    tab.close()


def test_the_menu(browser, skipped, width):
    tab = Tab(browser, skipped, width)
    p = tab.open("#/tasks").page
    entry = p.locator('#mainnav a[data-nav="models"]')
    if width == "narrow":
        more = p.locator("#mainnav .navmore")
        more.click()
        entry = p.locator('.navmenu:not(.acctmenu) a[data-nav="models"]')
        assert p.locator('a[data-nav="models"]').count() == 1
    entry.click()
    tab.at("#/models")
    p.get_by_role("heading", name="Models", exact=True).wait_for()
    p.wait_for_timeout(300)
    assert p.locator(".navmenu").count() == 0
    if width == "wide":
        names = p.locator("#mainnav a").all_text_contents()
        assert names.index("Models") + 1 == names.index("Settings")
        assert "on" in entry.get_attribute("class") and p.locator("#mainnav a.on").count() == 1
    p.set_viewport_size({"width": 1000 if width == "narrow" else 760, "height": 900})
    p.wait_for_timeout(600)
    assert p.locator('#mainnav a[data-nav="models"], #mainnav .navmore').count() >= 1
    tab.clean()
    tab.close()


def test_without_an_account_nothing_untrue_is_said(browser, skipped):
    tab = Tab(browser, skipped)
    p = tab.open("#/").page
    p.locator(".hcbc-missing").get_by_text("A model to think with").wait_for()
    p.locator("#meters").get_by_text("No HyperC account").wait_for()             # (the app asks for these figures last)
    seen = [p.inner_text("body")]
    p.locator(".acctbtn").first.click()
    menu = p.locator(".acctmenu")
    assert menu.get_by_text("API console").count() == 0 and menu.get_by_text("credits").count() == 0
    menu.get_by_text("Sign in to HyperC").click()
    tab.at("#/login")
    p.get_by_role("button", name="Go on without an account").click()
    p.locator(".hcbc-missing").wait_for()
    tab.go("#/settings")
    p.get_by_role("heading", name="This computer").wait_for()
    p.get_by_role("heading", name="HyperC robot").wait_for()
    seen.append(p.inner_text("#main"))
    assert not p.locator("#set-achievements").is_visible() and not p.locator(".hubcmds").first.is_visible()
    assert p.locator(".set-jump", has_text="Achievements").count() == 0
    for wrong in ("small VM", "local testing", "Local testing", "in this workspace", "adds its token grant", "robot credits",
                  "No LLM credential", "your workspace", "let P34 choose"):
        assert not any(wrong in s for s in seen), wrong
    tab.go("#/support")
    p.locator("[data-tip*='It is not a lock.']").first.wait_for(state="attached")
    assert p.locator("[data-tip*='workspace link'], [title*='workspace link']").count() == 0
    tab.go("#/services")
    p.get_by_text("Services are not part of the community edition.").wait_for()
    assert "null" not in p.inner_text("#main")
    tab.clean()
    tab.close()


@pytest.fixture(scope="module")
def on_own_models(tmp_path_factory):
    """Without an account, on a model of the member's own, with a business that waits."""
    with console() as h, provider() as fake, App(tmp_path_factory.mktemp("own"), hyperc=h) as a:
        ready(a)
        a.pid, a.mid = own_model(a, fake)
        a.business = a_business(a)
        yield a


def costs(app):
    def change(v):
        v["spend"] = {"today_usd": 1.25, "week_usd": 7.5, "by_business": {app.business["id"]: {"today_usd": 0.75, "total_usd": 4}}}
    return change


def test_what_own_models_cost(browser, on_own_models):
    """No price or cap in HyperC's credits, which nobody pays here: who is paid, and the dollars this app counted."""
    app = on_own_models
    tab = Tab(browser, app)
    tab.answers_with("/api/community/models", costs(app))
    p = tab.open("#/settings").page
    fields = p.locator(".rm-long", has_text="You pay My server: $2 in, $10 out per 1M tokens. There is no daily limit. See Models")
    fields.nth(1).wait_for()                                    # the robots' model and the supervisor's
    p.get_by_role("heading", name="HyperC robot").wait_for()
    shown = p.inner_text("#main")
    for wrong in ("0 cached", "credits per 1M", "Robot spend /", "LLM provider", "Own DeepSeek API key", "the default HyperC-provided",
                  "your P34 key", "Robots today", "cloud browser runs"):
        assert wrong not in shown, wrong
    assert ("Full P34 fits" in shown) == (app.state()["engine"]["in_force"] == "local")          # (a limit of the engine here too)
    assert p.locator('option[value="' + app.mid + '"]').first.text_content() == "Large (My server) · 200k window"
    p.get_by_text("What your own models may cost a day is set for each provider, on the Models page.").wait_for()
    assert not p.locator('select[aria-label="P34 API mode"]').is_visible()
    p.locator("#meters").get_by_text("$1.25").wait_for()

    tab.go("#/")
    p.get_by_text("Your own models: $1.25 today, $7.50 in 7 days, paid to My server.").wait_for()
    p.locator(".bizcard .mstrip").get_by_text("$0.75", exact=True).wait_for()
    tab.go(f"#/b/{app.business['id']}/overview")
    p.get_by_text("$0.75 today · $4.00 total, paid to My server.").wait_for()
    assert "0.00 credits" not in p.inner_text("#main")
    tab.clean()
    tab.close()


def test_signed_in_own_costs_stand_beside_the_credits(browser, tmp_path):
    with console() as h, provider() as fake, App(tmp_path, hyperc=h) as app:
        ready(app, key=ADA)
        own_model(app, fake)
        app.business = a_business(app)
        tab = Tab(browser, app)
        tab.answers_with("/api/community/models", costs(app))
        p = tab.open(f"#/b/{app.business['id']}/overview").page
        p.get_by_text("$0.75 today · $4.00 total, paid to My server.").wait_for()
        assert "credits today" in p.inner_text("#main")          # HyperC's own figures stay
        tab.go("#/settings")
        p.get_by_text(re.compile("^Robot spend / day")).wait_for()
        assert not p.get_by_text("LLM provider").is_visible()    # (only where a DeepSeek key is saved or in use)
        tab.clean()
        tab.close()


def test_open_the_folder(browser, on_own_models):
    app, asked = on_own_models, []
    tab = Tab(browser, app)

    def opened(route):
        asked.append(route.request.post_data_json)
        route.fulfill(json={})
    tab.page.route("**/api/community/open-folder", opened)
    p = tab.open(f"#/b/{app.business['id']}").page
    head = p.locator(".pagehead").get_by_role("button", name="Open the folder")
    head.click()
    p.get_by_text("The folder opens in your file manager.").wait_for()
    assert head.count() == 1 and head.locator("xpath=preceding-sibling::*[1]").get_attribute("title") == app.business["folder"]
    tab.go(f"#/b/{app.business['id']}/settings")
    p.locator("dl.kv").get_by_role("button", name="Open the folder").click()
    p.wait_for_function("() => true")
    assert asked[0] == {"business_id": app.business["id"]} and all(a == asked[0] for a in asked)
    tab.clean()
    tab.close()


def test_the_robots_browser_is_not_there(browser, on_own_models):
    """A business's Browser tab offers the download in place of a live view that would connect for ever."""
    app, there = on_own_models, []
    tab = Tab(browser, app)
    tab.answers_with("/api/community/state", lambda v: v.update(browser={"state": "ready" if there else "missing", "words": ""}))
    p = tab.open(f"#/b/{app.business['id']}/browser").page
    p.locator(".hcbc-nobrowser").get_by_role("button", name="Download it now").wait_for()
    assert not p.locator(".livebrowser").is_visible() and "Connecting to the browser" not in p.inner_text("#main")
    there.append(1)
    p.evaluate("""() => import("/community/web/shared.js").then(m => m.loadState())""")
    p.locator(".livebrowser").wait_for()
    assert p.locator(".hcbc-nobrowser").count() == 0
    tab.close()


def test_the_member_stopped_the_robot(browser, on_own_models):
    app = on_own_models
    with sqlite3.connect(app.home / "state.db", timeout=20) as c:
        was = c.execute("SELECT started, status, status_reason FROM businesses WHERE id=?", (app.business["id"],)).fetchone()
        c.execute("UPDATE businesses SET started=1, status='needs_user', status_reason='you stopped the robot' WHERE id=?",
                  (app.business["id"],))
    tab = Tab(browser, app)
    p = tab.open(f"#/b/{app.business['id']}").page
    banner = p.locator(".banner", has_text="You stopped the robot. What should it do next?")
    banner.wait_for()
    assert "The robot needs you" not in p.inner_text("#main")
    tab.go("#/")
    p.locator(".bizcard").wait_for()
    assert "robot needs you" not in p.inner_text("#main").lower()
    with sqlite3.connect(app.home / "state.db", timeout=20) as c:
        c.execute("UPDATE businesses SET started=?, status=?, status_reason=? WHERE id=?", (*was, app.business["id"]))
    tab.clean()
    tab.close()


@pytest.mark.parametrize("size", [(1280, 800), (1024, 700)], ids=["1280x800", "1024x700"])
def test_room_for_the_page(browser, on_own_models, size):
    """Nothing floats over the page or a dialog's buttons, Models stays in the menu, a low window starts with the
    console folded, and the clock says which time it is."""
    app = on_own_models
    tab = Tab(browser, app)
    p = tab.page
    p.set_viewport_size({"width": size[0], "height": size[1]})
    tab.open(f"#/b/{app.business['id']}")
    p.locator(".pagehead").wait_for()
    p.locator("#hyperc-feedback").wait_for(state="attached")
    p.wait_for_timeout(1000)
    boxes = p.evaluate("""() => { const box = e => { const r = e.getBoundingClientRect(); return [r.left, r.top, r.right, r.bottom]; };
      const inside = (host, sel) => [...host.shadowRoot.querySelectorAll(sel)].filter(e => e.getBoundingClientRect().width).map(box);
      return { side: box(document.querySelector(".sidebar")), console: box(document.getElementById("console")),
        floats: [...inside(document.getElementById("hyperc-feedback"), ".bubble"), ...inside(document.getElementById("hcb-fx-ui"), ".fab, .mute")] }; }""")
    assert boxes["floats"]
    for left, top, right, bottom in boxes["floats"]:
        assert left >= boxes["side"][0] and right <= boxes["side"][2] and bottom <= boxes["console"][1] + 1, boxes
    assert (boxes["console"][1] > size[1] - 60) == (size[1] < 760), boxes
    assert p.locator("#mainnav a[href='#/models']").is_visible() and not p.locator("#datatot").is_visible()
    assert p.locator(".cutc").evaluate("e => getComputedStyle(e, '::after').content") == '" UTC"'

    tab.go("#/models")
    p.get_by_role("button", name=re.compile("^Remove")).first.click()
    p.locator("#overlay .modal").wait_for()
    p.evaluate("""() => import("/static/js/core.js").then(m => m.toast("Said while a dialog is open.", "error"))""")
    p.get_by_text("Said while a dialog is open.").wait_for()
    p.wait_for_timeout(400)
    under = p.evaluate("""() => { const t = document.querySelector("#toasts").getBoundingClientRect();
      return [...document.querySelectorAll("#overlay .modal button")].some(b => { const r = b.getBoundingClientRect();
        return r.left < t.right && r.right > t.left && r.top < t.bottom && r.bottom > t.top; }); }""")
    assert not under
    tab.close()


def test_an_agent_that_cannot_be_installed(browser, skipped):
    """Windows has no Claude Code for robots yet: the backend says "claude" is left out, and the page does not offer it."""
    tab = Tab(browser, skipped)
    tab.answers_with("/api/community/state", lambda v: v["hidden"].append("claude"))
    p = tab.open("#/settings").page
    p.get_by_role("heading", name="OpenAI Codex").wait_for()
    assert not p.get_by_role("heading", name="Claude Code").is_visible() and p.get_by_role("heading", name="Grok (xAI)").is_visible()
    shown = p.inner_text("#main")
    assert "sign in to OpenAI Codex or Grok" in shown and "Claude in Claude Code" not in shown and "e.g. test Claude Code" not in shown
    options = p.evaluate("""() => [...document.querySelectorAll("#main option")].filter(o => getComputedStyle(o).display !== "none").map(o => o.textContent)""")
    assert options and not any("Claude Code" in o for o in options), options
    tab.clean()
    tab.close()


def test_signed_in(browser, signed_in, width):
    tab = Tab(browser, signed_in, width)
    p = tab.open("#/settings").page
    card = p.get_by_role("region", name="This computer")
    card.wait_for()
    assert "You use HyperC's models." in p.get_by_role("region", name="Models").inner_text()
    p.get_by_text("HyperC's cloud browser costs credits. Robots open one only after you choose").wait_for()
    p.locator(".acctbtn").first.click()
    assert p.locator(".acctmenu").get_by_text("API console").count() == 1
    p.keyboard.press("Escape")
    assert not p.locator("#sharebtn").is_visible()
    tab.fits()
    tab.no_dashes()
    tab.clean()
    tab.close()


def test_the_words_of_adding_a_business(browser, skipped, signed_in):
    for app in (skipped, signed_in):
        r = app.post("/api/byom", {"name": "Old lamps", "description": "Old lamps are offered every week. I choose which and how "
                                   "many. The outcome is the resale price two weeks later."})
        assert r.status_code == 200, r.text
        tab = Tab(browser, app)
        p, box = tab.open("#/").page, tab.page.locator("#overlay")
        p.get_by_role("button", name="Build a business").first.click()
        box.get_by_text("Deploy from the Market Store").wait_for()
        p.wait_for_timeout(500)
        words = box.inner_text()
        assert "Press “" not in words and "local testing" not in words and "workspace" not in words, words
        assert ("Without a HyperC account you can add" in words) == (app is skipped), words
        assert ("copy its address and paste it below" in words) == (app is signed_in)
        p.keyboard.press("Escape")
        tab.go("#/mymarkets")
        p.get_by_role("button", name="New business").first.click()
        box.get_by_text("A folder is created for this business on this computer").wait_for()
        assert "null" not in box.inner_text()
        tab.clean()
        tab.close()


def test_the_stores_run_business_is_not_this_app(browser, signed_in):
    """The button on the store's page opens a hosted Business Builder. The app's sentences about it (and the hub's two about
    a purchase) say how a market gets here."""
    from bizbuilder import daily_ideas, placing
    tab = Tab(browser, signed_in)
    p = tab.open("#/settings").page
    p.get_by_role("region", name="This computer").wait_for()
    say = [daily_ideas.WORDS["tip"], daily_ideas.WORDS["item_tip"], placing.WORDS["no_login_t5"],
           "Once it is yours it is in Markets I own; “Run business” adds it to your Business Builder, paused.",
           "It's yours — it is in Markets I own; “Run business” adds it to your Business Builder, paused."]
    p.evaluate("""say => { const box = document.createElement("div"); box.id = "said";
      for (const t of say) { const q = document.createElement("p"); q.textContent = t; box.append(q); }
      document.querySelector("#main").append(box); }""", say)
    p.locator("#said").get_by_text("It's yours. Add it here with the button below.").wait_for()
    got = p.locator("#said").inner_text()
    assert "Run business" not in got and "workspace" not in got and got.count("Build a business") == 2, got
    tab.clean()
    tab.close()


def test_a_business_that_waits_for_a_model(browser, skipped):
    """The app's words for it speak of a wallet and a plan, which a member without an account has not."""
    from bizbuilder import robot_models
    tab = Tab(browser, skipped)
    p = tab.open("#/settings").page
    p.get_by_role("region", name="This computer").wait_for()
    p.evaluate("""t => { const q = document.createElement("p"); q.id = "said"; q.textContent = t;
      document.querySelector("#main").append(q); }""", robot_models.WORDS["plan_body"].format(reason="None fits"))
    p.locator("#said").get_by_text("Only this business waits. Choose another model, then answer “I changed the model").wait_for()
    assert "wallet" not in p.locator("#said").inner_text()
    tab.clean()
    tab.close()


def test_a_full_disk_offers_no_bigger_plan(browser, skipped):
    """A plan of HyperC's gives this computer no memory and no disk: what helps is Resolve."""
    from bizbuilder import resources
    said = ["Free resources first (Resolve in the red banner) or move to a bigger plan or machine for more markets (Upgrade).",
            "They resume by themselves when the machine recovers — or free resources now with Resolve (or Upgrade) in the red banner."]
    source = pathlib.Path(resources.__file__).read_text(encoding="utf-8")                    # (the app's own words, still)
    assert " or move to a bigger plan or machine for more markets (Upgrade)" in source and "with Resolve (or Upgrade) in" in source
    tab = Tab(browser, skipped)
    p = tab.open("#/tasks?ops=resolve").page
    p.get_by_role("heading", name="Free up resources").wait_for()
    p.get_by_role("heading", name="Free disk space").wait_for()
    assert not p.locator(".opssec[data-part=upgrade]").is_visible()
    p.evaluate("""say => { const box = document.createElement("div"); box.id = "said";
      for (const t of say) { const q = document.createElement("p"); q.textContent = t; box.append(q); }
      document.querySelector("#main").append(box); }""", said)
    p.locator("#said").get_by_text("They resume by themselves when the machine recovers — or free resources now with Resolve in the red banner.").wait_for()
    assert "Upgrade" not in p.locator("#said").inner_text()
    tab.go("#/tasks?ops=resources")
    p.get_by_role("heading", name="This machine", exact=True).wait_for()
    assert p.get_by_role("button", name="Resolve").count() and not p.get_by_role("button", name="Upgrade").count()
    tab.clean()
    tab.close()


def test_a_member_s_own_words_stay(browser, skipped):
    """The replaced sentences are the app's, whole: a business called like one of them keeps its name."""
    r = skipped.post("/api/byom", {"name": "Tools 1–2 on a small VM", "description": "No LLM credential is needed here. Offers "
                                   "come weekly, I choose which and how many, and the outcome is the resale price."})
    assert r.status_code == 200, r.text
    tab = Tab(browser, skipped)
    p = tab.open("#/mymarkets").page
    p.get_by_text("Tools 1–2 on a small VM").first.wait_for()
    tab.clean()
    tab.close()


def test_the_browser_download(browser, tmp_path):
    """The real installer against an address that does not answer: failed, in words, and it can be tried again."""
    env = {"PLAYWRIGHT_BROWSERS_PATH": str(empty_browser_folder(tmp_path / "browsers")),
           "PLAYWRIGHT_DOWNLOAD_HOST": "http://127.0.0.1:9", "HCB_UGS_BWRAP": "off"}
    with console() as h, App(tmp_path, hyperc=h, env=env) as app:
        ready(app, welcome=False)
        assert app.state()["browser"]["state"] == "missing" and app.state()["isolation"]["mode"] == "none"
        tab = Tab(browser, app)
        p = tab.open().page
        p.get_by_text("Robots can reach your files").wait_for()
        p.get_by_role("button", name="Download it now").click()
        p.get_by_role("button", name="Try again").wait_for(timeout=60_000)
        assert p.get_by_text("The robots' browser could not be installed").count() == 1
        p.get_by_role("button", name="Next: choose a model").click()        # not a condition for going on
        tab.at("#/setup")
        assert not p.locator("#chatbtn").is_visible()
        tab.go("#/settings")
        p.get_by_role("region", name="This computer").get_by_text("Not on this computer").wait_for()
        tab.clean()
        tab.close()


# ---------------------------------------------------------------------------------------------------------------------
# another app than the one these pages were written for
# ---------------------------------------------------------------------------------------------------------------------

def changed(tab, path: str, *swaps: tuple[str, str]) -> None:
    """The app's file `path` as another version of it would be."""
    def answer(route):
        r = route.fetch()
        text = r.text()
        for old, new in swaps:
            assert old in text, old
            text = text.replace(old, new)
        route.fulfill(response=r, body=text)
    tab.context.route(re.compile(re.escape(path) + r"(\?.*)?$"), answer)


def test_the_app_with_a_models_page_of_its_own(browser, skipped):
    tab = Tab(browser, skipped)
    changed(tab, "/static/js/app.js", ('h("div", { class: "empty" }, "Not found', 'h("div", { class: "theirs" }, "Their page'))
    p = tab.open("#/models").page
    p.locator(".theirs").wait_for()
    p.wait_for_timeout(500)
    assert p.locator(".hcbc-page").count() == 0
    tab.go("#/settings")
    p.get_by_role("heading", name="Settings", exact=True).wait_for()
    tab.clean()
    tab.close()


def test_our_scripts_do_not_start(browser, skipped):
    """A helper of the app is gone, or a file of ours did not arrive: the app works as it is."""
    tab = Tab(browser, skipped)
    changed(tab, "/community/web/shared.js", ("export function restart(", "function restart("))
    p = tab.open("#/settings").page
    p.get_by_role("heading", name="Settings", exact=True).wait_for()
    assert p.locator(".hcbc-settings").count() == 0
    tab.go("#/login")
    p.get_by_role("button", name="Log in").wait_for()
    tab.clean("restart")                                        # (the browser names the missing helper, and nothing else)
    tab.close()


def test_the_state_cannot_be_read(browser, skipped):
    tab = Tab(browser, skipped)
    tab.context.route("**/api/community/state", lambda r: r.fulfill(status=500, body="{}", content_type="application/json"))
    p = tab.open("#/tasks").page
    p.locator("#main > *").first.wait_for()
    tab.go("#/settings")
    p.get_by_role("heading", name="Settings", exact=True).wait_for()
    tab.go("#/login")
    p.get_by_role("button", name="Try again").wait_for()
    tab.clean("500 GET /api/community/state")
    tab.close()


def test_web_pages_the_readme_says_what_the_first_pages_ask():
    root = pathlib.Path(__file__).parents[2]
    ours = root / "community" / "public" / "README.md"           # (in the public repository it is the first README)
    text = " ".join((ours if ours.exists() else root / "README.md").read_text(encoding="utf-8").split())
    for said in ("how you want to work, what your robots should think with, what picks the trades, and what may be sent to HyperC",
                 "A robot that works in Claude Code can read that program's sign-in, and one that works in Codex can read Codex's.",
                 "a copy of the app's parts (about 2 GB)"):
        assert said in text, said
