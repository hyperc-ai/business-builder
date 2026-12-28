"""The member's ChatGPT plan: OpenAI's sign-in for apps on the user's computer, and calls with it, against a strict
stand-in of both (auth.openai.com and api.openai.com) on this computer."""
from __future__ import annotations

import base64
import contextlib
import hashlib
import json
import logging
import sqlite3
import threading
import time
import uuid
from urllib.parse import parse_qs, urlencode, urlsplit

import httpx
import pytest
from cryptography.hazmat.primitives.asymmetric import padding, rsa
from cryptography.hazmat.primitives.hashes import SHA256
from fastapi import Request
from fastapi.responses import JSONResponse, RedirectResponse, Response
from fastapi.routing import APIRoute
from test_models_registry import page  # noqa: F401
from test_models_app import CODEX, run_codex
from test_models_support import PATCH, SHELL, FakeResponses, Refuse, events, need, only, serve, user, world  # noqa: F401
from test_models_wires import items_of, request, turn

SCOPES = "openid profile email offline_access resource.invoke chatgpt.tokens.use.direct"
MID = "own/chatgpt/gpt-6.2-sol"
KEY = rsa.generate_private_key(65537, 2048)
ALIEN = rsa.generate_private_key(65537, 2048)
SEARCH = {"type": "web_search"}
SPACE = {"type": "namespace", "name": "mcp__files", "description": "Files", "tools": [
    {"type": "function", "name": "read", "description": "Reads", "strict": False, "parameters": {"type": "object", "properties": {}}}]}


def b64(b: bytes) -> str:
    return base64.urlsafe_b64encode(b).rstrip(b"=").decode()


