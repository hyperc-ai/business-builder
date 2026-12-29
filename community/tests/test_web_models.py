"""The models page in a real browser, against the real backend and router and a strict fake provider."""
from __future__ import annotations

import re
import sqlite3

import pytest

from test_core_support import App
from test_models_support import OWN_KEY
from test_web_support import ADA, Tab, add_provider, chromium, console, own_model, provider, ready

LARGE = {"model": "maker/large", "label": "Large", "context_window": 200_000}


@pytest.fixture(scope="module")
def browser():
    with chromium() as b:
        yield b


@pytest.fixture()
def fake():
    with provider() as p:
        yield p


@pytest.fixture()
def app(tmp_path):
    with console() as h, App(tmp_path, hyperc=h) as a:
        a.hyperc = h
        yield a


@pytest.fixture()
def tab(browser, app):
    t = Tab(browser, app)
    t.answers = []
    t.page.on("response", lambda r: t.answers.append(r) if "/api/" in r.url and "stream" not in r.url else None)
    yield t
    t.close()


def add_model(app, pid, **more):
    r = app.post(f"/api/community/models/providers/{pid}/models", {**LARGE, **more})
    assert r.status_code == 200, r.text
    return next(m for m in r.json()["models"] if m["model"] == (more.get("model") or LARGE["model"]))


def dialog(tab):
    return tab.page.locator("#overlay .modal")


def row(tab, name):
    return tab.page.locator(".hcbc-rows > li", has=tab.page.locator("b", has_text=re.compile(f"^{name}$")))


def test_add_test_use_and_remove(tab, app, fake):
    ready(app)
    p = tab.open("#/models").page
    p.get_by_role("button", name=re.compile("^Other")).click()
    d = dialog(tab)
    assert p.evaluate("document.activeElement.labels[0].textContent") == "Address"       # the first thing to fill in
    d.get_by_role("button", name="Add", exact=True).click()
    d.get_by_role("alert").wait_for()                                       # an address is needed
    d.get_by_label("Address").fill(f"{fake.url}/v1")
    d.get_by_label(re.compile("^Key")).fill(OWN_KEY)
    d.get_by_label("Name").fill("My server")
    d.get_by_label("Name").press("Enter")

    d.get_by_text("My server is added.").wait_for()                         # its own list
    pick = d.get_by_role("checkbox", name=re.compile("Large"))
    pick.wait_for()
    assert d.get_by_role("checkbox").count() == 14 and d.get_by_role("button", name="Add").is_disabled()
    pick.check()                                                            # (the first one is used for everything)
    d.get_by_label("Search the models").fill("short")
    assert d.get_by_role("checkbox").count() == 1
    d.get_by_role("checkbox").check()
    d.get_by_label("Search the models").fill("")
    d.get_by_role("button", name="Add 2 models").click()
    row(tab, "Large").wait_for()
    assert d.count() == 0
    assert p.evaluate("document.activeElement.textContent") == "Test"       # the next step has the focus

    row(tab, "Large").get_by_role("button", name="Test", exact=True).click()
    d.get_by_text("This model can run robots and be the supervisor.").wait_for()
    steps = d.locator(".hcbc-steps > li")
    assert steps.count() == 4 and all("ok" in (s.get_attribute("class") or "") for s in steps.all())
    d.get_by_text("Robots: in use").wait_for()                              # (without an account the only fitting model is taken)
    d.get_by_text("Supervisor: in use").wait_for()
    p.keyboard.press("Escape")
    assert d.count() == 0

    now = app.http.get("/api/community/models").json()
    roles, large = now["roles"], next(m for m in now["providers"][0]["models"] if m["model"] == "maker/large")
    assert roles["robot"] == roles["small"] == large["id"]
    assert p.get_by_label("Robots", exact=True).input_value() == large["id"]
    assert row(tab, "Large").locator(".hcbc-use").all_text_contents() == ["Robots", "Supervisor"]
    row(tab, "Large").get_by_role("button", name=re.compile("Test passed")).wait_for()

    # the short one is not for robots, and the list says why
    short = p.get_by_label("Robots", exact=True).locator("option", has_text="Short")
    assert short.get_attribute("disabled") is not None and "context too short" in short.text_content()

    p.get_by_label("Supervisor", exact=True).select_option(large["id"])
    p.get_by_text("Saved. It is used from the next run.").wait_for()
    p.get_by_role("button", name="Remove", exact=True).first.click()        # the provider, while it is used
    d.get_by_role("button", name="Remove", exact=True).click()
    d.get_by_role("button", name="Remove anyway").wait_for()
    assert app.http.get("/api/community/models").json()["providers"]
    d.get_by_role("button", name="Remove anyway").click()
    p.get_by_text("You have not added a provider yet.").wait_for()
    assert app.http.get("/api/community/models").json()["providers"] == []
    tab.no_dashes()
    tab.clean("422 POST /api/community/models/providers", "409 DELETE /api/community/models/providers/")


