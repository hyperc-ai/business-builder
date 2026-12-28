"""The router itself: who may call it, HyperC's models untouched, the list, and callers who leave."""
from __future__ import annotations

import json
import threading
import time

import httpx
import pytest
from test_models_support import (OWN_KEY, P34, SHELL, FakeChat, FakeMessages, FakeResponses, events, serve, user,
                                 world)  # noqa: F401


def ids(world, bearer=None):  # noqa: F811
    r = httpx.get(f"{world.url}/models", headers={"Authorization": f"Bearer {bearer or world.bearer()}"}, trust_env=False)
    return r.status_code, [m["id"] for m in r.json().get("data", [])], r


# ---- who may call

def test_only_the_app_may_call(world):  # noqa: F811
    world.add(FakeChat(), "custom")
    for auth in (None, "Bearer wrong", f"Basic {world.token}", "Bearer"):
        h = {"Authorization": auth} if auth else {}
        assert httpx.get(f"{world.url}/models", headers=h, trust_env=False).status_code == 401
        r = httpx.post(f"{world.url}/responses", json={"model": "own/x/y"}, headers=h, trust_env=False)
        assert r.status_code == 401 and world.token not in r.text
    assert not world.hub.seen


def test_the_token_and_the_key_both_work_and_a_robot_keeps_its_own(world):  # noqa: F811
    fake = FakeChat()
    mid = world.add(fake, "custom")
    ask = {"model": mid, "input": "x", "stream": False}
    assert world.post("responses", ask).status_code == 200
    world.sign_in()
    assert world.post("responses", ask, bearer=P34).status_code == 200
    assert world.post("responses", ask, bearer=world.token).status_code == 200
    r = world.post("chat/completions", {"model": "deepseek-flash", "messages": []}, bearer=world.token)
    assert r.json()["id"] == "hub" and world.hub.seen[-1]["headers"]["authorization"] == f"Bearer {P34}"
    world.sign_out()                                 # a robot started before that runs on with the key it was given
    assert world.post("responses", ask, bearer=P34).status_code == 200


# ---- HyperC's models

def test_a_call_to_hyperc_is_copied_both_ways(world):  # noqa: F811
    """Byte for byte: odd spacing, unknown fields, mixed line ends, headers."""
    world.sign_in()
    raw = b'{ "model":"deepseek-flash",\n "stream" : true, "x_new":[1.0, 2],"messages":[{"role":"user","content":"\\u00e9 \xc3\xa9"}] }'
    h = {"Authorization": f"Bearer {P34}", "Content-Type": "application/json; charset=utf-8", "X-HCB-Install": "i-9",
         "X-HCB-Business": "b", "X-Codex-Window-Id": "w", "Accept": "text/event-stream", "User-Agent": "hyperc/1"}
    r = httpx.post(f"{world.url}/responses?a=1&b=%20", content=raw, headers=h, trust_env=False)
    got = world.hub.seen[-1]
    assert got["raw"] == raw and got["path"] == "llm/v1/responses" and got["query"] == "a=1&b=%20"
    for k, v in h.items():
        assert got["headers"][k.lower()] == v
    assert r.content == b"".join(world.hub.chunks)
    assert r.headers["content-type"] == "text/event-stream; charset=utf-8" and r.headers["x-hub-odd"] == "yes"
    r = world.post("chat/completions", {"model": "deepseek-flash", "messages": []})
    assert r.headers["x-bizhub-charge-usd"] == "0.0123"
    world.hub.mode = "refuse"
    r = world.post("chat/completions", {"model": "deepseek-flash", "messages": []})
    assert r.status_code == 401 and r.json() == {"error": {"code": "invalid_key"}}


def test_a_stream_from_hyperc_arrives_piece_by_piece(world):  # noqa: F811
    world.sign_in()
    world.hub.gap = 0.5
    at = []
    with httpx.stream("POST", f"{world.url}/responses", json={"model": "deepseek-flash", "stream": True},
                      headers={"Authorization": f"Bearer {P34}"}, trust_env=False) as r:
        for _ in r.iter_raw():
            at.append(time.monotonic())
    assert len(at) >= 3 and at[-1] - at[0] > 0.8