class OpenAI(FakeResponses):
    """Both servers. The sign-in checks every parameter OpenAI's pages name; the API refuses what a plan does not take.

    `say`: what the next sign-in does otherwise: deny, scope (granted), claims (over the ID token's), key (that signs it),
    client (the id in the callback, None: none), sub. `refresh`: (status, body) of the next refreshes."""

    TOP = {"model", "input", "instructions", "tools", "tool_choice", "parallel_tool_calls", "reasoning", "store", "stream",
           "include", "prompt_cache_key", "text"}
    MODELS = [{"slug": "gpt-6.2-sol", "display_name": "GPT-6.2 Sol", "visibility": "list"},
              {"slug": "gpt-hidden", "display_name": "Hidden", "visibility": "hide"},
              {"slug": "gpt-6-luna", "display_name": "GPT-6 Luna", "visibility": "list"}]

    def __init__(self, script=None, **modes):
        super().__init__(script, **modes)
        self.url, self.say, self.refresh = "", {}, None
        self.asked: list[dict] = []                 # the parameters of each authorize request
        self.forms: list[dict] = []                 # and of each token request
        self.revoked: list[dict] = []
        self.revoke_status = 200
        self.codes: dict[str, dict] = {}
        self.good: set[str] = set()                 # access tokens that work now
        self.fresh: dict[str, str] = {}             # refresh token -> the client it belongs to
        self.lasts, self.earliest = 3600, 0
        self.wait = 0.0
        self.app.router.routes[:0] = [
            APIRoute("/api/accounts/authorize", self.authorize, methods=["GET"]),
            APIRoute("/api/accounts/oauth/token", self.token, methods=["POST"]),
            APIRoute("/api/accounts/oauth/revoke", self.revoke, methods=["POST"]),
            APIRoute("/.well-known/jwks.json", self.jwks, methods=["GET"]),
            APIRoute("/.well-known/openid-configuration", lambda: {
                "revocation_endpoint": f"{self.url}/api/accounts/oauth/revoke"}, methods=["GET"])]

    # ---- the sign-in

    def authorize(self, request: Request):
        q = dict(request.query_params)
        self.asked.append(q)
        new = q["client_id"] == "dynamic_agent_client"
        good = set(q) - {"id_token_hint", "login_hint", "prompt"} == {
            "client_id", "ext_agent_host_id", "response_type", "redirect_uri", "scope", "resource", "state", "nonce",
            "code_challenge", "code_challenge_method", *(["agent_name_hint"] if new else [])} \
            and q["scope"] == SCOPES and q["resource"] == "https://api.openai.com/v1" and q["response_type"] == "code" \
            and q["code_challenge_method"] == "S256" and q["redirect_uri"].startswith("http://127.0.0.1:") \
            and q["ext_agent_host_id"].startswith("urn:uuid:") and (new or q["client_id"].startswith("oaiapp_"))
        if not good:
            return JSONResponse({"error": "invalid_request", "q": q}, 400)
        back = {"state": q["state"], "iss": self.url}
        if self.say.get("deny"):
            return RedirectResponse(f"{q['redirect_uri']}?{urlencode({**back, 'error': 'access_denied'})}")
        cid = f"oaiapp_{uuid.uuid4().hex[:12]}" if new else q["client_id"]
        code = f"code-{uuid.uuid4().hex}"
        self.codes[code] = {**q, "client_id": cid}
        named = self.say.get("client", cid if new else None)
        return RedirectResponse(f"{q['redirect_uri']}?{urlencode({**back, 'code': code, **({'client_id': named} if named else {})})}")

    async def token(self, request: Request):
        f = {k: v[0] for k, v in parse_qs((await request.body()).decode()).items()}
        self.forms.append(f)
        if self.wait:
            import asyncio
            await asyncio.sleep(self.wait)
        if f["resource"] != "https://api.openai.com/v1":
            return JSONResponse({"error": "invalid_target"}, 400)
        if f["grant_type"] == "refresh_token":
            if self.refresh:
                return JSONResponse(self.refresh[1], self.refresh[0])
            if self.fresh.pop(f["refresh_token"], None) != f["client_id"]:
                return JSONResponse({"error": {"code": "refresh_token_reused", "message": f"{f['refresh_token']} was used"}}, 400)
            return self._tokens(f["client_id"], SCOPES)
        c = self.codes.pop(f["code"], None)
        if not c or set(f) != {"grant_type", "client_id", "code", "code_verifier", "redirect_uri", "resource"} \
                or f["client_id"] != c["client_id"] or f["redirect_uri"] != c["redirect_uri"] \
                or b64(hashlib.sha256(f["code_verifier"].encode()).digest()) != c["code_challenge"]:
            return JSONResponse({"error": "invalid_grant"}, 400)
        now = int(time.time())
        claims = {"iss": self.url, "aud": [f["client_id"]], "sub": self.say.get("sub", "user-1"), "email": "ada@example.com",
                  "nonce": c["nonce"], "iat": now, "exp": now + 3600, **self.say.get("claims", {})}
        return {**self._tokens(f["client_id"], self.say.get("scope", SCOPES)), "id_token": self.sign(claims)}

    def sign(self, claims: dict) -> str:
        head = b64(json.dumps({"alg": "RS256", "kid": "k1"}).encode()) + "." + b64(json.dumps(claims).encode())
        return head + "." + b64(self.say.get("key", KEY).sign(head.encode(), padding.PKCS1v15(), SHA256()))

    def _tokens(self, cid: str, scope: str) -> dict:
        at, rt = f"at.{uuid.uuid4().hex}", f"rt.{uuid.uuid4().hex}"
        self.good = {at}
        self.fresh[rt] = cid
        return {"access_token": at, "refresh_token": rt, "token_type": "Bearer", "expires_in": self.lasts, "scope": scope,
                "earliest_refresh_at": self.earliest}

    async def revoke(self, request: Request):
        self.revoked.append({k: v[0] for k, v in parse_qs((await request.body()).decode()).items()})
        return Response(status_code=self.revoke_status)

    def jwks(self):
        n = KEY.public_key().public_numbers()
        return {"keys": [{"kty": "RSA", "kid": "k1", "alg": "RS256", "use": "sig", "n": b64(n.n.to_bytes(256)), "e": b64(b"\1\0\1")}]}

    # ---- the API

    def key_of(self, request: Request) -> str:
        from test_models_support import OWN_KEY
        return OWN_KEY if super().key_of(request) in self.good else ""

    def refuse(self, e: Refuse) -> JSONResponse:
        if e.status == 401:
            return JSONResponse({"error": {"code": "subscription_sharing_invalid_user", "message": "no"}}, 401, headers={
                "x-request-id": "req_77"})
        return super().refuse(e)

    def listing(self, path: str):
        return {"models": self.MODELS} if path == "v1/models" else None

    async def handle(self, path: str, request: Request):
        if request.method == "GET" and not self.key_of(request):
            return JSONResponse({"detail": "Unauthorized"}, 401)
        return await super().handle(path, request)

    def check(self, b, request):
        need(b.get("stream") is True, "stream must be true")
        need(isinstance(b["input"], list), "input must be a list")
        only(b, self.TOP, "Unsupported parameter")
        for t in b.get("tools") or []:
            need(t["type"] == "web_search", f"unsupported tool {t['type']}")
        mine = [i for i in b["input"] if i["type"] == "additional_tools"]
        need(len(mine) < 2 and all(i["role"] == "developer" for i in mine), "bad additional_tools")
        need(all(i.get("role") != "system" for i in b["input"]), "system items are not supported")
        self.tools = mine[0]["tools"] if mine else []
        return super().check({**b, "tools": [], "input": [i for i in b["input"] if i["type"] != "additional_tools"]}, request)

    def _items(self, b, steps):
        return super()._items({**b, "tools": self.tools}, steps)


@contextlib.contextmanager
def openai(script=None, **modes):
    f = OpenAI(script, **modes)
    with serve(f.app) as port:
        f.url = f"http://127.0.0.1:{port}"
        yield f


