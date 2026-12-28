"""“Test this model”: four real calls and one measurement, each through the same code a robot's call takes.

  answer   a plain question (the in-app robots write short texts)
  tool     a tool call that must happen, with a value from a list (how the supervisor decides)
  stream   a streamed tool loop of two steps, the way Codex works: call, result, answer that uses the result
  context  how long a conversation the model holds, as the server says where it says so

A check that failed because the provider could not be reached or refused the key says nothing about the model: such a
result is shown and not kept, so a bad minute at a provider never takes a model away from a running business."""
from __future__ import annotations

import json
import time
from typing import Any

from . import chatfront, discover, engine, registry, render
from .registry import Target
from .wires import NO_CHAT, ProviderError

CODE = "cobalt-417"             # what the second step can only know from the first one's result
DECIDE = {"type": "function", "function": {
    "name": "decide", "description": "Say what happens with the order.",
    "parameters": {"type": "object", "properties": {"choice": {"type": "string", "enum": ["ship", "wait"]},
                                                    "why": {"type": "string"}}, "required": ["choice", "why"]}}}
READ_NOTE = {"type": "function", "name": "read_note", "strict": False, "description": "Reads the note with this name and "
             "returns its text.", "parameters": {"type": "object", "properties": {"name": {"type": "string"}},
                                                 "required": ["name"], "additionalProperties": False}}
PATIENCE_S = 20                 # somebody looks at the page: a busy provider is not waited for long


async def _run(t: Target, body: dict, out: Any, stream: bool) -> int:
    """The answer into `out`; how many events came."""
    n = 0
    async for sent, d in engine.run(t, body, stream=stream, patience=PATIENCE_S):
        n += len(out.feed(sent, d))
    out.end()
    return n


async def _chat(t: Target, **body: Any) -> dict:
    out = render.Chat(t.model["id"])
    await _run(t, chatfront.to_responses({"model": t.model["id"], **body}), out, False)
    return out.whole()["choices"][0]["message"]


async def _answer(t: Target) -> tuple[bool, str]:
    m = await _chat(t, max_tokens=400, messages=[
        {"role": "system", "content": "You answer in one short sentence."},
        {"role": "user", "content": "Which is larger, 17 or 71? Answer with the number."}])
    text = (m.get("content") or "").strip()
    if not text:
        return False, "The model answered with nothing. Choose another model, or check it in the provider's own app."
    return True, "It answers questions." if "71" in text else \
        f"It answers, but said “{text[:80]}” to a simple question. It may be too small for this work."


async def _tool(t: Target) -> tuple[bool, str]:
    m = await _chat(t, max_tokens=800, tools=[DECIDE], tool_choice="required", messages=[
        {"role": "system", "content": "You are the supervisor of a small shop. Decide by calling the tool."},
        {"role": "user", "content": "Order 12 is paid and in stock. Ship it or wait?"}])
    calls = m.get("tool_calls") or []
    if not calls:
        return False, "It wrote text where it had to call a tool. The robots work through tools: choose a model that is " \
                      "good at tool calling."
    try:
        args = json.loads(calls[0]["function"]["arguments"])
        good = calls[0]["function"]["name"] == "decide" and args.get("choice") in ("ship", "wait")
    except (ValueError, AttributeError):
        good = False
    return (True, "It calls a tool when it is told to.") if good else \
        (False, "It called the tool with values the tool does not take. Choose a model that is better at tool calling.")


async def _stream(t: Target) -> tuple[bool, str]:
    ask = [{"type": "message", "role": "user", "content": [{"type": "input_text", "text":
            "Read the note named “gate” with the tool, then tell me the code word in it."}]}]
    body = {"model": t.model["id"], "stream": True, "store": False, "include": ["reasoning.encrypted_content"],
            "instructions": "You are a careful assistant. Use your tools for anything you do not know.",
            "tools": [READ_NOTE], "tool_choice": "auto", "parallel_tool_calls": True, "reasoning": {"effort": "low"},
            "prompt_cache_key": f"probe-{time.time_ns()}"}
    out = render.Responses(t.model["id"])
    await _run(t, {**body, "input": ask}, out, True)
    made = out.whole().get("output") or []
    calls = [i for i in made if i.get("type") == "function_call" and i.get("name") == "read_note"]
    if not calls:
        return False, "Asked to read a note with a tool, it answered without calling the tool. A robot could not work " \
                      "with it."
    results = [{"type": "function_call_output", "call_id": c["call_id"], "output": f"The code word is {CODE}."}
               for c in calls]
    out = render.Responses(t.model["id"])
    await _run(t, {**body, "input": [*ask, *made, *results]}, out, True)
    text = json.dumps(out.whole().get("output"), ensure_ascii=False)
    if CODE not in text:
        return False, "It called the tool but did not use what the tool returned. A robot would lose its way with it."
    return True, "It works step by step with tools, as a robot does."


async def _context(t: Target) -> tuple[bool, str]:
    said = t.model.get("context_window")
    real = await discover.ollama_context(t.provider, t.model["model"]) if t.kind.kind == "ollama" else \
        await discover.lmstudio_context(t.provider, t.model["model"]) if t.kind.kind == "lmstudio" else None
    if real and real != said:
        registry.note(t.model["id"], context_window=real)
    return registry.length(t.kind.kind, real or said)


CHECKS = (("answer", _answer), ("tool", _tool), ("stream", _stream), ("context", _context))


async def test(mid: str) -> dict:
    """{id, ok, checks, roles} (DESIGN.md, section 7); kept with the model when it says something about the model."""
    checks, lost = [], False
    registry.note(mid, quirks=[])                   # what it refused once is asked for again
    for key, check in CHECKS:
        t = registry.find(mid)                      # again each time: a check may have learned something
        if t is None:
            raise registry.Invalid("This model is not in your list any more. Reload the page.", 404)
        if lost:
            checks.append({"key": key, "ok": False, "words": "Not tried: the model could not be reached.", "ms": 0})
            continue
        began = time.monotonic()
        try:
            ok, words = await check(t)
        except ProviderError as e:
            ok, words, lost = False, e.words, e.status >= 500 or e.code == NO_CHAT
        checks.append({"key": key, "ok": ok, "words": words, "ms": int((time.monotonic() - began) * 1000)})
    result = {"at": time.time(), "ok": all(c["ok"] for c in checks), "checks": checks}
    m = {**(registry.find(mid) or t).model, "test": result}
    if not lost:
        registry.note(mid, test=result)
    steps = registry.longer((registry.find(mid) or t).provider, m)
    checks = [{**c, "steps": steps} if c["key"] == "context" and not lost else c for c in checks]
    return {"id": mid, "ok": result["ok"], "reached": not lost, "checks": checks, "roles": {r: registry.fits(m, r) for r in registry.NEEDS}}
