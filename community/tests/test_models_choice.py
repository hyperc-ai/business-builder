"""Which model runs when the member signs in or out, and what the page says about HyperC meanwhile."""
from __future__ import annotations

import pytest
from test_models_registry import page, robot  # noqa: F401
from test_models_support import FakeChat, user, world  # noqa: F401
from test_models_wires import request


@pytest.mark.parametrize("source,taken", [("agent", False), ("", False), ("supervisor", True), ("chat", True)])
def test_a_robots_own_work_never_moves_to_the_members_own_model(world, source, taken):  # noqa: F811
    """After a sign-out it would spend the member's money at another company, unasked. The app's short calls name
    HyperC's small model in their code: signed out, those are the member's own small model's."""
    from bizbuilder import llm
    fake = FakeChat()
    world.add(fake, "custom")
    r = world.post("responses", request("deepseek-flash", [user("Go")]), headers={"X-HCB-Source": source})
    assert (r.status_code == 200) == taken == bool(fake.seen), r.text
    if not taken:
        e = r.json()["error"]
        assert r.status_code == 400 and e["code"] == "not_signed_in"
        assert e["message"] == "DeepSeek V4.1 Flash is one of HyperC's models, and you are not signed in to HyperC. Sign " \
                               "in, or choose one of your own in Models."
        assert not llm.is_budget_error(r.status_code, r.text) and not llm.is_upstream_outage(r.status_code, r.text)
    assert world.hub.seen == []


def signed_out(world):  # noqa: F811
    """As signin.logout leaves the home."""
    from hcb_community import seeds
    world.sign_out()
    seeds.remember(left_hyperc=True)


def test_the_first_model_is_a_choice_that_stays(world, page):  # noqa: F811
    from bizbuilder import db, robot_models
    first = page_adds(world, page, "first")
    assert page("GET")["roles"] == {"robot": first, "small": first, "embed": None}
    assert db.get_setting("exec_model") == first and db.get_setting("flash_model") == first
    # another one passes its test, which the first never had: nothing moves
    second = page_adds(world, page, "second")
    assert page("POST", "/test", {"id": second})["ok"]
    assert page("GET")["roles"] == {"robot": first, "small": first, "embed": None}
    # nor when the member signs in to HyperC for the first time
    world.sign_in()
    robot_models.catalog(force=True)
    got = page("GET")
    assert got["roles"] == {"robot": first, "small": first, "embed": None} and got["choices"][0]["id"] == "deepseek-flash"
    assert robot_models.install_model() == first and robot_models.small_model() == first


def page_adds(world, page, label):  # noqa: F811
    from test_models_support import OWN_KEY, serve
    fake = FakeChat(robot)
    port = world.stack.enter_context(serve(fake.app))
    p = page("POST", "/providers", {"kind": "custom", "label": label, "base_url": f"http://127.0.0.1:{port}/v1", "key": OWN_KEY})
    return page("POST", f"/providers/{p['id']}/models", {"model": "model-a", "context_window": 200_000})["models"][0]["id"]


def test_after_a_sign_out_the_robots_wait_for_a_choice(world, page):  # noqa: F811
    from bizbuilder import db, robot_models
    world.sign_in()
    robot_models.catalog(force=True)
    mine = page_adds(world, page, "mine")
    assert page("GET")["roles"] == {"robot": "deepseek-flash", "small": "deepseek-flash", "embed": None}
    signed_out(world)
    robot_models.catalog(force=True)
    got = page("GET")
    assert got["hub"] == {"state": "signed_out", "words": ""}
    assert got["roles"] == {"robot": "deepseek-flash", "small": mine, "embed": None}
    page("POST", "/test", {"id": mine})
    assert page("GET")["roles"]["robot"] == "deepseek-flash" and db.get_setting("exec_model", "x") != mine
    assert page("POST", "/roles", {"robot": mine})["roles"]["robot"] == mine
    world.sign_in()
    assert page("GET")["roles"]["robot"] == mine