def test_hyperc_hears_when_the_caller_leaves(world):  # noqa: F811
    world.sign_in()
    world.hub.gap = 1.0
    world.hub.chunks = [b"data: 1\n\n"] * 30
    with httpx.stream("POST", f"{world.url}/responses", json={"model": "deepseek-flash", "stream": True},
                      headers={"Authorization": f"Bearer {P34}"}, trust_env=False) as r:
        next(r.iter_raw())
    end = time.monotonic() + 6
    while not world.hub.left and time.monotonic() < end:
        time.sleep(0.05)
    assert world.hub.left == 1


def test_hyperc_out_of_reach_is_an_outage(world, monkeypatch):  # noqa: F811
    from bizbuilder import config, llm
    world.sign_in()
    monkeypatch.setattr(config, "HUB_URL", "http://127.0.0.1:9/hub")
    r = world.post("chat/completions", {"model": "deepseek-flash", "messages": []})
    assert r.status_code == 502 and llm.is_upstream_outage(r.status_code, r.text)


# ---- the list

def test_own_models_come_after_hypercs(world):  # noqa: F811
    from bizbuilder import robot_models
    mid = world.add(FakeChat(), "custom", label="My server")
    world.sign_in()
    code, got, r = ids(world)
    assert (code, got) == (200, ["deepseek-flash", mid])
    assert r.json()["margin"] == 1.2 and r.json()["data"][0] == world.hub.models[0]
    es = robot_models.catalog(force=True)
    e = next(x for x in es if x["id"] == mid)
    assert e["usable"] and e["main_worker"] and e["small"] and e["label"] == "model-a (My server)"
    assert robot_models.default_model() == "deepseek-flash"
    assert robot_models.cost(mid, 10**6, 0, 10**6) == 0


def test_the_list_never_loses_hypercs_models(world):  # noqa: F811
    """The app reads a list without them as "HyperC removed this model" and moves every business."""
    mid = world.add(FakeChat(), "custom")
    world.sign_in()
    world.hub.mode = "down"
    code, _, r = ids(world)
    assert code == 503 and "HyperC failed to answer" in r.json()["error"]["message"]
    world.hub.mode = "ok"
    assert ids(world)[1] == ["deepseek-flash", mid]
    world.hub.mode = "down"
    assert ids(world)[:2] == (200, ["deepseek-flash", mid])
    from hcb_community import shared
    assert P34 not in (shared.base() / "hub_models.json").read_text()
    world.sign_in("p34-ANOTHER-KEY-0003")            # another account's list says nothing about this one
    assert ids(world)[0] == 503
    world.hub.mode = "refuse"
    code, _, r = ids(world)
    assert code == 401 and r.json() == {"error": {"code": "invalid_key"}}


def test_signed_out_there_are_only_own_models_and_one_is_the_default(world):  # noqa: F811
    from bizbuilder import account, llm, robot_models
    small = world.add(FakeChat(lambda n, r: [("text", "small says hi")]), "custom", "tiny", context_window=20_000)
    big = world.add(FakeChat(lambda n, r: [("text", "big says hi")]), "vllm", "big")
    assert account.llm_provider() == "hub"
    assert ids(world)[1] == [small, big] and not world.hub.seen
    robot_models.catalog(force=True)
    assert robot_models.default_model() == big and robot_models.install_model() == big
    assert not robot_models.is_offered(small) and robot_models.is_offered(small, "small")
    # a name the app's code calls by itself is the member's small model; another of HyperC's is not
    assert llm.chat([{"role": "user", "content": "hi"}], model="deepseek-flash")["choices"][0]["message"]["content"] == \
        "small says hi"
    r = world.post("responses", {"model": "gpt-6.2-sol", "input": "x"})
    assert r.status_code == 400 and "not signed in to HyperC" in r.json()["error"]["message"]
    r = world.post("responses", {"model": "own/gone/x", "input": "x"})
    assert r.status_code == 400 and "not on the Models page any more" in r.json()["error"]["message"]


# ---- callers who wait, and callers who leave

