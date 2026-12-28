"""The member's providers and models: what is accepted, where keys are, which addresses are refused, and the page's
calls, through the app itself."""
from __future__ import annotations

import asyncio
import json

import httpx
import pytest
from fastapi import Request
from fastapi.responses import JSONResponse
from test_models_support import (OWN_KEY, FakeChat, FakeMessages, FakeResponses, serve, world)  # noqa: F401

UI = {"X-HCB-UI": "1", "X-HCB-Client": "app"}


@pytest.fixture
def page(world):  # noqa: F811
    """The app with the page's calls in it, asked as the member's own screen asks."""
    from bizbuilder import app as host
    from fastapi.testclient import TestClient
    from hcb_community.models import api
    if not any(getattr(r, "path", "").startswith("/api/community/models") for r in host.app.router.routes):
        host.app.include_router(api.router)
        # (host.py puts the community's routes before the app's page, which answers every other address)
        added = [r for r in host.app.router.routes if "community/models" in getattr(r, "path", "")]
        for r in added:
            host.app.router.routes.remove(r)
        host.app.router.routes[:0] = added
    with_host = TestClient(host.app, base_url="http://127.0.0.1", client=("127.0.0.1", 50000), headers=UI,
                           raise_server_exceptions=True)
    yield Page(with_host)


class Page:
    def __init__(self, client):
        self.client = client

    def __call__(self, method, path="", body=None, status=200, **kw):
        r = self.client.request(method, "/api/community/models" + path, **({"json": body} if body is not None else {}), **kw)
        assert r.status_code == status, r.text
        return r.json()


def local(port: int, tail: str = "/v1") -> str:
    return f"http://127.0.0.1:{port}{tail}"


# ---- addresses

BAD = [("http://8.8.8.8/v1", "https://"), ("http://169.254.169.254/latest", "not an address"),
       ("https://169.254.169.254/", "not an address"), ("http://0.0.0.0:11434/v1", "not an address"),
       ("http://[fd00:ec2::254]/", "not an address"), ("http://[::ffff:169.254.169.254]/", "not an address"),
       ("http://224.0.0.1/", "not an address"), ("ftp://127.0.0.1/", "https://"), ("127.0.0.1:11434", "https://"),
       ("https://user:pw@example.com/v1", "Leave the key"), ("https://example.com/v1?key=abc", "Leave the key"),
       ("https://example.com/v1#x", "Leave the key"), ("https://exa mple.com/", "Leave the key"), ("", "address"),
       ("https://example.com:99999/", "not a web address"), ("https:///v1", "https://")]


@pytest.mark.parametrize("url,words", BAD)
def test_an_address_that_is_refused(world, url, words):  # noqa: F811
    from hcb_community.models import registry
    with pytest.raises(registry.Invalid) as e:
        registry.add_provider("custom", "x", url)
    assert words in str(e.value), str(e.value)
    assert registry.providers() == []


@pytest.mark.parametrize("url", ["http://127.0.0.1:11434/v1", "http://localhost:1234/v1", "http://192.168.1.20:8000/v1",
                                 "http://10.0.0.5/v1", "http://[::1]:8080/v1", "http://100.100.1.2:11434/v1",
                                 "https://8.8.8.8/v1"])
def test_an_address_that_is_taken(world, url):  # noqa: F811
    from hcb_community.models import registry
    assert registry.add_provider("custom", "x", url)["base_url"] == url


def test_the_apps_own_ports_are_refused(world, monkeypatch):  # noqa: F811
    from bizbuilder import config
    from hcb_community import shared
    from hcb_community.models import registry
    monkeypatch.setenv("P34_WS_DATAGW_URL", f"http://127.0.0.1:{world.port}/secret/datagw")
    shared.write_json("ports.json", {"app": 18123, "gateway": 18124})
    try:
        for port in (config.PORT, world.port, 18123, 18124):
            for host in ("127.0.0.1", "localhost", "[::1]"):
                with pytest.raises(registry.Invalid, match="Business Builder's own"):
                    registry.add_provider("custom", "x", f"http://{host}:{port}/v1")
    finally:
        (shared.base() / "ports.json").unlink()