def test_the_key_goes_one_way(tab, app, fake):
    ready(app)
    pid = add_provider(app, fake)["id"]
    p = tab.open("#/models").page
    p.get_by_role("button", name="Edit", exact=True).click()
    d = dialog(tab)
    key = d.get_by_label("Key", exact=True)
    assert key.input_value() == "" and "Saved" in key.get_attribute("placeholder") and key.get_attribute("type") == "password"
    key.fill("own-ANOTHER-KEY")
    d.get_by_role("button", name="Save").click()
    d.wait_for(state="detached")
    p.get_by_role("button", name="Add models").click()                      # the provider refuses the new key
    d.get_by_role("alert").wait_for()
    d.get_by_role("button", name="Ask again").wait_for()
    p.keyboard.press("Escape")
    p.get_by_role("button", name="Edit", exact=True).click()
    d.get_by_label("Key", exact=True).fill(OWN_KEY)
    d.get_by_role("button", name="Save").click()
    d.wait_for(state="detached")
    p.get_by_role("button", name="Edit", exact=True).click()                # an optional key can be taken away
    d.get_by_text("Remove the saved key").click()
    d.get_by_role("button", name="Save").click()
    p.get_by_text("No key", exact=True).wait_for()
    assert app.http.get("/api/community/models").json()["providers"][0]["id"] == pid
    said = [r.text() for r in tab.answers if r.status < 400]
    assert said and not any(OWN_KEY in t or "own-ANOTHER-KEY" in t for t in said)
    assert OWN_KEY not in p.content()
    tab.clean("POST /api/community/models/providers/")


def test_a_key_that_is_not_accepted(tab, app, fake):
    """The provider refuses the key: it is not kept, and the key is asked for again with the rest still filled in."""
    ready(app)
    p = tab.open("#/models").page
    p.get_by_role("button", name=re.compile("^Other")).click()
    d = dialog(tab)
    d.get_by_label("Address").fill(f"{fake.url}/v1")
    d.get_by_label("Name").fill("My server")
    key = d.get_by_label(re.compile("^Key"))
    key.fill("own-WRONG-KEY")
    d.get_by_role("button", name="Add", exact=True).click()
    d.get_by_text("My server did not accept this key. Paste it again.").wait_for()
    assert d.get_by_text("My server is added.").count() == 0
    assert key.input_value() == "" and d.get_by_label("Address").input_value() == f"{fake.url}/v1"
    assert p.evaluate("document.activeElement.type") == "password"
    assert app.http.get("/api/community/models").json()["providers"] == []
    key.fill(OWN_KEY)
    key.press("Enter")
    d.get_by_text("My server is added.").wait_for()
    assert [x["label"] for x in app.http.get("/api/community/models").json()["providers"]] == ["My server"]
    tab.clean("POST /api/community/models/providers/")