def test_the_page_says_how_it_stands_with_hyperc(world, page, monkeypatch):  # noqa: F811
    from bizbuilder import robot_models
    from hcb_community.models import api
    monkeypatch.setattr(api, "ASK_AGAIN_S", 0)
    page_adds(world, page, "mine")
    assert page("GET")["hub"] == {"state": "signed_out", "words": ""}
    world.sign_in()
    from hcb_community.models import router
    assert router.hub()["state"] == "ok" and "being asked" in router.hub()["words"]           # nothing was heard yet
    world.hub.mode = "down"
    robot_models.catalog(force=True)
    got = page("GET")["hub"]
    assert got["state"] == "unreachable" and got["words"].startswith("HyperC failed to answer (HTTP 503). Its models")
    world.hub.mode = "ok"                                       # opening the page asks again
    got = page("GET")
    assert got["hub"] == {"state": "ok", "words": ""} and got["choices"][0]["id"] == "deepseek-flash"
    world.hub.mode = "down"
    robot_models.catalog(force=True)
    got = page("GET")
    assert got["hub"]["state"] == "saved" and "the list it sent last time" in got["hub"]["words"]
    assert got["choices"][0]["id"] == "deepseek-flash"
    world.hub.mode = "refuse"
    robot_models.catalog(force=True)
    assert "Sign in again" in page("GET")["hub"]["words"]


def test_hyperc_out_of_reach(world, page, monkeypatch):  # noqa: F811
    from bizbuilder import config, robot_models
    from hcb_community import outage
    page_adds(world, page, "mine")
    world.sign_in()
    monkeypatch.setattr(config, "HUB_URL", "http://127.0.0.1:9/hub")
    robot_models.catalog(force=True)
    assert page("GET")["hub"] == {"state": "unreachable", "words": "HyperC cannot be reached. Its models are not here "
                                                                   "now. Your own models work without it."}
    r = world.post("responses", request("deepseek-flash", [user("Go")]), headers={"X-HCB-Source": "agent"})
    assert r.status_code == 502 and outage.OFFLINE in r.json()["error"]["message"]


def test_hyperc_that_takes_too_long(world, page, monkeypatch):  # noqa: F811
    """The app gives its list up after some seconds: the page must not say then that HyperC has no model."""
    import time

    from bizbuilder import robot_models
    from hcb_community.models import router
    page_adds(world, page, "mine")
    world.sign_in()
    world.hub.mode = "slow"
    monkeypatch.setattr(robot_models, "COLD_WAIT_S", 0.5)
    robot_models.catalog(force=True)
    end = time.monotonic() + 5
    while router.hub()["state"] == "ok" and time.monotonic() < end:
        time.sleep(0.1)
    assert router.hub()["state"] == "unreachable" and router.hub()["words"].startswith("HyperC did not answer in time.")


def test_a_context_length_entered_later_counts(world, page):  # noqa: F811
    """A test kept before the member entered the length does not hold it against the model."""
    fake = FakeChat(robot)
    mid = world.add(fake, "custom", context_window=None)
    pid = mid.split("/")[1]
    got = page("POST", "/test", {"id": mid})
    assert not got["ok"] and got["roles"] == {"robot": False, "small": True}
    assert "context length" in page("POST", "/roles", {"robot": mid}, 409)["detail"]
    m = page("POST", f"/providers/{pid}/models", {"model": "model-a", "context_window": 200_000})["models"][0]
    assert m["test"]["ok"] and m["test"]["roles"] == {"robot": True, "small": True}
    assert m["test"]["checks"][3]["ok"] and "200,000 tokens" in m["test"]["checks"][3]["words"]
    assert page("POST", "/roles", {"robot": mid})["roles"]["robot"] == mid


# ---- a chosen own model stays the choice: nothing moves to HyperC's paid model by itself

def business(**meta):
    """A business as the app reads it, without its folder and robots."""
    from bizbuilder import db
    bid = db.new_id("biz")
    db.x("INSERT INTO businesses(id,name,market_id,folder,created_at,updated_at,meta) VALUES(?,?,?,?,?,?,?)",
         (bid, "Ada's lamps", "m", f"/tmp/{bid}", 1.0, 1.0, db.jdump(meta)))
    return db.business(bid)