def test_a_name_is_checked_again_at_every_call(world, monkeypatch):  # noqa: F811
    """A name that pointed to a server of the member's, and points to the app or to a cloud's metadata address later."""
    from hcb_community.models import netguard, registry
    fake = FakeChat()
    now = {"ip": "127.0.0.1"}

    async def lookup(host, port):
        assert host == "models.home.test"
        return [now["ip"]]
    monkeypatch.setattr(netguard, "lookup", lookup)
    with serve(fake.app) as port:
        p = registry.add_provider("custom", "Home", f"http://models.home.test:{port}/v1", OWN_KEY)
        mid = registry.add_model(p["id"], {"model": "m", "context_window": 100_000})["models"][0]["id"]
        ask = {"model": mid, "input": "x"}
        r = world.post("responses", ask)
        assert r.status_code == 200, r.text
        assert fake.seen[0]["headers"]["host"] == f"models.home.test:{port}"
        for ip, words in (("169.254.169.254", "not an address"), ("8.8.8.8", "must start with https://")):
            now["ip"] = ip
            r = world.post("responses", ask)
            assert r.status_code == 400 and words in r.json()["error"]["message"], r.text
        now["ip"] = "127.0.0.1"
        monkeypatch.setattr(netguard, "own_ports", lambda: {port})
        r = world.post("responses", ask)
        assert r.status_code == 400 and "Business Builder's own" in r.json()["error"]["message"]
    assert len(fake.seen) == 1


def test_localhost_finds_a_server_on_the_other_address(world, monkeypatch):  # noqa: F811
    """localhost is ::1 first on many systems, and Ollama listens on 127.0.0.1."""
    from hcb_community.models import netguard, registry

    async def both(host, port):
        return ["::1", "127.0.0.1"]
    monkeypatch.setattr(netguard, "lookup", both)
    with serve(FakeChat(key=False).app) as port:
        p = registry.add_provider("ollama", "", f"http://localhost:{port}")
        assert p["base_url"].endswith("/v1")
        mid = registry.add_model(p["id"], {"model": "m", "context_window": 100_000})["models"][0]["id"]
        assert world.post("responses", {"model": mid, "input": "x"}).status_code == 200


def test_tls_is_checked_for_the_name_and_not_the_address(world, monkeypatch, tmp_path):  # noqa: F811
    """The connection goes to a checked address; the certificate must still be the name's."""
    import ssl
    import subprocess
    from hcb_community.models import netguard
    crt, key = tmp_path / "c.pem", tmp_path / "k.pem"
    subprocess.run(["openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes", "-keyout", key, "-out", crt, "-days", "2",
                    "-subj", "/CN=good.test", "-addext", "subjectAltName=DNS:good.test"], check=True, capture_output=True)
    ctx = ssl.create_default_context(ssl.Purpose.CLIENT_AUTH)
    ctx.load_cert_chain(crt, key)
    trust = ssl.create_default_context(cafile=str(crt))
    monkeypatch.setattr(httpx, "create_ssl_context", lambda **kw: trust)

    async def lookup(host, port):
        return ["127.0.0.1"]
    monkeypatch.setattr(netguard, "lookup", lookup)

    async def go():
        async def answer(r, w):
            await r.readuntil(b"\r\n\r\n")
            w.write(b"HTTP/1.1 200 OK\r\nContent-Length: 2\r\n\r\nok")
            await w.drain()
        server = await asyncio.start_server(answer, "127.0.0.1", 0, ssl=ctx)
        port = server.sockets[0].getsockname()[1]
        try:
            good, bad = f"https://good.test:{port}", f"https://bad.test:{port}"
            assert (await netguard.client("p", good).get(good)).text == "ok"
            with pytest.raises(httpx.ConnectError, match="certificate"):
                await netguard.client("p", bad).get(bad)
        finally:
            server.close()
            await netguard.close()
    asyncio.run(go())


# ---- names

