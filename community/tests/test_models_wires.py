"""Every wire, through the real router, against a strict fake of its provider: what is sent, what comes back, and what
is said when something goes wrong."""
from __future__ import annotations

import json

import pytest
from test_models_support import (OWN_KEY, PATCH, SHELL, FakeChat, FakeMessages, FakeResponses, events, user,
                                 world)  # noqa: F401

KINDS = [("custom", FakeChat, {}), ("openrouter", FakeChat, {"openrouter": True, "field": "reasoning_details"}),
         ("ollama", FakeChat, {"ollama": True, "field": "reasoning"}), ("vllm", FakeChat, {"thinking": True}),
         ("anthropic", FakeMessages, {}), ("openai", FakeResponses, {}), ("deepseek", FakeResponses, {"deepseek": True})]
IDS = [k for k, _, _ in KINDS]


def add(world, kind, cls, modes, script=None, **fields):  # noqa: F811
    fake = cls(script, **modes)
    if kind == "ollama":
        fake.modes["key"] = False
    model = "claude-test-1" if kind == "anthropic" else "model-a"
    facts = {"adaptive": True, "efforts": ["low", "medium", "high", "xhigh", "max"], "max_output": 128_000,
             "images": True} if kind == "anthropic" else {"images": True}
    return fake, world.add(fake, kind, model, None if kind == "ollama" else OWN_KEY, facts=facts, **fields)


def request(mid, items, **over):
    """A request as Codex 0.153 makes it."""
    return {"model": mid, "instructions": "You are a robot.", "input": [
        {"type": "message", "id": "msg_1", "role": "developer", "content": [{"type": "input_text", "text": "Work."}]}, *items],
        "tools": [SHELL, PATCH], "tool_choice": "auto", "parallel_tool_calls": True, "reasoning": {"effort": "high"},
        "store": False, "stream": True, "include": ["reasoning.encrypted_content"], "prompt_cache_key": "talk-1",
        "client_metadata": {"x-codex-turn-metadata": "secret of the app"}, **over}


def turn(world, mid, items, **over):  # noqa: F811
    r = world.post("responses", request(mid, items, **over))
    assert r.status_code == 200, r.text
    return events(r.text)


def items_of(evs):
    return [d["item"] for k, d in evs if k == "response.output_item.done"]


@pytest.mark.parametrize("kind,cls,modes", KINDS, ids=IDS)
def test_a_robot_works_over_several_turns(world, kind, cls, modes):  # noqa: F811
    """Two parallel commands, then a patch, then the end, the history growing as Codex grows it."""
    patch = "*** Begin Patch\n*** Add File: a.txt\n+“quoted” \u2028 line\n*** End Patch"

    def script(n, results):
        if n == 0:
            return [("think", "First look."), ("text", "I look around."),
                    ("call", "exec_command", {"cmd": "ls -la \"my dir\""}), ("call", "exec_command", {"cmd": "echo é\n"})]
        if n == 1:
            assert results == ["one", "two"]
            as_patch = patch if cls is FakeResponses else {"input": patch}
            return [("think", "Now the file."), ("call", "apply_patch", as_patch)]
        assert results[-1] == "Success"
        return [("think", "Done thinking."), ("text", "Finished.")]
    fake, mid = add(world, kind, cls, modes, script)
    history = [user("Make a.txt")]
    evs = turn(world, mid, history)
    assert not fake.refused
    assert evs[0][0] == "response.created" and evs[-1][0] == "response.completed"
    made = items_of(evs)
    assert [i["type"] for i in made if i["type"] != "reasoning"] == ["message", "function_call", "function_call"]
    calls = [i for i in made if i["type"] == "function_call"]
    assert [json.loads(c["arguments"])["cmd"] for c in calls] == ["ls -la \"my dir\"", "echo é\n"]
    assert calls[0]["call_id"] != calls[1]["call_id"]
    assert "".join(d["delta"] for k, d in evs if k == "response.output_text.delta") == "I look around."
    u = evs[-1][1]["response"]["usage"]
    assert (u["input_tokens"], u["input_tokens_details"]["cached_tokens"], u["output_tokens"]) == (1000, 600, 50)
    # (the results come back in the other order: they are matched by id)
    history += [*made, {"type": "function_call_output", "call_id": calls[1]["call_id"], "output": "two"},
                {"type": "function_call_output", "call_id": calls[0]["call_id"], "output": "one"}]
    if cls is FakeResponses:                        # passed on as they are: in the order Codex has them
        history[-2:] = history[:-3:-1]
    made = items_of(turn(world, mid, history))
    assert not fake.refused, fake.refused
    call = made[-1]
    assert call["type"] == "custom_tool_call" and call["name"] == "apply_patch" and call["input"] == patch
    history += [*made, {"type": "custom_tool_call_output", "call_id": call["call_id"], "output": "Success"}]
    evs = turn(world, mid, history)
    assert not fake.refused, fake.refused
    assert items_of(evs)[-1]["content"][0]["text"] == "Finished."
    assert evs[-1][1]["response"]["status"] == "completed"
    # what was sent once is sent again the same: the providers' caches and Claude's thinking depend on it
    field = "messages" if "messages" in fake.seen[0]["body"] else "input"

    def bare(b):
        return json.dumps([b.get("system"), b.get("instructions"), b.get("tools"), b[field]], sort_keys=True)
    first, last = bare(fake.seen[0]["body"]), bare(fake.seen[2]["body"])
    assert last.startswith(first[:-2])
    assert all("client_metadata" not in s["body"] for s in fake.seen)
    rows = world.ledger()
    assert len(rows) == 3 and all(r["outcome"] == "ok" and not r["estimated"] for r in rows)