@pytest.fixture
def plan(world, monkeypatch):  # noqa: F811
    """The stand-in, with this app on it; nobody is signed in to anything."""
    from hcb_community import chatgpt, shared
    from hcb_community.models import engine, netguard
    away, look = [], netguard.lookup

    async def lookup(host, port):                     # (nothing here may reach the real OpenAI)
        away.extend([] if host == "127.0.0.1" else [host])
        return await look("127.0.0.1", port if host == "127.0.0.1" else 9)
    monkeypatch.setattr(netguard, "lookup", lookup)
    with openai() as f:
        monkeypatch.setenv("HCB_CHATGPT_AUTH_URL", f.url)
        monkeypatch.setenv("HCB_CHATGPT_API_URL", f"{f.url}/v1")
        (shared.base() / chatgpt.FILE).unlink(missing_ok=True)
        chatgpt.forget_memory()
        chatgpt._seen.clear()
        engine._used_up.clear()
        yield f
        chatgpt.forget_memory()
        (shared.base() / chatgpt.FILE).unlink(missing_ok=True)
        assert away == []


def press(plan, **kw) -> dict:
    """The member's browser: the page, and the address it sends them back to, as its query."""
    from hcb_community import chatgpt
    r = httpx.get(chatgpt.start(4117, **kw), trust_env=False)
    assert r.status_code == 307, r.text
    back = urlsplit(r.headers["location"])
    assert back.path == chatgpt.CALLBACK and back.port == 4117
    return {k: v[0] for k, v in parse_qs(back.query).items()}


def sign_in(plan, **kw) -> tuple[int, str]:
    from hcb_community import chatgpt
    return chatgpt.answer(press(plan, **kw))


def code(plan, status: int, name: str, **more):
    """The API answers every call with this error of the plan's."""
    plan.script = lambda n, results: [("status", status, {"error": {"code": name, "message": "Not now.", **more}}, {
        "x-request-id": "req_9"})]


# ---- the sign-in

def test_the_first_sign_in_registers_this_app_and_gives_robots_a_model(world, plan):  # noqa: F811
    from bizbuilder import db, vault
    from hcb_community import chatgpt, shared
    from hcb_community.models import registry
    assert chatgpt.state()["state"] == "out"
    q = press(plan)
    assert chatgpt.state()["state"] == "waiting"
    assert plan.asked[0]["agent_name_hint"] == "Business Builder"
    assert chatgpt.answer(q) == (200, chatgpt.WORDS["done"])
    assert chatgpt.answer(q)[0] == 200                                   # (the page is reloaded: no second exchange)
    assert len(plan.forms) == 1
    s = chatgpt.state()
    assert (s["state"], s["email"], s["model"], s["notice"]) == ("on", "ada@example.com", MID, True)
    # a new home without HyperC: the plan's model is the choice, as any first model is
    assert db.get_setting("exec_model") == MID and db.get_setting("flash_model") == MID
    m = registry.find(MID).model
    assert m["context_window"] == 500_000 and m["label"] == "GPT-6.2 Sol"
    # the tokens are in the vault alone
    at, rt = next(iter(plan.good)), next(iter(plan.fresh))
    assert at in vault.secret(chatgpt.VAULT) and rt in vault.secret(chatgpt.VAULT)
    for f in shared.base().rglob("*"):
        if f.is_file():
            assert at.encode() not in f.read_bytes() and rt.encode() not in f.read_bytes(), f
    assert at not in json.dumps(s) and set(chatgpt.secrets()) >= {at, rt}


def test_a_returning_sign_in_is_the_same_app_there(world, plan):  # noqa: F811
    from hcb_community import chatgpt
    sign_in(plan)
    first, plan.say = plan.asked[0], {}
    assert sign_in(plan)[0] == 200
    again = plan.asked[1]
    assert again["client_id"] == plan.forms[0]["client_id"] and "agent_name_hint" not in again and "prompt" not in again
    assert again["ext_agent_host_id"] == first["ext_agent_host_id"] and again["login_hint"] == "ada@example.com"
    assert again["id_token_hint"].count(".") == 2
    assert again["state"] != first["state"] and again["nonce"] != first["nonce"] and again["code_challenge"] != first["code_challenge"]
    # after a sign-out the ids stay, the ID token does not
    assert chatgpt.signout()["revoked"]
    assert sign_in(plan)[0] == 200
    assert "id_token_hint" not in plan.asked[2] and plan.asked[2]["client_id"] == again["client_id"]
    # another account registers anew
    plan.say = {"sub": "user-2"}
    assert sign_in(plan, other=True)[0] == 200
    assert plan.asked[3]["client_id"] == "dynamic_agent_client" and not {"login_hint", "id_token_hint"} & set(plan.asked[3])
    assert len(plan.revoked) == 2                                        # (the sign-out, and the account before)