@pytest.mark.parametrize("cls,kind", [(FakeChat, "custom"), (FakeMessages, "anthropic"), (FakeResponses, "openai")])
def test_the_provider_stops_when_the_caller_leaves(world, cls, kind):  # noqa: F811
    fake = cls(lambda n, r: [("text", "a long answer"), ("wait", 60)] if cls is not FakeResponses else
               [("wait", 60), ("text", "late")])
    mid = world.add(fake, kind)
    for path, body in (("responses", {"input": "x"}), ("chat/completions", {"messages": [{"role": "user", "content": "x"}]})):
        for stream in (True, False):
            if cls is FakeResponses and not stream:
                continue                            # (its fake answers a whole request at once)
            before = fake.left
            with pytest.raises(httpx.TimeoutException):
                world_post = httpx.post(f"{world.url}/{path}", json={"model": mid, "stream": stream, **body},
                                        headers={"Authorization": f"Bearer {world.token}"}, trust_env=False, timeout=1.5)
                raise AssertionError(world_post.text)
            end = time.monotonic() + 6
            while fake.left == before and time.monotonic() < end:
                time.sleep(0.05)
            assert fake.left == before + 1, (path, stream)
    end = time.monotonic() + 3
    want = 2 if cls is FakeResponses else 4
    while len(world.ledger()) < want and time.monotonic() < end:
        time.sleep(0.05)
    rows = world.ledger()
    assert [r["outcome"] for r in rows] == ["stopped"] * want       # what was made by then is counted
    assert all(r["estimated"] and r["input"] > 0 for r in rows) or kind == "anthropic"


def test_a_slow_answer_is_kept_alive(world, monkeypatch):  # noqa: F811
    from hcb_community.models import router
    monkeypatch.setattr(router, "TICK_S", 0.05)
    fake = FakeChat(lambda n, r: [("wait", 6), ("text", "at last"), ("wait", 1), ("text", "!")])
    mid = world.add(fake, "custom")
    r = world.post("responses", {"model": mid, "input": "x", "stream": True})
    assert r.text.startswith(": keep-alive\n\nevent: response.created")
    assert r.text.count(": keep-alive") > 5
    evs = events(r.text)
    assert [k for k, _ in evs].count("response.in_progress") >= 2       # an event, for Codex's own clock
    assert evs[-1][0] == "response.completed"
    seq = [d["sequence_number"] for _, d in evs]
    assert seq == list(range(len(seq)))
    fake.script = lambda n, r: [("wait", 2), ("error", {"code": 400, "message": "bad thing"})]
    evs = events(world.post("responses", {"model": mid, "input": "x", "stream": True}).text)
    e = evs[-1][1]["response"]["error"]
    assert evs[-1][0] == "response.failed" and e["code"] == "invalid_prompt" and "bad thing" in e["message"]


def test_calls_wait_their_turn(world):  # noqa: F811
    fake = FakeChat(lambda n, r: [("wait", 0.4), ("text", "ok")])
    mid = world.add(fake, "custom", max_parallel=2)
    got = []

    def go():
        got.append(world.post("responses", {"model": mid, "input": "x", "stream": False}).status_code)
    ts = [threading.Thread(target=go) for _ in range(6)]
    began = time.monotonic()
    [t.start() for t in ts]
    [t.join() for t in ts]
    assert got == [200] * 6 and fake.most == 2 and time.monotonic() - began > 1.1


def test_the_daily_limit_holds(world):  # noqa: F811
    from bizbuilder import llm
    from hcb_community.models import registry
    fake = FakeChat()
    mid = world.add(fake, "custom", prices={"hit": 100, "miss": 1000, "out": 5000})
    pid = mid.split("/")[1]
    registry.edit_provider(pid, {"daily_usd_limit": 1.0})
    ask = {"model": mid, "input": "x", "stream": False}
    assert world.post("responses", ask).status_code == 200
    row = world.ledger()[0]
    assert row["usd"] == pytest.approx((400 * 1000 + 600 * 100 + 50 * 5000) / 1e6)
    assert world.post("responses", ask).status_code == 200              # 0.71 of 1.00 is used: one more fits
    r = world.post("responses", ask)
    assert r.status_code == 503 and "daily limit" in r.json()["error"]["message"]
    assert llm.is_upstream_outage(r.status_code, r.text) and not llm.is_budget_error(r.status_code, r.text)
    assert len(fake.seen) == 2
    registry.edit_provider(pid, {"daily_usd_limit": None})
    assert world.post("responses", ask).status_code == 200