@pytest.mark.parametrize("kind,cls,modes", KINDS, ids=IDS)
def test_the_supervisor_forces_a_tool_call(world, kind, cls, modes):  # noqa: F811
    """Chat Completions, not streamed, tool_choice required: native, or in words where the provider refuses it."""
    fake, mid = add(world, kind, cls, modes, lambda n, r: [("think", "hm"), ("call", "decide", {"choice": "yes"})])
    r = world.post("chat/completions", {
        "model": mid, "max_tokens": 1500, "tool_choice": "required", "messages": [
            {"role": "system", "content": "You decide."}, {"role": "user", "content": "Well?"}],
        "tools": [{"type": "function", "function": {"name": "decide", "description": "d", "parameters": {
            "type": "object", "properties": {"choice": {"type": "string"}}, "required": ["choice"]}}}]})
    assert r.status_code == 200, r.text
    assert not fake.refused
    m = r.json()["choices"][0]
    assert m["finish_reason"] == "tool_calls"
    assert m["message"]["tool_calls"][0]["function"] == {"name": "decide", "arguments": '{"choice": "yes"}'}
    assert r.json()["usage"]["prompt_tokens"] == 1000
    assert r.headers["x-bizhub-charge-usd"] == "0"
    sent = fake.seen[0]["body"]
    if kind in ("anthropic", "ollama"):
        assert "call of one of your tools" in json.dumps(sent["messages"][-1])
    else:
        assert sent["tool_choice"] == "required"


@pytest.mark.parametrize("kind,cls,modes", KINDS, ids=IDS)
def test_text_where_a_tool_call_was_asked_is_asked_once_more(world, kind, cls, modes):  # noqa: F811
    body = {"model": None, "tool_choice": {"type": "function", "function": {"name": "decide"}},
            "messages": [{"role": "user", "content": "Well?"}],
            "tools": [{"type": "function", "function": {"name": "decide", "parameters": {"type": "object"}}}]}
    fake, mid = add(world, kind, cls, modes, lambda n, r: [("text", "I would say yes.")] if n == 0 else
                    [("call", "decide", {})])
    r = world.post("chat/completions", {**body, "model": mid})
    assert r.status_code == 200 and r.json()["choices"][0]["message"]["tool_calls"], r.text
    assert len(fake.seen) == 2 and not fake.refused
    assert "`decide`" in json.dumps(fake.seen[1]["body"])
    fake.script = lambda n, r: [("text", "No.")]
    r = world.post("chat/completions", {**body, "model": mid})
    assert r.status_code == 400 and r.json()["error"]["code"] == "tool_call_missing"
    assert len(fake.seen) == 4
    assert [x["outcome"] for x in world.ledger()] == ["ok"] * 4         # every try was paid for