BAD = [({"claims": {"aud": ["oaiapp_other"]}}, "unproven"), ({"claims": {"nonce": "old"}}, "unproven"),
       ({"claims": {"iss": "https://evil.example"}}, "unproven"), ({"claims": {"exp": 1000}}, "unproven"),
       ({"key": ALIEN}, "unproven"), ({"client": "oaiapp_changed"}, "refused"), ({"sub": "user-2"}, "other")]


@pytest.mark.parametrize("say,words", BAD, ids=["aud", "nonce", "iss", "exp", "signature", "client", "account"])
def test_an_answer_that_is_not_proven_changes_nothing(world, plan, say, words):  # noqa: F811
    from bizbuilder import vault
    from hcb_community import chatgpt
    sign_in(plan)
    kept = vault.secret(chatgpt.VAULT)
    plan.say = say
    status, said = sign_in(plan)
    assert status >= 400 and said == chatgpt.WORDS[words]
    assert vault.secret(chatgpt.VAULT) == kept and chatgpt.state()["state"] == "on" and chatgpt.state()["failed"]


def test_a_wrong_state_spends_nothing_and_an_old_page_says_so(world, plan):  # noqa: F811
    from hcb_community import chatgpt
    old, q = press(plan), press(plan)
    assert chatgpt.answer({**q, "state": "guess"}) == (400, chatgpt.WORDS["unknown"])
    assert chatgpt.answer(old) == (400, chatgpt.WORDS["older"])
    assert chatgpt.answer({**q, "iss": "https://evil.example"}) == (400, chatgpt.WORDS["unproven"])
    assert plan.forms == []
    q = press(plan)
    chatgpt._pending["until"] = 0
    assert chatgpt.answer(q) == (400, chatgpt.WORDS["late"]) and plan.forms == []
    assert sign_in(plan)[0] == 200


def test_denied_unregistered_and_without_the_plan(world, plan):  # noqa: F811
    from hcb_community import chatgpt
    from hcb_community.models import registry
    plan.say = {"deny": True}
    assert sign_in(plan) == (200, chatgpt.WORDS["denied"]) and plan.forms == [] and chatgpt.state()["state"] == "out"
    plan.say = {"client": None}                                          # a registration without its id is no registration
    assert sign_in(plan) == (400, chatgpt.WORDS["unfinished"]) and plan.forms == []
    plan.say = {"scope": "openid profile email"}
    assert sign_in(plan) == (200, chatgpt.WORDS["no_plan"])
    assert chatgpt.state()["state"] == "no_plan" and registry.providers() == []
    # turned on later: the same client, all scopes, and OpenAI asks the member
    plan.say = {}
    assert sign_in(plan, consent=True)[0] == 200
    assert plan.asked[-1]["prompt"] == "consent" and plan.asked[-1]["client_id"].startswith("oaiapp_")
    assert chatgpt.state()["state"] == "on"


def test_a_cancelled_sign_in_is_ended_at_openai_too(world, plan):  # noqa: F811
    from hcb_community import chatgpt
    plan.wait = 0.6
    q = press(plan)
    threading.Timer(0.2, chatgpt.cancel).start()
    assert chatgpt.answer(q) == (400, chatgpt.WORDS["older"])
    assert chatgpt.state()["state"] == "out" and plan.revoked[0]["token"].startswith("rt.")


# ---- the token

def age(**over) -> None:
    from hcb_community import chatgpt
    chatgpt._keep({**chatgpt._record(), **over})


def test_many_calls_renew_the_token_once(world, plan):  # noqa: F811
    from hcb_community import chatgpt
    sign_in(plan)
    before, plan.wait = chatgpt.token(), 0.2
    age(expires_at=time.time() - 5)
    got: list[str] = []
    ts = [threading.Thread(target=lambda: got.append(chatgpt.ready())) for _ in range(8)]
    for t in ts:
        t.start()
    for t in ts:
        t.join()
    assert len(plan.forms) == 2 and len(set(got)) == 1 and got[0] != before
    assert set(plan.forms[1]) == {"grant_type", "client_id", "refresh_token", "resource"}      # (no scope)
    # kept together: a restart goes on with the new pair
    chatgpt.forget_memory()
    age(expires_at=time.time() - 5)
    assert chatgpt.ready() != got[0] and len(plan.forms) == 3
    # one that ends soon is renewed before its end, but not before OpenAI wants it
    age(expires_at=time.time() + 60, earliest=time.time() + 50)
    chatgpt.ready()
    assert len(plan.forms) == 3
    age(earliest=0)
    chatgpt.ready()
    assert len(plan.forms) == 4


@pytest.mark.parametrize("error", [sqlite3.OperationalError("database is locked"), OSError(28, "No space left on device")],
                         ids=["locked", "full"])