def test_every_model_name_gets_an_id_the_app_can_carry(world):  # noqa: F811
    from bizbuilder import config, robot_models, runtimes
    from hcb_community.models import registry
    p = registry.add_provider("custom", "My Très Long Provider Name, really", "http://127.0.0.1:1/v1")
    names = ["qwen3-coder:30b", "org/model@v1+x", "a" * 150, "openai/gpt-6.1-mini", "gpt-6.1", "[big]", "-x", "é", "e",
             "org/model@v1 x".replace(" ", "~")]
    for n in names:
        p = registry.add_model(p["id"], {"model": n, "context_window": 100_000})
    ids = [m["id"] for m in p["models"]]
    assert len(set(ids)) == len(names) and [m["model"] for m in p["models"]] == names
    assert ids[0] == f"own/{p['id']}/qwen3-coder:30b"
    for i in ids:
        assert robot_models.MODEL_RE.match(i) and runtimes.MODEL_RE.match(i) and not config.retired_gpt_model(i), i
        assert registry.find(i).model["id"] == i
    es = [robot_models._entry(e) for e in registry.entries()]
    assert all(e and e["usable"] and e["main_worker"] for e in es)
    for bad in ("", " ", "a b", "a\nb", "x" * 201, None):
        with pytest.raises(registry.Invalid):
            registry.add_model(p["id"], {"model": bad})


# ---- the page's calls

def test_a_provider_from_the_page(world, page):  # noqa: F811
    from bizbuilder import vault
    from hcb_community import shared
    got = page("GET")
    assert got["providers"] == [] and got["roles"] == {"robot": None, "small": None, "embed": None}
    assert got["spend"] == {"today_usd": 0, "week_usd": 0, "by_business": {}} and got["choices"] == []
    assert {p["kind"] for p in got["presets"]} == {"openai", "anthropic", "openrouter", "deepseek", "ollama", "lmstudio",
                                                   "vllm", "custom"}
    assert all(set(p) == {"kind", "label", "base_url", "key", "key_url", "note"} for p in got["presets"])
    assert "needs a key" in page("POST", "/providers", {"kind": "openai", "label": "x"}, 422)["detail"]
    assert page("POST", "/providers", {"kind": "zzz"}, 422)["detail"]
    fake = FakeMessages()
    with serve(fake.app) as port:
        p = page("POST", "/providers", {"kind": "anthropic", "label": "Claude <b>", "base_url": local(port), "key": OWN_KEY})
        assert p["id"] == "anthropic" and p["key_set"] and p["wire"] == "messages" and p["label"] == "Claude b"
        assert p["base_url"] == local(port, "") and p["max_parallel"] == 8 and p["daily_usd_limit"] is None
        found = page("POST", "/providers/anthropic/discover", {})["models"]
        assert found == [{"model": "claude-test-1", "label": "Claude Test 1", "context_window": 1_000_000}]
        p = page("POST", "/providers/anthropic/models", {"model": "claude-test-1"})
        m = p["models"][0]
        assert (m["id"], m["label"], m["context_window"], m["apply_patch"]) == \
            ("own/anthropic/claude-test-1", "Claude Test 1", 1_000_000, True)
        assert m["prices"] is None and m["test"] is None
        assert "needs prices" in page("PATCH", "/providers/anthropic", {"daily_usd_limit": 5}, 422)["detail"]
        page("POST", "/providers/anthropic/models", {"model": "claude-test-1", "prices": {"miss": 4, "out": 20, "hit": 0.2}})
        p = page("PATCH", "/providers/anthropic", {"daily_usd_limit": 5, "max_parallel": 3, "label": "Mine"})
        assert (p["daily_usd_limit"], p["max_parallel"], p["label"]) == (5, 3, "Mine")
        for bad in ({"max_parallel": 0}, {"daily_usd_limit": -1}, {"daily_usd_limit": "x"}, {"zzz": 1}, {"key": "a b"},
                    {"key": ""}, {"base_url": "http://8.8.8.8"}):
            assert page("PATCH", "/providers/anthropic", bad, 422)["detail"]
        # the key: in the vault only, hidden from robots, and never sent to another server by a change of address
        assert vault.secret("__own_model_anthropic") == OWN_KEY
        assert OWN_KEY not in (shared.base() / "models.json").read_text() and OWN_KEY not in json.dumps(page("GET"))
        assert "Enter the key again" in page("PATCH", "/providers/anthropic", {"base_url": "https://9.9.9.9"}, 422)["detail"]
        p2 = page("POST", "/providers", {"kind": "anthropic", "label": "", "base_url": local(port), "key": OWN_KEY})
        assert p2["id"] == "anthropic-2"
        c = page("GET")["choices"]
        assert c == [{"id": m["id"], "label": "Claude Test 1 (Mine)", "own": True, "main_worker": True, "small": True}]
    assert page("DELETE", "/providers/anthropic-2") == {} and not vault.secret("__own_model_anthropic-2")
    assert page("DELETE", "/providers/anthropic-2", status=404)["detail"]


