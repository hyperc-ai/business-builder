"""The choice of the engine in a real browser: the first-run page, the card on Settings, and the app's own words (web/engine.js)."""
import pathlib
import sqlite3

import pytest

import test_core_p34_support as sup
from test_core_engine import CODE
from test_core_support import App
from test_web_support import ADA, Tab, a_business, chromium, console, ready

PATH = ":".join(str(p) for p in (*pathlib.Path(sup.__file__).parents[1:3][::-1], pathlib.Path(sup.__file__).parent))


@pytest.fixture(scope="module")
def browser():
    with chromium() as b:
        yield b


@pytest.fixture(scope="module")
def hc():
    with console() as h:
        yield h


@pytest.fixture
def app(tmp_path, hc):
    with App(tmp_path, hyperc=hc, code=CODE, env={"PYTHONPATH": PATH}) as a:
        assert a.word == "HCB_READY", a.said
        yield a


@pytest.fixture
def tab(browser, app):
    t = Tab(browser, app)
    yield t
    t.close()


def card(tab):
    c = tab.page.get_by_role("region", name="Engine")
    c.wait_for()
    return c


def back_at_the_choice(tab):
    """The page started anew, and the member is where they were: at the chosen option, in sight."""
    tab.page.wait_for_function("""() => { const e = document.activeElement, r = e && e.getBoundingClientRect();
      return e.name === 'hcbc-engine' && e.checked && r.top >= 0 && r.bottom <= innerHeight; }""")


def test_an_arrow_key_on_the_first_run_page_keeps_the_place(tab, app):
    ready(app, key=ADA, welcome=False)
    tab.open("#/welcome")
    card(tab).get_by_role("radio", name="On this computer").focus()
    with tab.page.expect_navigation():
        tab.page.keyboard.press("ArrowDown")
    card(tab)
    back_at_the_choice(tab)
    assert app.state()["engine"]["in_force"] == "hyperc"


def test_the_name_of_an_option_stands_out(tab, app):
    ready(app)
    tab.open("#/settings")
    name, words = card(tab).evaluate("""c => [c.querySelector('.hcbc-choice b'), c.querySelector('.hcbc-choice .dim')]
      .map(e => { const s = getComputedStyle(e); return [parseFloat(s.fontSize), s.color]; })""")
    assert name[0] > words[0] and name[1] != words[1]


def test_the_first_run_page_says_what_the_model_is(tab, app):
    ready(app, welcome=False)
    tab.open("#/welcome")
    c = card(tab)
    words = c.inner_text()
    for said in ("a fit sends no table to anyone", "tested on simulated markets", "can be wrong", "no spending limit", "charged to your account"):
        assert said in words, said
    assert c.get_by_role("heading", level=2, name="What to buy, and how much").is_visible()
    assert c.get_by_role("radio", name="On this computer").is_checked()
    assert c.get_by_role("radio", name="At HyperC").is_disabled() and "Sign in to HyperC to use it" in words
    tab.no_dashes()
    tab.fits()
    tab.clean()


def test_signed_in_the_member_chooses_on_settings(tab, app):
    ready(app, key=ADA)
    tab.open("#/settings")
    c = card(tab)
    assert c.get_by_text("The engine on this computer is ready").is_visible()
    model = tab.page.locator('select[aria-label="P34 API mode"]')
    assert model.count() == 1 and not model.is_visible()                       # (versions and models of HyperC's engine)
    with tab.page.expect_navigation():
        c.get_by_role("radio", name="At HyperC").check()
    tab.page.get_by_text("Saved. The next fit runs at HyperC and is charged to your account.").wait_for()
    c = card(tab)
    back_at_the_choice(tab)
    assert c.get_by_role("radio", name="At HyperC").is_checked() and app.state()["engine"]["in_force"] == "hyperc"
    model.wait_for()
    with tab.page.expect_navigation():
        c.get_by_role("radio", name="On this computer").check()
    card(tab)
    assert app.state()["engine"]["in_force"] == "local"
    tab.no_dashes()
    tab.fits()


def test_an_engine_that_does_not_start_can_be_tried_again(tab, app):
    ready(app)
    state = {"state": "failed", "words": "The model on this computer did not start.", "waiting": 0}
    tab.answers_with("/api/community/state", lambda s: s["engine"].update(local={**s["engine"]["local"], **state}))
    tab.open("#/settings")
    c = card(tab)
    assert c.get_by_text("The engine on this computer does not work").is_visible()
    c.get_by_role("button", name="Try again").click()
    c.get_by_text("The engine on this computer is ready").wait_for()
    assert tab.calls("POST", "/api/community/engine/retry") == 1
    tab.no_dashes()
    tab.clean()


def test_without_the_model_there_is_nothing_to_choose(browser, tmp_path, hc):
    with App(tmp_path, hyperc=hc) as a:
        if a.state()["engine"]["local"]["state"] != "missing":
            pytest.skip("this Python can run the model")
        ready(a)
        t = Tab(browser, a)
        t.open("#/settings")
        t.page.locator(".hcbc-settings").wait_for()
        assert t.page.get_by_role("region", name="Engine").count() == 0
        t.close()