def test_a_server_that_refuses_forced_tools_is_learned_once(world):  # noqa: F811
    from hcb_community.models import registry
    fake, mid = add(world, "custom", FakeChat, {"forced": False}, lambda n, r: [("call", "exec_command", {"cmd": "x"})])
    for _ in range(2):
        assert items_of(turn(world, mid, [user("Go")], tool_choice="required"))[-1]["type"] == "function_call"
    assert len(fake.refused) == 1 and len(fake.seen) == 3
    assert registry.find(mid).quirks == {"no_forced_tools"}


def test_a_strict_server_gets_only_what_it_takes(world):  # noqa: F811
    from hcb_community.models import registry
    fake, mid = add(world, "vllm", FakeChat, {"plain": True})
    evs = turn(world, mid, [user("Hi")], temperature=0.2)
    assert evs[-1][0] == "response.completed"
    assert registry.find(mid).quirks == {"no_effort", "no_stream_options"}
    n = len(fake.seen)
    turn(world, mid, [user("Hi")])
    assert len(fake.seen) == n + 1
    u = evs[-1][1]["response"]["usage"]
    assert u["hcb_estimated"] is True and u["input_tokens"] > 0 and u["output_tokens"] == 2
    assert [r["estimated"] for r in world.ledger()] == [1, 1]


def test_no_count_is_estimated_and_marked(world):  # noqa: F811
    _, mid = add(world, "custom", FakeChat, {"no_usage": True}, lambda n, r: [("text", "x" * 400)])
    u = turn(world, mid, [user("y" * 4000)])[-1][1]["response"]["usage"]
    assert u["hcb_estimated"] and u["output_tokens"] == 100 and 1000 <= u["input_tokens"] <= 1100


def test_tool_calls_without_index_or_id(world):  # noqa: F811
    calls = [("call", "exec_command", {"cmd": "a"}), ("call", "exec_command", {"cmd": "b"})]
    fake, mid = add(world, "custom", FakeChat, {"odd": True}, lambda n, r: calls if not r else [("text", "ok")])
    history = [user("Go")]
    made = items_of(turn(world, mid, history))
    assert [json.loads(i["arguments"])["cmd"] for i in made] == ["a", "b"]
    assert len({i["call_id"] for i in made}) == 2 and all(i["call_id"] for i in made)
    history += [*made, *({"type": "function_call_output", "call_id": i["call_id"], "output": "r"} for i in made)]
    turn(world, mid, history)
    assert not fake.refused


@pytest.mark.parametrize("kind,cls,modes", KINDS[:5], ids=IDS[:5])
def test_a_broken_history_is_mended(world, kind, cls, modes):  # noqa: F811
    """A robot stopped in the middle leaves a call without a result; a shortened history a result without its call; two
    calls may carry one id; arguments may not be JSON; other thinking is not this model's."""
    fake, mid = add(world, kind, cls, modes)
    call = {"type": "function_call", "call_id": "same", "name": "exec_command", "arguments": "{\"cmd\": \"ls\"}"}
    evs = turn(world, mid, [
        {"type": "function_call_output", "call_id": "gone", "output": "an old result"},
        {"type": "reasoning", "summary": [], "encrypted_content": "sealed by somebody else"},
        call, {"type": "function_call_output", "call_id": "same", "output": ""},
        {**call, "arguments": "not json"}, {"type": "function_call_output", "call_id": "same", "output": "r2"},
        {**call, "call_id": "never answered"}, user("Go on")])
    assert evs[-1][0] == "response.completed" and not fake.refused, fake.refused
    sent = json.dumps(fake.seen[0]["body"]["messages"], ensure_ascii=False)
    assert "an old result" in sent and "stopped before it had a result" in sent and "sealed by somebody" not in sent