def test_the_first_model_is_known_on_every_page(tab, app, fake):
    """No reload: what the first pages say is missing goes as soon as there is a model."""
    ready(app)
    p = tab.open("#/").page
    p.locator(".hcbc-missing").get_by_text("A model to think with").wait_for()
    tab.go("#/models")
    p.get_by_text("You have not added a provider yet.").wait_for()
    pid, _ = own_model(app, fake)
    p.locator("#mainnav a", has_text="Settings").first.click()
    tab.go("#/models")
    p.locator(f'[data-at="edit:{pid}"]').wait_for()
    tab.go("#/")
    p.get_by_role("heading", name="Give your AI a business.").wait_for()
    p.locator(".hcbc-missing").get_by_text("A model to think with").wait_for(state="detached")
    tab.clean()


def test_what_is_missing_goes_while_its_page_is_open(tab, app, fake):
    """The page is there before the news that there is a model: the notice goes with the news, not at the next page."""
    ready(app)
    p = tab.open("#/").page
    note = p.locator(".hcbc-missing").get_by_text("A model to think with")
    note.wait_for()
    news = """() => import("/community/web/shared.js").then(m => m.loadState())"""
    p.evaluate(news)
    assert note.count() == 1                                     # the same news leaves it, once
    own_model(app, fake)
    p.evaluate(news)
    note.wait_for(state="detached")
    tab.clean()


def test_why_a_model_cannot_work(tab, app):
    """The reason the member can change comes first: a test of a model with a short context fails for that very reason."""
    ready(app)
    with provider(good=False) as fake:
        pid = add_provider(app, fake)["id"]
        short = add_model(app, pid, model="maker/short", label="Short", context_window=32_000)
        assert not app.post("/api/community/models/test", {"id": short["id"]}).json()["ok"]
        p = tab.open("#/models").page
        option = p.get_by_label("Robots", exact=True).locator("option", has_text="Short")
        option.wait_for(state="attached")
        assert "context too short" in option.text_content()
        tab.clean()


def test_no_limit_and_no_price_are_said(tab, app, fake):
    ready(app)
    pid, mid = own_model(app, fake, prices=None)
    p = tab.open("#/models").page
    card = p.locator(".hcbc-unbounded")
    card.get_by_text("Large has no price here, so its cost shows as $0 and a daily limit cannot work.").wait_for()
    card.get_by_role("button", name="Enter its price").click()
    d = dialog(tab)
    assert p.evaluate("document.activeElement.labels[0].textContent") == "Input"
    p.keyboard.type("2")
    d.get_by_label("Output", exact=True).fill("10")
    d.get_by_role("button", name="Save").click()
    card.get_by_text("Robots use My server without a daily limit.").wait_for()
    card.get_by_role("button", name="Set a daily limit").click()
    assert p.evaluate("document.activeElement.labels[0].textContent").startswith("Daily limit")
    p.keyboard.type("3")
    d.get_by_role("button", name="Save").click()
    p.get_by_text("Daily limit $3.00").wait_for()
    assert card.count() == 0
    tab.no_dashes()
    tab.clean()


def test_hyperc_s_list_comes_after_a_sign_in(tab, app):
    """Seconds after a sign-in the backend has not read HyperC's list: the page asks again, and says nothing untrue."""
    ready(app, key=ADA)
    asked = []

    def late(v):
        asked.append(1)
        there = len(asked) > 2
        v["choices"] = [{"id": "deepseek-flash", "label": "DeepSeek Flash", "own": False, "main_worker": True, "small": True}] if there else []
        v["hub"] = {"state": "ok", "words": "" if there else "HyperC is being asked for its models."}
    tab.answers_with("/api/community/models", late)
    p = tab.open("#/models").page
    p.get_by_text("Asking HyperC for its models").wait_for()
    assert p.get_by_text("offers no model").count() == 0
    p.locator(".hcbc-hub li", has_text="DeepSeek Flash").wait_for()
    assert len(asked) >= 3 and p.get_by_text("Asking HyperC").count() == 0
    tab.clean()