@pytest.fixture
def choices(world, page, monkeypatch):  # noqa: F811
    """Signed in, on an own model that passed its test, with the seams that decide which model is used."""
    from bizbuilder import robot_models
    from hcb_community import seams
    for s in seams.SEAMS:
        if s.where in ("robot_models.install_model", "robot_models.small_model", "robot_models.resolve",
                       "runtimes.hyperc_model", "websearch.search", "llm.responses"):
            assert s.problem() is None
            owner, attr = s.find()
            monkeypatch.setattr(owner, attr, s.make(getattr(owner, attr)))
    world.sign_in()
    mine = page_adds(world, page, "mine")
    robot_models.catalog(force=True)
    assert page("POST", "/test", {"id": mine})["ok"]
    page("POST", "/roles", {"robot": mine, "small": mine})
    return mine


def shorten(page, mid, n):  # noqa: F811
    page("POST", f"/providers/{mid.split('/')[1]}/models", {"model": "model-a", "context_window": n})


def test_an_own_model_that_no_longer_fits_makes_the_robots_wait(world, page, choices):  # noqa: F811
    from bizbuilder import robot_models
    from hcb_community import seams
    b, own = business(), business(robot_model=choices)
    assert robot_models.resolve(b)["model"] == choices and robot_models.resolve(b)["state"] != "refused"
    assert page("GET")["waits"] == {}
    shorten(page, choices, 4096)
    for x in (b, own):
        got = robot_models.resolve(x)
        assert got["state"] == "refused" and got["model"] == got["wanted"] == choices
        assert seams.UNFIT in got["why"] and "4,096 tokens" in got["why"] and "Models page" in got["why"]
    assert robot_models.install_model() == robot_models.small_model() == choices
    got = page("GET")
    assert set(got["waits"]) == {"robot", "small"} and got["roles"]["robot"] == got["roles"]["small"] == choices
    # the supervisor's call is refused in words, and nobody else is asked
    r = world.post("responses", request(choices, [user("Go")]), headers={"X-HCB-Source": "supervisor"})
    assert r.status_code == 400 and r.json()["error"]["code"] == "model_unfit", r.text
    assert not [x for x in world.hub.seen if x["path"].startswith("llm/") and not x["path"].endswith("/models")]
    # a business on HyperC's model by the member's own choice goes on
    assert robot_models.resolve(business(robot_model="deepseek-flash"))["model"] == "deepseek-flash"
    shorten(page, choices, 200_000)
    assert robot_models.resolve(b)["state"] != "refused" and page("GET")["waits"] == {}


def test_the_words_of_a_waiting_business_are_known_when_a_model_comes(world, page, choices):  # noqa: F811
    from bizbuilder import robot_models
    from hcb_community import seams
    shorten(page, choices, 4096)
    assert seams.UNFIT in robot_models.resolve(business())["why"]
    import inspect

    from hcb_community import outage
    assert "seams.UNFIT" in inspect.getsource(outage)


def test_signed_out_a_paid_model_never_stands_in_unasked(world, page):  # noqa: F811
    """After a sign-out only a model that costs nothing, or the chosen one, writes the app's short texts."""
    from hcb_community import seeds
    from hcb_community.models import registry
    fake = FakeChat()
    mid = world.add(fake, "custom")                           # (at 127.0.0.1: the member's own server)
    assert registry.stand_in() == mid
    seeds.remember(left_hyperc=True)
    assert registry.stand_in() == mid
    p = registry.provider(mid.split("/")[1])
    assert registry.free(p) and not registry.free({**p, "base_url": "https://api.example.com/v1"})
    assert not registry.free({**p, "kind": "openai"}) and registry.free({**p, "kind": "ollama"})


def test_special_steps_stay_on_the_own_model_unless_allowed(world, page, choices):  # noqa: F811
    from bizbuilder import runtimes
    b, hosted = business(), business(robot_model="deepseek-flash")
    run = {"business_id": b["id"], "meta": {"model_pin": "deepseek-flash", "risk_step": "paths"}}
    assert page("GET")["steps"] == {"ask": True, "hyperc": False}
    assert runtimes.hyperc_model(run, b)[0] == choices
    assert runtimes.hyperc_model({**run, "meta": {"model_pin": "deepseek-flash", "item_investigation": "i"}}, b)[0] == choices
    assert runtimes.hyperc_model({**run, "meta": {"model_pin": "deepseek-flash"}}, b)[0] == "deepseek-flash"  # chosen for the run
    assert runtimes.hyperc_model({**run, "business_id": hosted["id"]}, hosted)[0] == "deepseek-flash"
    assert page("POST", "/steps", {"hyperc": True})["steps"]["hyperc"] is True
    assert runtimes.hyperc_model(run, b)[0] == "deepseek-flash"
    page("POST", "/steps", {"hyperc": "yes"}, 422)