@pytest.mark.parametrize("kind,cls,modes", KINDS[:5], ids=IDS[:5])
def test_images_of_the_user_and_of_a_tool(world, kind, cls, modes):  # noqa: F811
    png = "data:image/png;base64,iVBORw0KGgo="
    fake, mid = add(world, kind, cls, modes)
    items = [{"type": "message", "role": "user", "content": [{"type": "input_text", "text": "See"},
                                                             {"type": "input_image", "image_url": png}]},
             {"type": "function_call", "call_id": "c1", "name": "exec_command", "arguments": "{}"},
             {"type": "function_call_output", "call_id": "c1", "output": [
                 {"type": "input_text", "text": "the page"}, {"type": "input_image", "image_url": png, "detail": "high"}]}]
    turn(world, mid, items)
    assert not fake.refused, fake.refused
    sent = json.dumps(fake.seen[0]["body"]["messages"])
    assert sent.count("iVBORw0KGgo=") == 2 and "the page" in sent


def test_a_model_that_sees_no_images_gets_words(world):  # noqa: F811
    from hcb_community.models import registry
    fake, mid = add(world, "custom", FakeChat, {"blind": True})
    items = [{"type": "message", "role": "user", "content": [{"type": "input_text", "text": "See"}, {
        "type": "input_image", "image_url": "data:image/png;base64,iVBORw0KGgo="}]}]
    assert turn(world, mid, items)[-1][0] == "response.completed"
    assert "an image this model cannot see" in json.dumps(fake.seen[-1]["body"])
    assert "no_images" in registry.find(mid).quirks
    from bizbuilder import robot_models
    world.sign_in()
    robot_models.catalog(force=True)
    assert not robot_models.sees_images(mid)


def test_think_tags_stay_text(world):  # noqa: F811
    _, mid = add(world, "custom", FakeChat, {}, lambda n, r: [("text", "<think>I think.</think>Yes.")])
    evs = turn(world, mid, [user("?")])
    assert items_of(evs)[0]["content"][0]["text"] == "<think>I think.</think>Yes."


@pytest.mark.parametrize("kind,cls,modes,end", [
    ("custom", FakeChat, {}, "length"), ("anthropic", FakeMessages, {}, "max_tokens"),
    ("openai", FakeResponses, {}, "max_output_tokens")])
def test_an_answer_that_was_cut_is_incomplete(world, kind, cls, modes, end):  # noqa: F811
    """And a tool call that was cut with it is not run."""
    steps = [("text", "I was about to"), ("finish", end)] + \
        ([("call", "exec_command", "{\"cmd\": \"rm -r")] if cls is not FakeResponses else [])
    fake, mid = add(world, kind, cls, modes, lambda n, r: steps)
    evs = turn(world, mid, [user("Go")], max_output_tokens=100)
    kind_, last = evs[-1]
    assert kind_ == "response.incomplete"
    assert last["response"]["incomplete_details"] == {"reason": "max_output_tokens"}
    assert [i["type"] for i in items_of(evs)] == ["message"]
    r = world.post("chat/completions", {"model": mid, "max_tokens": 5, "messages": [{"role": "user", "content": "x"}]})
    assert r.json()["choices"][0]["finish_reason"] == "length"


ERRORS = [("custom", FakeChat, ("error", {"code": 502, "message": "Provider returned error"})),
          ("custom", FakeChat, ("break",)),
          ("anthropic", FakeMessages, ("error", {"type": "overloaded_error", "message": "Overloaded"})),
          ("anthropic", FakeMessages, ("break",)),
          ("openai", FakeResponses, ("break",)),
          ("openai", FakeResponses, ("error", {"code": "server_error", "message": "Sorry"}))]