@pytest.mark.parametrize("listed", [True, False], ids=["saved", "unreachable"])
def test_hyperc_s_list_cannot_be_read(tab, app, listed):
    """What the backend says about it is shown, at once."""
    ready(app, key=ADA)

    def away(v):
        v["hub"] = {"state": "saved" if listed else "unreachable", "words": "HyperC does not answer. Words of the backend."}
        if not listed:
            v["choices"] = []
    tab.answers_with("/api/community/models", away)
    p = tab.open("#/models").page
    p.get_by_text("HyperC does not answer. Words of the backend.").wait_for()
    assert bool(p.locator(".hcbc-hub li").count()) == listed and p.get_by_text("Asking HyperC").count() == 0
    tab.clean()


def test_limit_prices_and_spend(tab, app, fake):
    ready(app)
    pid = add_provider(app, fake)["id"]
    m = add_model(app, pid)
    p = tab.open("#/models").page
    p.locator(f'[data-at="edit:{pid}"]').click()
    d = dialog(tab)
    limit = d.get_by_label("Daily limit in dollars")
    limit.fill("2.5")
    d.get_by_role("button", name="Save").click()
    d.get_by_role("alert").wait_for()                                       # a limit needs prices to count with
    p.keyboard.press("Escape")
    p.locator(f'[data-at="medit:{m["id"]}"]').click()
    d.get_by_label("Input", exact=True).fill("2")
    d.get_by_role("button", name="Save").click()
    assert "both" in d.get_by_role("alert").text_content()
    d.get_by_label("Output", exact=True).fill("10")
    d.get_by_label("Context length in tokens").fill("150000")
    d.get_by_role("button", name="Save").click()
    p.get_by_text("$2 in, $10 out per 1M").wait_for()
    p.get_by_text("150,000 tokens").wait_for()
    p.locator(f'[data-at="edit:{pid}"]').click()
    limit.fill("2.5")
    d.get_by_role("button", name="Save").click()
    p.get_by_text("Daily limit $2.50").wait_for()
    p.locator(f'[data-at="test:{m["id"]}"]').click()                        # four checks, five calls of 1,000 + 500 tokens
    d.get_by_text("This model can run robots").wait_for()
    p.keyboard.press("Escape")
    spent = app.http.get("/api/community/models").json()["spend"]
    assert spent["today_usd"] > 0 and spent["week_usd"] >= spent["today_usd"]
    p.get_by_role("region", name="What your own models cost").get_by_text(f"${spent['today_usd']:.2f}").first.wait_for()
    tab.clean("PATCH /api/community/models/providers/")


def test_a_provider_without_a_list_and_a_weak_model(tab, app):
    ready(app)
    with provider(good=False) as fake:
        fake.has_list = False
        add_provider(app, fake)
        p = tab.open("#/models").page
        p.get_by_role("button", name="Add models").click()
        d = dialog(tab)
        d.get_by_label("Model name").fill("maker/weak")
        d.get_by_label("Context length in tokens").fill("128000")
        d.get_by_role("button", name="Add 1 model").click()
        row(tab, "maker/weak").get_by_role("button", name="Test", exact=True).click()
        d.locator(".hcbc-verdict").wait_for()
        assert d.locator(".hcbc-verdict").text_content() == "Robots cannot use this model."
        assert d.locator(".hcbc-steps .bad").count() >= 1 and d.get_by_role("button", name=re.compile("^Use it")).count() == 0
        p.keyboard.press("Escape")
        option = p.get_by_label("Robots", exact=True).locator("option", has_text="maker/weak")
        assert "did not pass its test" in option.text_content()
        row(tab, "maker/weak").get_by_role("button", name="Remove maker/weak").click()
        d.get_by_role("button", name="Remove", exact=True).click()
        d.get_by_role("button", name="Remove anyway").click()               # (the only one there is: it is in use)
        p.get_by_text("No models yet.").wait_for()
        tab.clean("502 POST /api/community/models/providers/", "409 DELETE /api/community/models/providers/")