def test_a_renewal_that_cannot_be_saved_ends_no_sign_in(world, plan, monkeypatch, capfd, error):  # noqa: F811
    from bizbuilder import vault
    from hcb_community import chatgpt
    sign_in(plan)
    before, put = chatgpt.token(), vault.put
    age(expires_at=time.time() - 5)

    def fails(*a, **kw):
        raise error
    monkeypatch.setattr(vault, "put", fails)
    new = chatgpt.ready()
    assert new != before and chatgpt.ready() == new and len(plan.forms) == 2
    said = capfd.readouterr().out
    assert "was not saved" in said and new not in said
    monkeypatch.setattr(vault, "put", put)
    assert chatgpt.ready(used=new) not in (before, new) and chatgpt.state()["state"] == "on"      # (the new pair is good)
    chatgpt.forget_memory()
    assert chatgpt.state()["state"] == "on" and chatgpt.token() in plan.good


@pytest.mark.parametrize("name", ["invalid_grant", "invalid_refresh_token", "token_expired", "refresh_token_expired",
                                  "refresh_token_invalidated", "refresh_token_reused"])
def test_a_refresh_that_ends_the_sign_in(world, plan, name):  # noqa: F811
    from bizbuilder import vault
    from hcb_community import chatgpt
    from hcb_community.models import registry
    from hcb_community.models.wires import ProviderError
    sign_in(plan)
    cid = plan.forms[0]["client_id"]
    age(expires_at=0)
    plan.refresh = (400, {"error": name if name == "invalid_grant" else {"code": name}})
    with pytest.raises(ProviderError) as e:
        chatgpt.ready()
    assert e.value.words == chatgpt.WORDS["ended"] and e.value.kind == "refused"
    assert vault.secret(chatgpt.VAULT) == "" and chatgpt.state()["state"] == "ended"
    assert registry.why_not(MID, "robot") == chatgpt.WORDS["ended"] and registry.default("robot") is None
    # the next sign-in is the same app at OpenAI, and the robots' choice works again
    plan.refresh = None
    assert sign_in(plan)[0] == 200 and plan.asked[-1]["client_id"] == cid and registry.why_not(MID, "robot") == ""


@pytest.mark.parametrize("answer", [(500, {}), (503, {"detail": "down"}), (429, {}), (401, {"error": "invalid_client"})])
def test_a_bad_minute_ends_no_sign_in(world, plan, answer):  # noqa: F811
    from bizbuilder import vault
    from hcb_community import chatgpt
    from hcb_community.models.wires import ProviderError
    sign_in(plan)
    age(expires_at=0)
    plan.refresh = answer
    kept = vault.secret(chatgpt.VAULT)
    with pytest.raises(ProviderError):
        chatgpt.ready()
    assert vault.secret(chatgpt.VAULT) == kept and chatgpt.state()["state"] == "on"


def test_signing_out(world, plan, monkeypatch):  # noqa: F811
    from bizbuilder import vault
    from hcb_community import chatgpt
    from hcb_community.models import registry
    monkeypatch.setattr(chatgpt.time, "sleep", lambda s: None)
    sign_in(plan)
    rt, cid, host = next(iter(plan.fresh)), plan.forms[0]["client_id"], plan.asked[0]["ext_agent_host_id"]
    plan.revoke_status = 503
    out = chatgpt.signout()
    assert out == {"revoked": False, "words": chatgpt.WORDS["unconfirmed"]}
    assert plan.revoked == [{"token": rt, "token_type_hint": "refresh_token", "client_id": cid}] * 3
    assert vault.secret(chatgpt.VAULT) == "" and chatgpt._file()["host_id"] == host and chatgpt._file()["client_id"] == cid
    assert registry.why_not(MID, "small") == chatgpt.OFF and registry.stand_in() is None
    r = world.post("responses", request(MID, [user("Go")]), headers={"X-HCB-Source": "agent"})
    assert r.status_code == 503 and chatgpt.OFF in r.text and plan.seen == []


# ---- calls