def test_calls_side_by_side_do_not_run_past_the_limit(world):  # noqa: F811
    from hcb_community.models import registry
    fake = FakeChat(lambda n, r: [("wait", 0.5), ("text", "ok")])
    mid = world.add(fake, "custom", prices={"hit": 1000, "miss": 1000, "out": 1000})
    registry.edit_provider(mid.split("/")[1], {"daily_usd_limit": 2.5})
    got = []

    def go():
        got.append(world.post("responses", {"model": mid, "input": "x", "stream": False}).status_code)
    ts = [threading.Thread(target=go) for _ in range(4)]
    [t.start() for t in ts]
    [t.join() for t in ts]
    assert sorted(got) == [200, 200, 200, 503]


def test_nothing_of_hypercs_reaches_a_provider(world):  # noqa: F811
    """The fakes refuse the P34 key and X-HCB headers wherever they are; here every header is looked at too."""
    world.sign_in()
    for cls, kind in ((FakeChat, "custom"), (FakeMessages, "anthropic"), (FakeResponses, "openai")):
        fake = cls()
        mid = world.add(fake, kind)
        r = world.post("responses", {"model": mid, "input": "x", "stream": True, "tools": [SHELL], "thinking": {
            "type": "disabled"}, "client_metadata": {"a": "b"}, "user": "someone", "metadata": {"x": "y"}},
            headers={"X-Codex-Turn-Metadata": "{}", "X-HCB-Business": "b", "Cookie": "a=b", "Session-Id": "s"})
        assert events(r.text)[-1][0] == "response.completed", r.text
        assert set(fake.seen[0]["headers"]) <= {"host", "content-type", "content-length", "accept", "user-agent",
                                                "accept-encoding", "connection", "authorization", "x-api-key", "anthropic-version"}
        assert OWN_KEY in str(fake.seen[0]["headers"])
        assert not {"thinking", "client_metadata", "user", "metadata"} & set(fake.seen[0]["body"])


def test_a_provider_that_moves_does_not_get_the_key_sent_after_it(world):  # noqa: F811
    seen = []

    async def app(scope, receive, send):
        seen.append(scope["path"])
        port = scope["server"][1]
        await send({"type": "http.response.start", "status": 307, "headers": [
            (b"location", f"http://127.0.0.1:{port}/elsewhere".encode())]})
        await send({"type": "http.response.body", "body": b""})
    from hcb_community.models import registry
    with serve(app) as port:
        p = registry.add_provider("custom", "Moved", f"http://127.0.0.1:{port}/v1", OWN_KEY)
        mid = registry.add_model(p["id"], {"model": "m", "context_window": 100_000})["models"][0]["id"]
        r = world.post("responses", {"model": mid, "input": "x"})
    assert r.status_code == 400 and "another address" in r.json()["error"]["message"]
    assert seen == ["/v1/chat/completions"]


def test_lines_are_cut_where_the_format_says(world):  # noqa: F811
    """U+2028 and U+0085 inside a JSON string, \\r\\n, a character cut in two, a last event without its empty line."""
    text = "a\u2028b\u0085c é \U0001F680"
    payload = json.dumps({"choices": [{"index": 0, "delta": {"content": text}}]}, ensure_ascii=False)
    raw = (f"data: {payload}\r\n\r\ndata:{json.dumps({'choices': [{'index': 0, 'delta': {}, 'finish_reason': 'stop'}]})}"
           "\r\n\r\ndata: [DONE]").encode()

    async def app(scope, receive, send):
        await send({"type": "http.response.start", "status": 200, "headers": [(b"content-type", b"text/event-stream")]})
        for i in range(0, len(raw), 3):
            await send({"type": "http.response.body", "body": raw[i:i + 3], "more_body": True})
        await send({"type": "http.response.body", "body": b""})
    from hcb_community.models import registry
    with serve(app) as port:
        p = registry.add_provider("custom", "Raw", f"http://127.0.0.1:{port}/v1")
        mid = registry.add_model(p["id"], {"model": "m", "context_window": 100_000})["models"][0]["id"]
        d = world.post("responses", {"model": mid, "input": [user("x")]}).json()
    assert d["output"][0]["content"][0]["text"] == text