def test_the_apps_own_words_are_true_here(tab, app):
    ready(app)
    b = a_business(app)
    with sqlite3.connect(app.home / "state.db", timeout=20) as c:
        c.execute("UPDATE businesses SET stage='assemble'")
        c.execute("INSERT INTO fits(id, business_id, status, engine, api, model, submitted_at, updated_at) VALUES('k7-1', ?, 'queued', 'p34', 'v2', "
                  "'kintsugi-7', strftime('%s','now'), strftime('%s','now'))", (b["id"],))
    p = tab.open(f"#/b/{b['id']}/overview").page
    now = p.get_by_role("button", name="Fit now")
    now.first.wait_for()
    tip = now.first.get_attribute("data-tip")
    assert "costs nothing" in tip and "wallet" not in tip
    tab.go("#/settings")
    card(tab)
    key = p.locator("dt", has_text="P34 key").locator("xpath=following-sibling::dd[1]")
    assert key.inner_text() == "none"
    assert p.locator(".field", has=p.get_by_text("Full P34 fits / business / day")).first.is_visible()
    assert "naive" not in p.locator("#main").inner_text()


def test_what_the_app_says_of_outcomes_and_portfolios(tab, app):
    """The app's own functions write the sentences, the page puts them right."""
    from bizbuilder import bizproc_flow, p34
    from bizbuilder.history_menus import WORDS, _menu_left_out
    ready(app)
    H = p34.HISTORY_WORDS
    few = H["deep_low"].format(n=9, menus=11, sent=" sent (the newest 11 of 30 menus)", learned="", deep=p34.DEEP_MENUS, keep=H["deep_keep"],
                               why=H["deep_why_few"].format(min=p34.DEEP_MENUS_MIN))
    said = [_menu_left_out({"left_out": {"computed": 728}, "no_label": 973}), _menu_left_out({"left_out": {"computed": 1}}),
            WORDS["code"]["computed"], few, bizproc_flow.WORDS["row"]["ready"]]
    tab.open("#/settings")
    card(tab)
    got = tab.page.evaluate("""async said => {
      const box = document.createElement("div");
      for (const t of said) { const p = document.createElement("p"); p.textContent = t; box.append(p); }
      const s = document.createElementNS("http://www.w3.org/2000/svg", "svg");
      s.setAttribute("aria-label", "120 learned · 26 outcomes on options P34 computes from the sales tape. Linear.");
      const mini = document.createElement("div");
      mini.className = "mv-mini";
      mini.title = "7 outcomes · 26 outcomes on options P34 computes from the sales tape";
      box.append(s, mini);
      document.getElementById("main").append(box);
      await new Promise(r => setTimeout(r, 300));
      return [...[...box.querySelectorAll("p")].map(p => p.textContent), s.getAttribute("aria-label"), mini.title];
    }""", said)
    assert got[0] == "Learned too, as they stand in your tables: 728 outcomes on other sizes of deals you took · 973 option rows without an outcome"
    assert got[1].endswith("1 outcome on other sizes of deals you took") and "uses only the outcome in your table" in got[2]
    assert got[3].startswith("9 of 11 menus sent (the newest 11 of 30 menus) have an outcome. The engine on this computer needs 12 or more past offers")
    assert "simpler model" not in got[3] and "never add outcomes for the count's sake" in got[3]
    assert got[4] == "It waits for you to buy it. Check it before you pay."
    assert got[5] == "120 learned · learned too: 26 outcomes on other sizes of deals you took. Linear."
    assert got[6] == "7 outcomes · learned too: 26 outcomes on other sizes of deals you took"


def test_every_sentence_is_still_the_apps():
    """A rule that matches nothing any more is dead, and the app's untrue words are back."""
    root = pathlib.Path(sup.__file__).parents[2] / "bizbuilder"
    app = "\n".join(p.read_text() for p in (*root.glob("static/js/*.js"), *root.glob("*.py")))
    for piece in ("Stop this fit at P34 — the grounding work done so far is still charged; asks to confirm",
                  "Grounding work done so far is still charged.",
                  "P34 fits, scrapers and data sources are always charged through your P34 key. BYOK covers robot tokens only.",
                  "Submit the current tables to P34 now (charged to your wallet; ", "never refused by the P34 fit allowance, but a full fit uses it",
                  " — a reuse of the kept context does not", "`${caps.key_type}-… ✓`", "Full P34 fits / business / day",
                  " is a failure on P34's side: it counts toward an escalation to the HyperC team ",
                  "on options P34 computes from the sales tape", "on an option P34 computes from the sales tape",
                  "P34 computes this option from the sales tape", " — P34 answers from 10 menus, but its deeper ", "only P34's simpler model answers",
                  "P34 chose it. It waits for you to buy it."):
        assert piece in app, piece
