"""Providers as they are: refusals that are about one call only, signatures that must come back, answers that are none,
addresses without a chat service."""
from __future__ import annotations

import json

import pytest
from test_models_registry import page  # noqa: F401
from test_models_support import OWN_KEY, FakeChat, FakeMessages, need, serve, user, world  # noqa: F401
from test_models_wires import add, items_of, request, turn

LOOK = {"type": "message", "role": "user", "content": [
    {"type": "input_text", "text": "Look"}, {"type": "input_image", "image_url": "data:image/png;base64,iVBORw0KGgo="}]}


def quirks(mid):
    from hcb_community.models import registry
    return registry.find(mid).quirks


# ---- what a model refuses

def test_one_odd_error_teaches_nothing(world):  # noqa: F811
    """A server that names a part and refuses the call without it too was not speaking about that part."""
    odd = [("status", 400, {"error": {"message": "reasoning_effort: internal template error"}})]
    fake, mid = add(world, "vllm", FakeChat, {}, lambda n, r: odd if n < 2 else [("text", "ok")])
    assert world.post("responses", request(mid, [user("Go")])).status_code == 400
    assert quirks(mid) == set() and len(fake.seen) == 2
    turn(world, mid, [user("Go")])
    assert fake.seen[-1]["body"]["reasoning_effort"] == "high" and quirks(mid) == set()


def test_what_the_call_works_without_is_kept_and_asked_again_after_a_change(world, page):  # noqa: F811
    refuse = [("status", 400, {"error": {"message": "reasoning_effort is not supported by this model"}})]
    fake, mid = add(world, "vllm", FakeChat, {}, lambda n, r: refuse if "reasoning_effort" in fake.seen[-1]["body"] else
                    [("text", "ok")])
    pid = mid.split("/")[1]
    turn(world, mid, [user("Go")])
    turn(world, mid, [user("Go")])
    assert len(fake.seen) == 3 and quirks(mid)
    page("PATCH", f"/providers/{pid}", {"label": "Mine"})
    assert quirks(mid)
    page("PATCH", f"/providers/{pid}", {"key": OWN_KEY})
    assert quirks(mid) == set()
    turn(world, mid, [user("Go")])
    assert quirks(mid)
    page("POST", f"/providers/{pid}/models", {"model": "model-a", "context_window": 200_000})
    assert quirks(mid) == set()
    turn(world, mid, [user("Go")])
    fake.script = lambda n, r: [("text", "ok")]
    page("POST", "/test", {"id": mid})
    assert quirks(mid) == set()


@pytest.mark.parametrize("kind,cls", [("custom", FakeChat), ("anthropic", FakeMessages)])
@pytest.mark.parametrize("words,kept", [("image exceeds 5 MB maximum: 6123456 bytes > 5242880 bytes", False),
                                        ("Could not process image", False), ("Unsupported image format", False),
                                        ("At most 4 image(s) may be provided in one prompt", False),
                                        ("this model does not support image input", True)])
def test_one_bad_picture_does_not_make_a_model_blind(world, kind, cls, words, kept):  # noqa: F811
    fake, mid = add(world, kind, cls, {}, lambda n, r: [("status", 400, {"error": {"message": words}})] if n == 0 else
                    [("text", "ok")])
    turn(world, mid, [LOOK])
    assert "iVBORw0KGgo" not in fake.seen[1]["raw"].decode() and quirks(mid) == ({"no_images"} if kept else set())
    turn(world, mid, [LOOK])
    assert ("iVBORw0KGgo" in fake.seen[2]["raw"].decode()) == (not kept)


def test_a_404_teaches_nothing_but_about_pictures(world):  # noqa: F811
    gone = [("status", 404, {"error": {"message": "The model `qwen3-reasoning_effort` does not exist"}})]
    fake, mid = add(world, "vllm", FakeChat, {}, lambda n, r: gone)
    r = world.post("responses", request(mid, [user("Go")]))
    assert r.status_code == 400 and r.json()["error"]["code"] == "model_not_found" and len(fake.seen) == 1
    fake, mid = add(world, "openrouter", FakeChat, {"openrouter": True}, lambda n, r: [("status", 404, {"error": {
        "message": "No endpoints found that support image input"}})] if n == 0 else [("text", "ok")])
    turn(world, mid, [LOOK])
    assert quirks(mid) == {"no_images"}