def test_only_the_member_changes_models(world, page):  # noqa: F811
    for headers in ({"X-HCB-UI": "1", "X-HCB-Client": ""}, {**UI, "X-HCB-Agent": "Claude Code"}):
        for method, path in (("POST", "/providers"), ("PATCH", "/providers/x"), ("DELETE", "/providers/x"), ("POST", "/test"),
                             ("POST", "/roles"), ("POST", "/providers/x/discover")):
            r = page.client.request(method, "/api/community/models" + path, json={}, headers=headers)
            assert r.status_code == 403 and "Only you" in r.json()["detail"], (method, path, r.text)
    r = page.client.post("/api/community/models/providers", json={}, headers={"X-HCB-UI": "0"})
    assert r.status_code == 403


def test_what_providers_say_about_their_models(world, page):  # noqa: F811
    lists = {
        "openrouter": ({"data": [{"id": "maker/m1", "name": "Maker: M1", "context_length": 131072, "pricing": {
            "prompt": "0.0000003", "completion": "0.0000012", "input_cache_read": "0.00000003"}, "architecture": {
                "input_modalities": ["text", "image"], "output_modalities": ["text"]}, "supported_parameters": ["tools"],
            "top_provider": {"max_completion_tokens": 32000}},
            {"id": "maker/auto", "name": "Auto", "pricing": {"prompt": "-1", "completion": "-1"}}]}, "maker/m1", 131072,
            {"hit": 0.03, "miss": 0.3, "out": 1.2}),
        "vllm": ({"data": [{"id": "q/w", "max_model_len": 40960}]}, "q/w", 40960, None),
        "deepseek": ({"data": [{"id": "deepseek-flash"}]}, "deepseek-flash", None, "list"),
        "openai": ({"data": [{"id": "gpt-x"}, {"id": "text-embedding-3-small"}, {"id": "whisper-1"}]}, "gpt-x", None, None)}
    from bizbuilder import llm
    for kind, (doc, name, ctx, prices) in lists.items():
        fake = FakeChat()
        fake.listing = lambda path, d=doc: d if path.endswith("models") else None
        with serve(fake.app) as port:
            page("POST", "/providers", {"kind": kind, "base_url": local(port), "key": OWN_KEY})
            found = page("POST", f"/providers/{kind}/discover", {})["models"]
            assert next(m for m in found if m["model"] == name)["context_window"] == ctx
            assert not [m for m in found if "embed" in m["model"] or "whisper" in m["model"]]
            m = page("POST", f"/providers/{kind}/models", {"model": name})["models"][0]
            assert m["context_window"] == ctx
            assert m["prices"] == ({k: llm.PRICES[name][k] for k in ("hit", "miss", "out")} if prices == "list" else prices)
    # a server without a list, and one that is not there
    fake = FakeChat()
    fake.listing = lambda path: None
    with serve(fake.app) as port:
        page("POST", "/providers", {"kind": "custom", "label": "Quiet", "base_url": local(port)})
        assert "type the model's name" in page("POST", "/providers/quiet/discover", {}, 502)["detail"]
        assert page("POST", "/providers/quiet/models", {"model": "typed"})["models"][0]["context_window"] is None
    assert "cannot be reached" in page("POST", "/providers/quiet/discover", {}, 502)["detail"]
    # a key the provider does not know: the page takes the member back to it
    class Strict(FakeChat):
        async def handle(self, path, request: Request):
            return JSONResponse({"error": {"message": "Incorrect API key"}}, 401)
    with serve(Strict().app) as port:
        page("POST", "/providers", {"kind": "custom", "label": "Strict", "base_url": local(port), "key": "own-WRONG-KEY"})
        r = page("POST", "/providers/strict/discover", {}, 502)
        assert r["code"] == "wrong_key" and "HTTP 401" in r["detail"]