@pytest.mark.parametrize("kind,cls,step", ERRORS)
def test_an_error_in_the_middle_of_a_stream(world, kind, cls, step):  # noqa: F811
    _, mid = add(world, kind, cls, {}, lambda n, r: [("text", "One moment"), step])
    evs = turn(world, mid, [user("Go")])
    assert evs[-1][0] == "response.failed"
    e = evs[-1][1]["response"]["error"]
    assert e["code"].startswith("upstream_") and e["message"].startswith(e["code"])
    from bizbuilder import llm
    assert llm.is_upstream_outage(0, e["message"]) and not llm.is_budget_error(0, e["message"])
    if step == ("break",) and cls is FakeResponses:
        return                                      # (a whole answer has no middle)
    r = world.post("responses", {"model": mid, "input": "x", "stream": False})
    assert r.status_code == 503 and r.json()["error"]["code"] == e["code"]


STATUSES = [
    (401, {"error": {"message": "Incorrect API key provided: sk-abcdef123456"}}, 503, "upstream_unavailable", "key"),
    (402, {"error": {"message": "Insufficient Balance"}}, 503, "upstream_unavailable", "credit"),
    (403, {"error": {"message": "no access"}}, 503, "upstream_unavailable", "key"),
    (429, {"error": {"message": "slow down"}}, 503, "upstream_busy", "limiting"),
    (429, {"error": {"code": "insufficient_quota", "message": "You exceeded your current quota"}}, 503,
     "upstream_unavailable", "credit"),
    (400, {"error": {"message": "Your credit balance is too low to access the API"}}, 503, "upstream_unavailable", "credit"),
    (404, {"error": {"message": "The model does not exist"}}, 400, "model_not_found", "no model"),
    (400, {"error": {"message": "This model's maximum context length is 8192 tokens"}}, 400, "context_length_exceeded",
     "longer"),
    (400, {"error": {"message": "bad thing"}}, 400, "invalid_request", "bad thing"),
    (500, {"error": {"message": "oops"}}, 503, "upstream_unavailable", "oops"),
    (529, {"error": {"message": "Overloaded"}}, 503, "upstream_busy", "overloaded"),
    (302, {}, 400, "invalid_request", "another address")]


@pytest.mark.parametrize("cls,kind", [(FakeChat, "custom"), (FakeMessages, "anthropic"), (FakeResponses, "openai")])
def test_what_a_refusal_is_called(world, cls, kind, monkeypatch):  # noqa: F811
    """The app must never read a provider's trouble as the state of the member's HyperC wallet."""
    from bizbuilder import llm
    from hcb_community.models import engine
    monkeypatch.setattr(engine, "SHORT_S", 0)       # (test_models_waits.py: a busy provider is waited for)
    fake, mid = add(world, kind, cls, {})
    for status, body, want, code, words in STATUSES:
        fake.script = lambda n, r, s=status, b=body: [("status", s, b)]
        r = world.post("chat/completions", {"model": mid, "messages": [{"role": "user", "content": "x"}]})
        e = r.json()["error"]
        assert (r.status_code, e["code"]) == (want, code), (status, r.text)
        assert words in e["message"] and "sk-abcdef" not in r.text, e
        assert not llm.is_budget_error(r.status_code, r.text) and not llm.is_plan_error(r.status_code, r.text)
        assert not llm.is_paced(r.status_code, r.text)
        assert llm.is_upstream_outage(r.status_code, r.text) == (want == 503), r.text
    r = world.post("responses", {"model": mid, "input": "x", "stream": True})
    assert r.status_code == 400
    fake.script = lambda n, r: [("status", 400, {"error": {"message": "prompt is too long: 300000 tokens"}})]
    evs = turn(world, mid, [user("x")])             # Codex shortens a conversation when the stream says it is too long
    assert evs[-1][0] == "response.failed" and evs[-1][1]["response"]["error"]["code"] == "context_length_exceeded"
    assert world.ledger() == []                     # nothing was answered, nothing is billed