# ---- Gemini

class Gemini(FakeChat):
    """Google's OpenAI-compatible address: the first call of an answer is signed, and must come back so."""

    def check(self, b, request):
        need(b["messages"][-1]["role"] in ("user", "tool"), "the last message must be from the user or a tool")
        for m in b["messages"]:
            for i, k in enumerate(m.get("tool_calls") or []):
                sig = ((k.get("extra_content") or {}).get("google") or {}).get("thought_signature")
                need(i or sig in self.modes["takes"], f"Function call is missing a thought_signature ({sig})")
        return []

    async def stream(self, b, steps):
        calls = [s for s in steps if s[0] == "call"]
        for i, s in enumerate(calls):
            extra = {"extra_content": {"google": {"thought_signature": "SIG-A"}}} if i == 0 else {}
            d = {"role": "assistant", "tool_calls": [{"index": i, "id": f"f-{i}", "type": "function", **extra,
                                                      "function": {"name": s[1], "arguments": json.dumps(s[2])}}]}
            yield "data: " + json.dumps({"choices": [{"index": 0, "delta": d, "finish_reason": None}]}) + "\n\n"
        for s in steps:
            if s[0] == "text":
                yield "data: " + json.dumps({"choices": [{"index": 0, "delta": {"content": s[1]}, "finish_reason": None}]}) + "\n\n"
        yield "data: " + json.dumps({"choices": [{"index": 0, "delta": {}, "finish_reason": "stop"}]}) + "\n\ndata: [DONE]\n\n"


def test_geminis_signature_comes_back(world):  # noqa: F811
    two = [("call", "exec_command", {"cmd": "ls"}), ("call", "exec_command", {"cmd": "pwd"})]
    fake, mid = add(world, "custom", Gemini, {"takes": {"SIG-A"}}, lambda n, r: two if n == 0 else [("text", "done")])
    made = items_of(turn(world, mid, [user("Go")]))
    calls = [i for i in made if i["type"] == "function_call"]
    history = [user("Go"), *made, *({"type": "function_call_output", "call_id": c["call_id"], "output": "x"} for c in calls)]
    assert turn(world, mid, history)[-1][0] == "response.completed" and not fake.refused
    # another provider does not get it: a strict one would refuse the field
    other, theirs = add(world, "vllm", FakeChat, {})
    turn(world, theirs, history)
    assert not other.refused, other.refused


def test_a_call_gemini_did_not_sign_gets_googles_own_word(world):  # noqa: F811
    from hcb_community.models import registry
    from hcb_community.models.wires import Call, chat
    history = [user("Go"), {"type": "function_call", "call_id": "c1", "name": "exec_command", "arguments": "{}"},
               {"type": "function_call_output", "call_id": "c1", "output": "x"}]

    def sent(url, model):
        mid = world.add(FakeChat(), "custom", model)
        t = registry.find(mid)
        t.provider["base_url"] = url
        return chat.build(Call(t, request(mid, history))).json["messages"][2]["tool_calls"][0].get("extra_content")
    google = "https://generativelanguage.googleapis.com/v1beta/openai"
    assert sent(google, "gemini-3-pro") == {"google": {"thought_signature": "skip_thought_signature_validator"}}
    assert sent(google, "gemini-2.5-pro") is None and sent("https://example.com/v1", "gemini-3-pro") is None


# ---- answers that are none

class Raw(FakeChat):
    async def stream(self, b, steps):
        yield self.modes["raw"]
        yield "data: [DONE]\n\n"


NONSENSE = ['data: {"choices": [null]}\n\n', 'data: {"choices": [{"delta": "text"}]}\n\n', 'data: {"choices": 7}\n\n',
            'data: {"choices": [{"delta": [1]}]}\n\n']


@pytest.mark.parametrize("raw", NONSENSE)
@pytest.mark.parametrize("path", ["responses", "chat/completions"])
def test_an_answer_that_is_none_is_a_providers_failure(world, raw, path):  # noqa: F811
    from bizbuilder import llm
    _, mid = add(world, "custom", Raw, {"raw": raw})
    r = world.post(path, {"model": mid, "input": "x", "messages": [{"role": "user", "content": "x"}]})
    assert r.status_code == 503 and "not a model's answer" in r.json()["error"]["message"], r.text
    assert llm.is_upstream_outage(r.status_code, r.text)