def test_a_robot_works_over_several_turns_on_the_plan(world, plan):  # noqa: F811
    """As in test_models_wires: commands, a freeform patch, a tool of a namespace. The plan takes the tools in one item of
    the input, and none of the fields it does not know."""
    def script(n, results):
        return [[("think", "I look."), ("call", "exec_command", {"cmd": "ls"}), ("call", "exec_command", {"cmd": "pwd"})],
                [("call", "apply_patch", "*** Begin Patch\n*** End Patch")], [("text", "Done.")]][n]
    plan.script = script
    sign_in(plan)
    more = {"tools": [SHELL, PATCH, SPACE, {"type": "tool_search"}, SEARCH], "temperature": 1, "top_p": 1, "max_output_tokens": 900,
            "truncation": "auto", "user": "x", "metadata": {}, "service_tier": "flex", "previous_response_id": "r",
            "safety_identifier": "me", "reasoning": {"effort": "max"}}
    history = [{"type": "message", "role": "system", "content": "Be kind."}, user("Look.")]
    first = items_of(turn(world, MID, history, **more))
    assert [i["type"] for i in first] == ["reasoning", "function_call", "function_call"]
    history += [*first, *({"type": "function_call_output", "call_id": c["call_id"], "output": "a.txt"} for c in first[1:])]
    second = items_of(turn(world, MID, history, **more))
    assert second[0]["type"] == "custom_tool_call" and second[0]["input"].startswith("*** Begin")
    history += [*second, {"type": "custom_tool_call_output", "call_id": second[0]["call_id"], "output": "ok"}]
    evs = turn(world, MID, history, **more)
    assert evs[-1][0] == "response.completed" and plan.refused == []
    b = plan.seen[0]["body"]
    assert b["input"][0] == {"type": "additional_tools", "role": "developer", "tools": [SHELL, PATCH, SPACE]}
    assert b["tools"] == [SEARCH] and b["store"] is False and b["reasoning"]["effort"] == "high"
    row = world.ledger()[-1]
    assert row["provider"] == "chatgpt" and row["usd"] == 0


def test_a_short_call_and_a_decision(world, plan):  # noqa: F811
    """The plan answers as a stream only; the app gets one object. The supervisor's forced tool call works."""
    sign_in(plan)
    ask = {"model": MID, "messages": [{"role": "system", "content": "Short."}, {"role": "user", "content": "Hi"}],
           "max_tokens": 50, "temperature": 0}
    r = world.post("chat/completions", ask)
    assert r.status_code == 200 and r.json()["choices"][0]["message"]["content"] == "Hello."
    assert r.json()["usage"]["prompt_tokens"] == 1000 and plan.seen[0]["body"]["stream"] is True
    r = world.post("responses", request(MID, [user("Hi")], stream=False))
    assert r.json()["output"][0]["content"][0]["text"] == "Hello."
    plan.script = lambda n, results: [("call", "decide", {"choice": "ship"})]
    tool = {"type": "function", "function": {"name": "decide", "description": "d", "parameters": {"type": "object", "properties": {}}}}
    r = world.post("chat/completions", {**ask, "tools": [tool], "tool_choice": "required"})
    assert r.json()["choices"][0]["message"]["tool_calls"][0]["function"]["name"] == "decide"
    assert plan.refused == []


def test_another_account_goes_on_with_the_first_ones_conversation(world, plan):  # noqa: F811
    """Thinking is sealed for one account. The other one's call goes without it, and the model keeps no mark of that."""
    from hcb_community.models import registry
    plan.script = lambda n, results: [("think", "I look."), ("text", "Hello.")]
    sign_in(plan)
    history = [user("Hi")]
    history += [*items_of(turn(world, MID, history)), user("And now?")]
    turn(world, MID, history)
    assert plan.refused == []
    plan.say = {"sub": "user-2"}
    assert sign_in(plan, other=True)[0] == 200
    plan.sealed.clear()                               # (what the stand-in sealed for the first account)
    for n in (1, 2):
        assert turn(world, MID, history)[-1][0] == "response.completed"
        assert len(plan.refused) == n and "could not be verified" in str(plan.refused[-1])
        sent = plan.seen[-1]["body"]
        assert [i["type"] for i in sent["input"]].count("reasoning") == 0 and sent["include"] == ["reasoning.encrypted_content"]
        assert "Hello." in json.dumps(sent["input"])
    assert not registry.find(MID).model.get("quirks")


def test_a_model_that_declines_is_heard(world, plan, monkeypatch):  # noqa: F811
    """Its words come as a refusal, not as text."""
    said = "I cannot help with that."
    item = {"type": "message", "id": "msg_1", "role": "assistant", "status": "completed", "content": [{"type": "refusal", "refusal": said}]}

    async def stream(b, steps):
        for d in ({"type": "response.refusal.delta", "item_id": "msg_1", "output_index": 0, "content_index": 0, "delta": said},
                  {"type": "response.output_item.done", "output_index": 0, "item": item},
                  {"type": "response.completed", "response": {"id": "r", "status": "completed", "output": [item], "usage": None}}):
            yield f"event: {d['type']}\ndata: {json.dumps(d)}\n\n"
    monkeypatch.setattr(plan, "stream", stream)
    sign_in(plan)
    r = world.post("chat/completions", {"model": MID, "messages": [{"role": "user", "content": "Hi"}]})
    assert r.status_code == 200 and r.json()["choices"][0]["message"]["content"] == said


def test_a_token_that_openai_refuses_is_renewed_once(world, plan):  # noqa: F811
    from hcb_community import chatgpt
    sign_in(plan)
    plan.good = set()
    assert turn(world, MID, [user("Go")])[-1][0] == "response.completed"
    assert len(plan.forms) == 2 and len(plan.seen) == 2
    # and when the new one is refused as well, the sign-in stays, and the member can name the request
    plan.key_of = lambda request: ""
    r = world.post("responses", request(MID, [user("Go")]))
    assert r.status_code == 503 and "req_77" in r.text and len(plan.seen) == 4
    assert chatgpt.state()["state"] == "on" and chatgpt.state()["trouble"]["kind"] == "refused"