def test_claude_gets_its_thinking_and_its_cache_marks(world):  # noqa: F811
    fake, mid = add(world, "anthropic", FakeMessages, {}, lambda n, r: [
        ("think", ""), ("text", "Looking."), ("think", "again"), ("call", "exec_command", {"cmd": "ls"})]
        if not r else [("text", "ok")])
    history = [user("Go")]
    made = items_of(turn(world, mid, history))
    assert [i["type"] for i in made] == ["reasoning", "message", "reasoning", "function_call"]
    assert made[2]["summary"] == [{"type": "summary_text", "text": "again"}]
    call = made[-1]["call_id"]
    history += [*made, {"type": "function_call_output", "call_id": call, "output": "files"}, user("And now?")]
    turn(world, mid, history)
    b = fake.seen[1]["body"]
    assert not fake.refused, fake.refused
    assert [c["type"] for c in b["messages"][1]["content"]] == ["thinking", "text", "thinking", "tool_use"]
    assert b["messages"][1]["content"][0]["thinking"] == ""
    assert [c["type"] for c in b["messages"][2]["content"]] == ["tool_result", "text"]
    assert b["system"][-1]["cache_control"] == {"type": "ephemeral"} and b["cache_control"] == {"type": "ephemeral"}
    assert b["system"][0]["text"] == "You are a robot.\n\nWork."
    assert b["thinking"] == {"type": "adaptive", "display": "summarized"} and b["output_config"] == {"effort": "high"}
    assert b["max_tokens"] == 64_000 and all(t["eager_input_streaming"] for t in b["tools"])
    row = world.ledger()[0]
    assert (row["input"], row["cached"], row["cache_write"], row["output"]) == (1000, 600, 300, 50)


def test_claude_goes_on_after_the_history_was_shortened(world):  # noqa: F811
    """Codex writes a summary over old turns: thinking that followed them no longer fits, and is left out."""
    fake, mid = add(world, "anthropic", FakeMessages, {}, lambda n, r: [
        ("think", "deep"), ("call", "exec_command", {"cmd": "ls"})])
    made = items_of(turn(world, mid, [user("The first task")]))
    out = {"type": "function_call_output", "call_id": made[-1]["call_id"], "output": "files"}
    evs = turn(world, mid, [user("A summary instead"), *made, out])
    assert evs[-1][0] == "response.completed"
    assert len(fake.refused) == 1 and "bound to a different conversation" in fake.refused[0]
    assert fake.seen[-1]["body"]["thinking"]["block_binding"] == {"prefix_mismatch_behavior": "drop_block"}
    turn(world, mid, [user("A summary instead"), *made, out])
    assert len(fake.refused) == 1                   # remembered for this conversation
    from hcb_community.models import registry
    assert registry.find(mid).quirks == set()       # and not held against the model


def test_an_older_claude_loses_what_it_does_not_take(world):  # noqa: F811
    from hcb_community.models import registry
    fake = FakeMessages(old=True)
    mid = world.add(fake, "anthropic", "claude-test-1")
    evs = turn(world, mid, [user("Hi")])
    assert evs[-1][0] == "response.completed", fake.refused
    assert registry.find(mid).quirks == {"no_effort"}


@pytest.mark.parametrize("why,code,status", [("refusal", "invalid_prompt", 400), ("schema_enforcement_failed",
                                             "upstream_unavailable", 503),
                                             ("model_context_window_exceeded", "context_length_exceeded", 400)])
def test_claude_stops_for_another_reason(world, why, code, status):  # noqa: F811
    _, mid = add(world, "anthropic", FakeMessages, {}, lambda n, r: [
        ("text", "I"), ("call", "exec_command", {"cmd": "ls"}), ("finish", why, {"stop_details": {"category": "cyber"}})])
    evs = turn(world, mid, [user("Go")])
    assert evs[-1][0] == "response.failed" and evs[-1][1]["response"]["error"]["code"] == code
    assert not [i for i in items_of(evs) if i["type"] == "function_call"]
    r = world.post("responses", {"model": mid, "input": "x"})
    assert (r.status_code, r.json()["error"]["code"]) == (status, code)