@pytest.mark.parametrize("stream", [True, False])
def test_half_a_character_breaks_nothing(world, stream):  # noqa: F811
    _, mid = add(world, "custom", Raw, {"raw": 'data: {"choices": [{"index": 0, "delta": {"content": "a\\ud83d"}, '
                                        '"finish_reason": "stop"}]}\n\n'})
    for path in ("responses", "chat/completions"):
        r = world.post(path, {"model": mid, "input": "x", "messages": [{"role": "user", "content": "x"}], "stream": stream})
        assert r.status_code == 200 and "a?" in r.text


def test_a_long_tool_name_stays_its_own(world):  # noqa: F811
    from hcb_community.models.wires import Names
    a, b = ("mcp__a_very_long_server_name_for_a_tool__and_its_even_longer_method_" + x for x in ("read", "write"))
    assert Names.sent(a) != Names.sent(b) and len(Names.sent(a)) <= 64 and Names.sent("short", "ns") == "ns__short"
    tools = [{"type": "function", "name": n, "parameters": {"type": "object", "properties": {}}} for n in (a, b)]
    fake, mid = add(world, "custom", FakeChat, {}, lambda n, r: [("call", fake.seen[-1]["body"]["tools"][1]["function"]["name"], {})])
    assert items_of(turn(world, mid, [user("Go")], tools=tools))[-1]["name"] == b


def test_a_history_that_ends_with_an_answer(world):  # noqa: F811
    fake, mid = add(world, "custom", FakeChat, {})
    cut = {"type": "message", "role": "assistant", "content": [{"type": "output_text", "text": "I was say"}]}
    turn(world, mid, [user("Go"), cut])                         # (the fake refuses one, as strict servers do)
    assert not fake.refused and fake.seen[0]["body"]["messages"][-1] == {"role": "user", "content": "Go on."}


# ---- what an error may show, and the address

def test_the_key_is_never_shown_whatever_it_looks_like(world):  # noqa: F811
    key = "tr.7Ab-plain.words"
    fake = FakeChat(lambda n, r: [("status", 401, {"error": {"message": f"Token {key} is not known"}})], key=False)
    mid = world.add(fake, "custom", key=key)
    r = world.post("responses", request(mid, [user("Go")]))
    assert key not in r.text and "Token [hidden] is not known" in r.json()["error"]["message"]


def test_an_address_without_a_chat_service(world, page):  # noqa: F811
    fake = FakeChat()
    fake.listing = lambda path: {"data": [{"id": "maker/large"}]}                       # (its list is at both addresses)
    port = world.stack.enter_context(serve(fake.app))
    p = page("POST", "/providers", {"kind": "custom", "label": "Mine", "base_url": f"http://127.0.0.1:{port}", "key": OWN_KEY})
    mid = page("POST", f"/providers/{p['id']}/models", {"model": "maker/large", "context_window": 200_000})["models"][0]["id"]
    got = page("POST", "/test", {"id": mid})
    said = [c["words"] for c in got["checks"]]
    assert said[0].startswith("This address has no chat service") and "/v1" in said[0]
    assert said[1:] == ["Not tried: the model could not be reached."] * 3
    assert page("GET")["providers"][0]["models"][0]["test"] is None                     # the address, not the model
    page("PATCH", f"/providers/{p['id']}", {"base_url": f"http://127.0.0.1:{port}/v1"})
    turn(world, mid, [user("Go")])


# ---- lists

def test_what_deepseek_and_llama_cpp_say_about_a_model():
    from hcb_community.models import discover
    got = discover._facts("deepseek", {
        "id": "deepseek-v4-pro", "name": "DeepSeek-V4-Pro", "context_window": 1_048_576, "max_output_tokens": 393_216,
        "input_modalities": ["text"], "effort": {"supported_levels": ["low", "high", "max"], "default_level": "high"}})
    assert (got["context_window"], got["max_output"], got["images"], got["efforts"]) == \
        (1_048_576, 393_216, False, ["low", "high", "max"])
    assert discover._facts("deepseek", {"id": "deepseek-flash"})["context_window"] is None
    assert discover._facts("custom", {"id": "tiny", "meta": {"n_ctx": 65_536, "n_ctx_train": 131_072}})["context_window"] == \
        65_536