ERRORS = [(429, "subscription_sharing_usage_limit_exceeded", 503, "Usage limit reached", "limit"),
          (403, "subscription_sharing_user_not_eligible", 503, "does not let this ChatGPT account", "refused"),
          (403, "subscription_sharing_route_not_supported", 503, "(request req_9)", "refused"),
          (403, "chatpass_v2_scope_not_authorized", 503, "chatpass_v2_scope_not_authorized", "refused"),
          (403, "chatpass_v2_invalid_authorization_context", 503, "does not allow this app", "refused"),
          (400, "subscription_sharing_unsupported_capability", 400, "part of this request: input[3]", None),
          (503, "subscription_sharing_usage_unavailable", 503, "could not check your ChatGPT plan", "busy"),
          (503, "subscription_sharing_user_unavailable", 503, "could not check your ChatGPT plan", "busy")]


@pytest.mark.parametrize("status,name,ours,words,kind", ERRORS, ids=[e[1] for e in ERRORS])
def test_what_openai_refuses_is_said_in_words(world, plan, status, name, ours, words, kind, monkeypatch):  # noqa: F811
    from bizbuilder import llm
    from hcb_community.models import engine, trouble
    monkeypatch.setattr(engine, "PATIENCE_S", 0)
    sign_in(plan)
    code(plan, status, name, param="input[3]")
    r = world.post("responses", request(MID, [user("Go")]))
    assert r.status_code == ours and words in r.json()["error"]["message"], r.text
    assert len(plan.seen) == 1                                           # never the same request again at once
    assert not llm.is_budget_error(r.status_code, r.text)
    t = trouble(MID)
    assert (t and t["kind"]) == kind and (kind != "limit" or t["resume_at"] is None)
    # the same inside an answer that had begun
    plan.script = lambda n, results: [("error", {"code": name, "message": "Not now.", "param": "input[3]"})]
    engine._used_up.clear()
    evs = events(world.post("responses", request(MID, [user("Go")])).text)
    if evs:
        assert evs[-1][0] == "response.failed" and words.replace("(request req_9)", "does not allow") in evs[-1][1]["response"]["error"]["message"]


def test_a_used_up_plan_is_not_asked_again_and_again(world, plan):  # noqa: F811
    from hcb_community.models import engine
    sign_in(plan)
    code(plan, 429, "subscription_sharing_usage_limit_exceeded")
    for _ in range(4):
        r = world.post("responses", request(MID, [user("Go")]))
        assert r.status_code == 503 and "https://chatgpt.com/settings/usage" in r.text
    assert len(plan.seen) == 1
    engine._used_up.update({k: (v[0] - 60, *v[1:]) for k, v in engine._used_up.items()})
    plan.script = lambda n, results: [("text", "Back.")]
    assert turn(world, MID, [user("Go")])[-1][0] == "response.completed"
    from hcb_community.models import trouble
    assert trouble(MID) is None


@pytest.mark.parametrize("status", [401, 403, 503])
def test_an_answer_without_a_code(world, plan, status, monkeypatch):  # noqa: F811
    from hcb_community.models import engine
    monkeypatch.setattr(engine, "PATIENCE_S", 0)
    sign_in(plan)
    plan.script = lambda n, results: [("status", status, {"detail": "Serving region"})]
    r = world.post("responses", request(MID, [user("Go")]))
    assert r.status_code == 503 and "Serving region" in r.text


def test_an_answer_that_breaks_off_is_a_failure(world, plan):  # noqa: F811
    sign_in(plan)
    plan.script = lambda n, results: [("break",)]
    assert turn(world, MID, [user("Go")])[-1][0] == "response.failed"
    assert world.post("chat/completions", {"model": MID, "messages": [{"role": "user", "content": "x"}]}).status_code >= 500


def test_no_token_is_ever_said(world, plan, caplog, capfd):  # noqa: F811
    """Not in a log, an error or an address, also when OpenAI's own words hold one."""
    from bizbuilder import vault
    from hcb_community import chatgpt, seams_agents
    caplog.set_level(logging.DEBUG)
    sign_in(plan)
    at, rt = next(iter(plan.good)), next(iter(plan.fresh))
    plan.script = lambda n, results: [("status", 403, {"detail": f"bad token {at}"})]
    r = world.post("responses", request(MID, [user("Go")]))
    assert at not in r.text and "[hidden]" in r.text
    age(expires_at=0)
    plan.fresh.clear()                                                   # (the refusal quotes the refresh token)
    r = world.post("responses", request(MID, [user("Go")]))
    said = caplog.text + "".join(capfd.readouterr()) + r.text + json.dumps(chatgpt.state())
    assert at not in said and rt not in said
    assert all(at not in s["path"] for s in plan.seen) and not any("access_token" in json.dumps(q) for q in plan.asked)
    seam = next(s for s in seams_agents.SEAMS if s.where == "vault.known_values")
    assert seam.problem() is None and {at, rt} <= set(seam.make(vault.known_values)())