def test_openai_without_freeform_tools_or_thinking(world):  # noqa: F811
    from hcb_community.models import registry
    fake, mid = add(world, "openai", FakeResponses, {"no_custom": True, "no_reasoning": True}, lambda n, r: [
        ("call", "apply_patch", {"input": "*** Begin"})] if not r else [("text", "ok")])
    made = items_of(turn(world, mid, [user("Go")]))
    assert made[0]["type"] == "custom_tool_call" and made[0]["input"] == "*** Begin"
    assert registry.find(mid).quirks == {"no_custom_tools", "no_effort", "no_encrypted"}
    evs = turn(world, mid, [user("Go"), *made, {"type": "custom_tool_call_output", "call_id": made[0]["call_id"],
                                               "output": "Success"}])
    assert evs[-1][0] == "response.completed" and len(fake.refused) == 3
    assert evs[-1][1]["response"]["output"][0]["content"][0]["text"] == "ok"


def test_responses_whole_and_chat_streamed(world):  # noqa: F811
    """The two shapes the app uses less: a whole Responses object, and Chat Completions as a stream."""
    for kind, cls, modes in KINDS:
        _, mid = add(world, kind, cls, modes, lambda n, r: [("think", "t"), ("text", "Two words"),
                                                           ("call", "exec_command", {"cmd": "ls"})])
        d = world.post("responses", {"model": mid, "input": "x", "tools": [SHELL], "stream": False}).json()
        assert d["object"] == "response" and d["status"] == "completed", d
        assert [i["type"] for i in d["output"] if i["type"] != "reasoning"] == ["message", "function_call"]
        assert d["usage"]["input_tokens"] == 1000
        r = world.post("chat/completions", {"model": mid, "stream": True, "stream_options": {"include_usage": True},
                                            "messages": [{"role": "user", "content": "x"}], "tools": [
                                                {"type": "function", "function": {k: SHELL[k] for k in ("name", "parameters")}}]})
        assert r.text.endswith("data: [DONE]\n\n")
        chunks = [d for _, d in events(r.text)]
        deltas = [c["choices"][0]["delta"] for c in chunks if c["choices"]]
        assert "".join(x.get("content") or "" for x in deltas) == "Two words"
        assert deltas[0]["role"] == "assistant"
        assert [c["choices"][0]["finish_reason"] for c in chunks if c["choices"]][-1] == "tool_calls"
        assert chunks[-1]["usage"]["completion_tokens"] == 50


def test_a_search_the_provider_cannot_make_is_refused(world):  # noqa: F811
    """The app's web search asks for DeepSeek's own search tool: an answer without it would be made up."""
    body = {"input": "q", "tools": [{"type": "deepseek_web_search"}], "stream": False}
    fake, mid = add(world, "custom", FakeChat, {})
    r = world.post("responses", {**body, "model": mid})
    assert r.status_code == 400 and "cannot search the web" in r.json()["error"]["message"] and not fake.seen
    fake, mid = add(world, "deepseek", FakeResponses, {"deepseek": True})
    assert world.post("responses", {**body, "model": mid}).status_code == 200
    assert fake.seen[0]["body"]["tools"] == [{"type": "deepseek_web_search"}]


def test_a_namespace_of_tools_goes_there_and_back(world):  # noqa: F811
    space = {"type": "namespace", "name": "mail", "tools": [{"type": "function", "name": "send.now", "parameters": {}}]}
    for kind, cls in (("custom", FakeChat), ("anthropic", FakeMessages)):
        fake, mid = add(world, kind, cls, {}, lambda n, r: [("call", "mail__send_now", {"to": "x"})] if not r else
                        [("text", "ok")])
        made = items_of(turn(world, mid, [user("Go")], tools=[space]))[-1]
        assert (made["name"], made["namespace"]) == ("send.now", "mail")
        turn(world, mid, [user("Go"), made, {"type": "function_call_output", "call_id": made["call_id"], "output": "1"}],
             tools=[space])
        assert not fake.refused, fake.refused