def test_closing_a_running_test_keeps_its_result(tab, app, fake):
    ready(app)
    m = add_model(app, add_provider(app, fake)["id"])
    fake.wait = 0.7
    p = tab.open("#/models").page
    p.locator(f'[data-at="test:{m["id"]}"]').click()
    dialog(tab).get_by_text("Four short questions.").wait_for()
    assert dialog(tab).locator(".hcbc-steps .run").count() == 4
    p.keyboard.press("Escape")
    row(tab, "Large").get_by_role("button", name=re.compile("Test passed")).wait_for()
    assert dialog(tab).count() == 0
    tab.go("#/settings")                                                    # and leaving the page with a test running
    p.get_by_role("heading", name="This computer").wait_for()
    p.go_back()
    p.locator(f'[data-at="test:{m["id"]}"]').click()
    p.keyboard.press("Escape")
    tab.go("#/tasks")
    p.wait_for_timeout(5000)
    assert p.locator(".hcbc-models").count() == 0
    tab.clean()


def test_signed_in_and_the_other_deepseek_switch(tab, app, fake):
    ready(app, key=ADA)
    p = tab.open("#/models").page
    hub = p.get_by_role("region", name="HyperC's models")
    hub.get_by_text(re.compile("deepseek", re.I)).first.wait_for()
    assert p.get_by_label("Robots", exact=True).locator("optgroup").first.get_attribute("label") == "HyperC"
    m = add_model(app, add_provider(app, fake)["id"])
    p.reload()
    d = dialog(tab)
    p.locator(f'[data-at="test:{m["id"]}"]').click()
    d.get_by_role("button", name="Use it as supervisor").click()
    d.get_by_text("Supervisor: in use").wait_for()
    assert d.get_by_role("button", name="Use it for robots").is_visible()
    p.keyboard.press("Escape")
    assert app.http.get("/api/community/models").json()["roles"]["small"] == m["id"]
    p.get_by_text("Saved. It is used from the next run.").wait_for(state="detached")
    p.get_by_label("Robots", exact=True).select_option(m["id"])
    p.get_by_text("Saved. It is used from the next run.").wait_for()
    assert app.http.get("/api/community/models").json()["roles"]["robot"] == m["id"]
    r = app.post("/api/settings", {"llm_provider": "byok"})
    assert r.status_code == 409 and "no DeepSeek key" in r.json()["detail"], r.text
    with sqlite3.connect(app.home / "state.db", timeout=20) as con:                       # (chosen in an older version, which let it pass)
        con.execute("INSERT OR REPLACE INTO settings(key,value) VALUES('llm_provider','\"byok\"')")
    p.reload()
    p.get_by_text("Robots have no model.").wait_for()
    tab.go("#/")
    p.get_by_text("Robots are set to a DeepSeek key, and none is saved.").wait_for()
    tab.go("#/models")
    p.get_by_role("button", name="Use this page's models").click()
    p.get_by_text("Robots have no model.").wait_for(state="detached")
    assert app.http.get("/api/settings").json()["llm_provider"] == "hub"
    tab.clean()


def test_signed_out_with_robots_on_hyperc_s_model(tab, app, fake):
    """Robots do not move to a model the member pays elsewhere by themselves: the page says that they wait, and why."""
    ready(app, key=ADA)
    m = add_model(app, add_provider(app, fake)["id"])
    assert app.post("/api/logout").status_code == 200 and app.post("/api/skip").status_code == 200
    p = tab.open("#/models").page
    p.get_by_text("Robots wait.").wait_for()
    tab.go("#/settings")
    p.get_by_text("Robots wait until you choose a model of your own here, or sign in.").wait_for()
    chosen = p.get_by_label("Execution robot model")
    assert "HyperC's model" in chosen.locator("option:checked").text_content()
    with p.expect_response(lambda r: r.url.endswith("/api/settings") and r.request.method == "POST"):
        chosen.select_option(m["id"])
    p.locator(".rm-long", has_text="You pay My server.").first.wait_for()
    tab.go("#/models")
    p.get_by_role("heading", name="Which model does what").wait_for()
    p.get_by_text("Robots wait.").wait_for(state="detached")
    assert p.get_by_label("Robots", exact=True).input_value() == m["id"]
    tab.no_dashes()
    tab.clean()