def test_a_new_key_is_tried_before_it_is_saved(world, page):  # noqa: F811
    from hcb_community.models import registry

    class Picky(FakeChat):
        async def handle(self, path, request: Request):
            if self.key_of(request) != OWN_KEY:
                return JSONResponse({"error": {"message": f"Incorrect API key {self.key_of(request)}"}}, 401)
            return JSONResponse({"data": [{"id": "m"}]})
    with serve(Picky().app) as port:
        page("POST", "/providers", {"kind": "custom", "label": "Picky", "base_url": local(port), "key": OWN_KEY})
        r = page("POST", "/providers/picky/discover", {"key": "own-WRONG-KEY"}, 502)
        assert r["code"] == "wrong_key" and "own-WRONG-KEY" not in r["detail"]
        assert page("POST", "/providers/picky/discover", {})["models"] and "trial_key" not in registry.provider("picky")
        assert "spaces" in page("POST", "/providers/picky/discover", {"key": "a b"}, 422)["detail"]


def test_a_server_typed_without_its_version(world, page):  # noqa: F811
    fake = FakeChat()
    fake.listing = lambda path: {"data": [{"id": "m"}]} if path == "v1/models" else None
    with serve(fake.app) as port:
        assert page("POST", "/providers", {"kind": "custom", "label": "S", "base_url": local(port, "/")})["base_url"] == \
            local(port)
        assert page("POST", "/providers", {"kind": "lmstudio", "base_url": local(port, "")})["base_url"] == local(port)


def robot(n, results):
    """A model that passes every check."""
    if not results and n in (1,):
        return [("call", "decide", {"choice": "ship", "why": "paid"})]
    if n == 0:
        return [("text", "71")]
    return [("call", "read_note", {"name": "gate"})] if not results else [("text", f"It says: {results[-1]}")]


@pytest.mark.parametrize("cls,kind,modes", [(FakeChat, "custom", {}), (FakeMessages, "anthropic", {}),
                                            (FakeResponses, "openai", {}),
                                            (FakeResponses, "deepseek", {"deepseek": True})])
def test_test_this_model(world, page, cls, kind, modes):  # noqa: F811
    fake = cls(robot, **modes)
    mid = world.add(fake, kind, "claude-test-1" if kind == "anthropic" else "model-a")
    got = page("POST", "/test", {"id": mid})
    assert not fake.refused, fake.refused
    assert got["ok"] and got["roles"] == {"robot": True, "small": True}, got
    assert [c["key"] for c in got["checks"]] == ["answer", "tool", "stream", "context"]
    assert all(set(c) == {"key", "ok", "words", "ms"} | ({"steps"} if c["key"] == "context" else set()) for c in got["checks"])
    kept = page("GET")["providers"][0]["models"][0]["test"]
    assert set(kept) == {"at", "ok", "checks", "roles"} and kept["roles"] == got["roles"]
    assert page("GET")["spend"]["today_usd"] == 0 and len(world.ledger()) == 4


def test_a_model_that_cannot_call_tools(world, page):  # noqa: F811
    from bizbuilder import robot_models
    world.sign_in()
    mid = world.add(FakeChat(lambda n, r: [("text", "71, of course")]), "custom")
    got = page("POST", "/test", {"id": mid})
    assert not got["ok"] and got["roles"] == {"robot": False, "small": False}
    assert [c["ok"] for c in got["checks"]] == [True, False, False, True]
    assert "did not pass its test" in page("POST", "/roles", {"robot": mid}, 409)["detail"]
    assert not robot_models.is_offered(mid, "any")


def test_a_bad_minute_at_the_provider_does_not_take_the_model_away(world, page):  # noqa: F811
    fake = FakeChat(robot)
    mid = world.add(fake, "custom")
    assert page("POST", "/test", {"id": mid})["ok"]
    fake.script = lambda n, r: [("status", 503, {"error": "busy"})]
    got = page("POST", "/test", {"id": mid})
    assert not got["ok"] and [c["words"] for c in got["checks"][1:]] == ["Not tried: the model could not be reached."] * 3
    assert page("GET")["providers"][0]["models"][0]["test"]["roles"] == {"robot": True, "small": True}


@pytest.mark.parametrize("real,robot_ok,small_ok", [(4096, False, False), (32768, False, True), (131072, True, True)])
def test_ollamas_real_context_counts(world, page, real, robot_ok, small_ok):  # noqa: F811
    """Ollama gives a model a short context by itself, whatever the model could have."""
    fake = FakeChat(robot, ollama=True, key=False)
    fake.listing = lambda path: {"models": [{"name": "model-a:latest", "context_length": real}]} if path == "api/ps" else \
        {"data": [{"id": "model-a"}]}
    mid = world.add(fake, "ollama", key=None)
    got = page("POST", "/test", {"id": mid})
    assert got["roles"] == {"robot": robot_ok, "small": small_ok}, got
    assert f"{real:,} tokens" in got["checks"][3]["words"]
    assert page("GET")["providers"][0]["models"][0]["context_window"] == real