# ---- the page

def test_the_models_page_shows_the_plan(world, plan, page):  # noqa: F811
    sign_in(plan)
    got = page("GET")
    p = got["providers"][0]
    assert p["plan"] is True and p["id"] == "chatgpt" and "chatgpt" not in [k["kind"] for k in got["presets"]]
    assert [m["model"] for m in page("POST", "/providers/chatgpt/discover")["models"]] == ["gpt-6.2-sol", "gpt-6-luna"]
    assert page("POST", "/test", {"id": MID})["id"] == MID
    # a plan has no key to add, no address to change, no price
    page("POST", "/providers", {"kind": "chatgpt", "key": "x"}, status=422)
    for patch in ({"key": "x"}, {"base_url": "https://evil.example/v1"}, {"daily_usd_limit": 5}):
        page("PATCH", "/providers/chatgpt", patch, status=422)
    page("PATCH", "/providers/chatgpt", {"label": "Mine"})
    # taken off the list: signed out as well
    page("DELETE", "/providers/chatgpt?force=1")
    assert len(plan.revoked) == 1 and page("GET")["providers"] == []


def test_signed_in_to_hyperc_the_robots_stay_where_they_are(world, plan):  # noqa: F811
    """HyperC's models stay the choice until the member takes the plan's."""
    from bizbuilder import db
    world.sign_in()
    sign_in(plan)
    assert not str(db.get_setting("exec_model", "") or "").startswith("own/")


def test_an_agent_cannot_connect_or_disconnect(world, plan):  # noqa: F811
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    from hcb_community import chatgpt
    app = FastAPI()
    app.include_router(chatgpt.router)
    with TestClient(app, base_url="http://127.0.0.1") as c:
        for path in ("signin", "signout", "cancel", "seen"):
            assert c.post(f"/api/community/chatgpt/{path}", json={}, headers={"X-HCB-Agent": "x"}).status_code == 403
        me = {"X-HCB-Client": "app"}
        url = c.post("/api/community/chatgpt/signin", json={}, headers=me).json()["url"]
        assert url.startswith(plan.url + "/api/accounts/authorize?")
        back = httpx.get(url, trust_env=False).headers["location"]
        r = c.get(back.split("127.0.0.1:")[1].partition("/")[2].join(["/", ""]))
        assert r.status_code == 200 and "ChatGPT is connected" in r.text and r.headers["referrer-policy"] == "no-referrer"
        assert c.post("/api/community/chatgpt/seen", headers=me).json()["notice"] is False


def test_only_this_computer_can_stand_in_for_openai(monkeypatch):
    from hcb_community import chatgpt
    for named in ("https://evil.example", "http://127.0.0.1.evil.example", "http://localhost:1", ""):
        monkeypatch.setenv("HCB_CHATGPT_AUTH_URL", named)
        assert chatgpt.auth() == "https://auth.openai.com"


def test_the_chat_and_the_bot_need_what_a_robot_needs(world):  # noqa: F811
    from test_models_support import FakeChat
    fake = FakeChat()
    mid = world.add(fake, "custom", context_window=32_000)
    for source, taken in (("supervisor", True), ("chat", False), ("bot.codex", False)):
        for model in (mid, "deepseek-flash"):
            r = world.post("responses", request(model, [user("Go")]), headers={"X-HCB-Source": source})
            assert (r.status_code == 200) == taken, (source, model, r.text)


# ---- the real Codex program

@pytest.mark.skipif(not CODEX, reason="needs the Codex CLI")
def test_codex_works_on_the_plan(world, plan, tmp_path):  # noqa: F811
    """As the app starts it for a robot: a command, a look at the result and an answer, through the router."""
    sign_in(plan)

    def think(n, results):
        seen = " ".join(results)
        if "written-42" in seen:
            return [("text", "All done.")]
        tools = [t["name"] for t in plan.tools if t["type"] == "function"]
        shell = "exec_command" if "exec_command" in tools else "shell_command"
        return [("think", "I write it."), ("call", shell, {"cmd" if shell == "exec_command" else "command": "echo written-42 > a; cat a"})]
    plan.script = think
    p, said = run_codex(MID, tmp_path / "w")
    assert p.returncode == 0 and not plan.refused, (p.stderr[-2000:], plan.refused)
    assert (tmp_path / "w/a").read_text() == "written-42\n" and "All done." in p.stdout
    assert "at." + next(iter(plan.good))[3:] not in p.stdout + p.stderr