def test_hyperc_goes_away(tab, app, fake):
    """Signed in, then no HyperC: the page and the member's own models go on."""
    ready(app, key=ADA)
    m = add_model(app, add_provider(app, fake)["id"])
    app.hyperc.console_on = app.hyperc.datagw_on = False
    app.hyperc.models_off = app.hyperc.p34_down = True
    p = tab.open("#/models").page
    p.locator(f'[data-at="test:{m["id"]}"]').click()
    dialog(tab).get_by_text("This model can run robots and be the supervisor.").wait_for()
    p.keyboard.press("Escape")
    p.get_by_role("region", name="HyperC's models").wait_for()


def test_the_backend_away(tab, app):
    ready(app)
    p = tab.open("#/tasks").page
    app.stop()
    tab.go("#/models")
    p.get_by_text("Your models could not be read.").wait_for()
    assert "did not answer" in p.locator(".hcbc-models .banner.error").text_content()
    assert p.get_by_role("button", name="Try again").is_enabled()


def test_dialogs_with_the_keyboard(tab, app, fake):
    ready(app)
    p = tab.open("#/models").page
    p.locator("[data-add]").focus()
    p.keyboard.press("Enter")
    d = dialog(tab)
    assert d.get_attribute("aria-label") == "Add a provider" and d.evaluate("e => e.contains(document.activeElement)")
    for _ in range(12):                                                     # Tab stays inside
        p.keyboard.press("Tab")
        assert d.evaluate("e => e.contains(document.activeElement)")
    p.keyboard.press("Escape")
    assert d.count() == 0 and p.evaluate("document.activeElement.hasAttribute('data-add')")
    unnamed = p.evaluate("""() => [...document.querySelectorAll('.hcbc-page input, .hcbc-page select, .hcbc-page button')]
        .filter(e => !(e.labels && e.labels.length) && !e.getAttribute('aria-label') && !e.textContent.trim()).length""")
    assert unnamed == 0
    tab.clean()


def test_a_chosen_model_that_does_not_fit_any_more(tab, app, fake):
    ready(app, key=ADA)
    pid = add_provider(app, fake)["id"]
    m = add_model(app, pid)
    assert app.post("/api/community/models/test", {"id": m["id"]}).json()["ok"]
    assert app.post("/api/community/models/roles", {"robot": m["id"], "small": m["id"]}).status_code == 200
    p = tab.open("#/models").page
    p.get_by_label("Special steps of a business on your own model").wait_for()
    p.get_by_label("Special steps of a business on your own model").select_option("hyperc")
    p.get_by_text("Saved. It counts from the next run.").wait_for()
    assert app.http.get("/api/community/models").json()["steps"] == {"ask": True, "hyperc": True}
    fake.good = False
    assert not app.post("/api/community/models/test", {"id": m["id"]}).json()["ok"]
    p.reload()
    banner = p.locator(".hcbc-waits")
    banner.wait_for()
    assert banner.count() == 1 and "Robots wait." in banner.inner_text() and "No other model takes over" in banner.inner_text()
    tab.no_dashes(); tab.fits()
    fake.good = True
    banner.get_by_role("button", name="Test again").click()
    dialog(tab).get_by_text("This model can run robots and be the supervisor.").wait_for()
    p.keyboard.press("Escape")
    banner.wait_for(state="detached")
    tab.clean()


def answers(n):
    return lambda route: route.fulfill(json={"found": [{"kind": "ollama", "label": "Ollama", "models": n}]})


def test_ollama_on_this_computer_is_offered(browser, app, fake):
    ready(app)
    for width in ("wide", "narrow"):
        tab = Tab(browser, app, width)
        n = {"wide": 0, "narrow": 3}[width]
        tab.page.route("**/api/community/models/local", answers(n))
        p = tab.open("#/models").page
        found = p.locator(".hcbc-found")
        found.wait_for()
        words = found.inner_text()
        assert "Ollama is running on this computer." in words
        assert ("ollama pull" in words) == (n == 0) and ("3 models" in words) == (n == 3)
        # nothing to think with yet: choosing a provider comes before the roles
        assert p.locator(".hcbc-empty").is_visible() and not p.get_by_role("region", name="Which model does what").is_visible()
        tab.no_dashes(); tab.fits(); tab.clean()
        tab.close()