def test_web_search_is_free_on_an_own_model(world, page, choices, monkeypatch):  # noqa: F811
    from bizbuilder import db, llm, websearch
    asked = []
    monkeypatch.setattr(websearch, "deepseek_search", lambda *a, **k: asked.append("deepseek") or {"provider": "deepseek", "results": []})
    monkeypatch.setattr(websearch, "_datagw_search", lambda *a: asked.append("datagw") or [])
    monkeypatch.setattr(websearch, "_bing_rss", lambda q, n: asked.append("bing") or [{"title": "t", "url": "https://e.com", "snippet": ""}])
    b = business()
    assert websearch.search("lamps", business_id=b["id"])["provider"] == "bing_rss" and asked == ["bing"]
    with pytest.raises(llm.LLMError, match="own model"):
        llm.responses({"model": "deepseek-flash", "input": "x", "tools": [websearch.HOSTED_TOOL]}, source="explain", business_id=b["id"])
    asked.clear()
    websearch.search("lamps", business_id=business(robot_model="deepseek-flash")["id"])
    db.set_setting("search_provider", "deepseek")             # chosen in Settings: the member knows what it is
    websearch.search("lamps", business_id=b["id"])
    db.x("DELETE FROM settings WHERE key='search_provider'")
    page("POST", "/steps", {"hyperc": True})
    websearch.search("lamps", business_id=b["id"])
    assert asked == ["deepseek"] * 3


def test_local_servers_are_found(world, page, monkeypatch):  # noqa: F811
    from hcb_community.models import presets
    from test_models_support import serve

    class Listed(FakeChat):
        def listing(self, path):
            return {"object": "list", "data": [{"id": "a"}, {"id": "b"}]}
    port = world.stack.enter_context(serve(Listed().app))
    kinds = dict(presets.KINDS)
    import dataclasses
    kinds["ollama"] = dataclasses.replace(kinds["ollama"], base_url=f"http://127.0.0.1:{port}/v1")
    kinds["lmstudio"] = dataclasses.replace(kinds["lmstudio"], base_url="http://127.0.0.1:9/v1")
    monkeypatch.setattr(presets, "KINDS", kinds)
    assert page("GET", "/local") == {"found": [{"kind": "ollama", "label": kinds["ollama"].label, "models": 2}]}
    page("POST", "/providers", {"kind": "ollama", "base_url": f"http://127.0.0.1:{port}/v1"})
    assert page("GET", "/local") == {"found": []}


def test_how_to_give_a_local_model_a_longer_context(monkeypatch):
    from hcb_community.models import registry
    ollama = {"kind": "ollama", "base_url": "http://127.0.0.1:11434/v1"}
    short = {"model": "qwen3:8b", "context_window": 4096}
    monkeypatch.setattr(registry.sys, "platform", "linux")
    said = registry.longer(ollama, short)
    assert "systemctl edit ollama.service" in said[0]["copy"] and 'OLLAMA_CONTEXT_LENGTH=64000"' in said[1]["copy"]
    assert any(s["copy"] == "OLLAMA_CONTEXT_LENGTH=64000 ollama serve" for s in said)
    monkeypatch.setattr(registry.sys, "platform", "darwin")
    assert "settings of the Ollama app" in registry.longer(ollama, short)[0]["words"]
    assert registry.longer({**ollama, "base_url": "http://192.168.1.9:11434/v1"}, short)[0]["words"].startswith("On the computer where Ollama runs")
    assert registry.longer({"kind": "lmstudio", "base_url": "x"}, {**short, "model": "a b"})[0]["copy"] == "lms load 'a b' --context-length=64000"
    assert registry.longer(ollama, {**short, "context_window": 64000}) == [] == registry.longer({**ollama, "kind": "openai"}, short)