# ---- roles, and taking a model away

def test_roles_are_the_apps_own_settings(world, page):  # noqa: F811
    from bizbuilder import db, robot_models
    a = world.add(FakeChat(), "custom", "a")
    b = world.add(FakeChat(), "vllm", "b")
    small = world.add(FakeChat(), "lmstudio", "s", context_window=20_000)
    assert page("GET")["roles"] == {"robot": a, "small": a, "embed": None}      # signed out: what runs is said
    assert page("POST", "/roles", {"robot": b, "small": small})["roles"] == {"robot": b, "small": small, "embed": None}
    assert db.get_setting("exec_model") == b and db.get_setting("flash_model") == small
    assert robot_models.install_model() == b and robot_models.small_model() == small
    assert "64,000 or more" in page("POST", "/roles", {"robot": small}, 409)["detail"]
    assert "embedding" in page("POST", "/roles", {"embed": a}, 422)["detail"]
    assert page("POST", "/roles", {"robot": "own/x/y"}, 422)["detail"]
    assert page("POST", "/roles", {"boss": a}, 422)["detail"]
    assert page("POST", "/roles", {"robot": "deepseek-flash"}, 422)["detail"]     # signed out: not one that runs
    world.sign_in()
    assert page("POST", "/roles", {"robot": "deepseek-flash"})["roles"]["robot"] == "deepseek-flash"
    assert page("POST", "/roles", {"robot": b})["roles"]["robot"] == b
    assert [c["id"] for c in page("GET")["choices"]] == ["deepseek-flash", a, b, small]


def business(model):
    from bizbuilder import db
    db.insert("businesses", {"id": "biz1", "name": "Shop", "market_id": "m", "folder": "/nonexistent", "created_at": db.now(),
                             "updated_at": db.now(), "meta": json.dumps({"robot_model": model})})


@pytest.mark.parametrize("signed_in", [True, False])
def test_a_model_in_use_is_not_taken_away_by_accident(world, page, signed_in, monkeypatch):  # noqa: F811
    from bizbuilder import businesses, db, robot_models
    monkeypatch.setattr(businesses, "refresh_agent_files", lambda b: None)      # (its folder is not real)
    a = world.add(FakeChat(), "custom", "a", label="First")
    b = world.add(FakeChat(), "vllm", "b")
    if signed_in:
        world.sign_in()
    page("POST", "/roles", {"robot": a, "small": a})
    business(a)
    said = page("DELETE", "/providers/first", status=409)["detail"]
    assert "the robots" in said and "the supervisor" in said and "“Shop”" in said
    assert page("DELETE", f"/providers/first/models?model={a}", status=409)["detail"]
    assert page("DELETE", "/providers/vllm/models?model=zzz", status=404)["detail"]
    assert page("DELETE", "/providers/first?force=1") == {}
    then = "deepseek-flash" if signed_in else b
    assert page("GET")["roles"] == {"robot": then, "small": then, "embed": None}
    assert db.get_setting("exec_model") == then and db.businesses()[0]["meta"]["robot_model"] == ""
    assert robot_models.install_model() == then and robot_models.small_model() == then
    # the last one, signed out: nothing is left to run, and nothing breaks
    page("DELETE", "/providers/vllm?force=1")
    assert page("GET")["roles"]["robot"] == ("deepseek-flash" if signed_in else None)
    from hcb_community import models
    assert not models.has_own() and models.small_model() is None


def test_a_damaged_file_costs_nothing_but_itself(world, page):  # noqa: F811
    from hcb_community import shared
    (shared.base() / "models.json").write_text("{ not json")
    assert page("GET")["providers"] == []
    assert (shared.base() / "models.json.damaged").exists()
    (shared.base() / "models.json").write_text(json.dumps({"v": 1, "providers": [{"id": "x"}, 3, {"id": "Bad Id", "kind":
                                                          "custom", "models": []}]}))
    assert page("GET")["providers"] == []