def test_a_failed_test_says_how_to_make_the_context_longer(tab, app, fake):
    ready(app)
    m = add_model(app, add_provider(app, fake)["id"])
    app.post("/api/community/models/test", {"id": m["id"]})
    def short(said):
        for p in said["providers"]:
            for x in p["models"]:
                x["test"]["roles"]["robot"] = x["test"]["ok"] = False
                c = next(c for c in x["test"]["checks"] if c["key"] == "context")
                c.update(ok=False, words="It holds 4,096 tokens.", steps=[{"words": "Start Ollama again:", "copy": "sudo systemctl restart ollama"}])
    tab.answers_with("/api/community/models", short)
    p = tab.open("#/models").page
    p.locator(f'[data-at="result:{m["id"]}"]').click()
    d = dialog(tab)
    d.get_by_text("sudo systemctl restart ollama").wait_for()
    assert d.get_by_role("button", name="Copy", exact=True).is_visible()
    assert "primary" in d.get_by_role("button", name="Test again").get_attribute("class")
    tab.fits(); tab.no_dashes(); tab.clean()


def test_web_models_the_chatgpt_plan_comes_before_the_providers(tab, app, fake):
    ready(app)
    p = tab.open("#/models").page
    p.get_by_text("You have not added a provider yet.").wait_for()
    assert "your ChatGPT plan" in p.locator(".pagehead .sub").inner_text()
    # (read in one go: the page may be drawn anew between two looks)
    cards = """() => [...document.querySelectorAll('.hcbc-own > .card')].map(e => 'plan' in e.dataset ? 'plan' : e.dataset.provider || 'empty')"""
    assert p.evaluate(cards) == ["plan", "empty"]
    assert "Claude Code" not in p.locator(".hcbc-own").inner_text()
    pid = add_provider(app, fake)["id"]                                     # with a provider the member's own come first
    p.reload()
    p.locator(f'[data-provider="{pid}"]').wait_for()
    assert p.evaluate(cards) == [pid, "plan"]
    tab.fits()
    tab.no_dashes()
    tab.clean()


def test_web_models_claude_alone_needs_a_second_model(tab, app, fake):
    """Robots run in Claude Code: both pages say that this choice stands, and what is still missing."""
    ready(app, welcome=False)
    tab.answers_with("/api/community/state", lambda s: s["agents"].update(robots="claude"))
    p = tab.open("#/welcome").page
    p.get_by_role("button", name="Next: choose a second model").wait_for()
    tab.go("#/models")
    tab.welcome()                                                           # (the first-run page comes first)
    ready(app)
    p.reload()
    tab.go("#/models")
    p.get_by_text("Your robots run in Claude Code. The Business chat and the short calls between the robots' steps need one more model.").wait_for()
    p.get_by_text("You have not added a provider yet.").wait_for()
    pid = add_provider(app, fake)["id"]                                     # a provider without a model is not enough
    p.reload()
    p.locator(f'[data-provider="{pid}"]').wait_for()
    p.get_by_text("need one more model.").wait_for()
    add_model(app, pid)
    p.reload()
    row(tab, "Large").wait_for()
    assert p.get_by_text("need one more model.").count() == 0
    tab.go("#/welcome")
    p.reload()
    p.get_by_role("button", name="Open Business Builder").wait_for()
    tab.no_dashes()
    tab.clean()


def test_web_models_the_page_is_drawn_before_the_state_is_known(tab, app):
    ready(app)
    held = []
    tab.page.route(re.compile("/api/community/state"), held.append)
    p = tab.open("#/models").page
    p.get_by_text("You have not added a provider yet.").wait_for()          # (the models' answer came first)
    assert held and p.locator(".hcbc-models .banner").count() == 0          # nothing is said about an account nobody knows of
    p.unroute(re.compile("/api/community/state"))                           # (the held answer goes on)
    tab.clean()
