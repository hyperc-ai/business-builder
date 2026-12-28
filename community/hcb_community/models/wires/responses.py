"""Providers that speak Responses themselves: OpenAI, with a key or with the member's ChatGPT plan, and DeepSeek. The app's
request is almost theirs already.

Left out on the way: what is the hub's own (`thinking`, `client_metadata`, any field not in the public API) and what
the provider refuses. The answer is passed on event by event as it came; only its errors are read and said again in
the router's words."""
from __future__ import annotations

import json
import re
from typing import Any, AsyncIterator

import httpx

from ..ledger import Usage
from . import (BLOB, NOT_AN_ANSWER, TOO_LONG, Call, Count, Names, ProviderError, Raw, Sent, Stop, broken_off, choice,
               items, must_call, num, sse, stream_error, tokens, weigh)

OPENAI_FIELDS = ("instructions", "tools", "tool_choice", "parallel_tool_calls", "reasoning", "text", "include",
                 "prompt_cache_key", "max_output_tokens", "temperature", "top_p", "truncation", "service_tier",
                 "max_tool_calls", "top_logprobs")
DEEPSEEK_FIELDS = ("instructions", "tools", "tool_choice", "reasoning", "text", "max_output_tokens", "temperature",
                   "top_p", "top_logprobs")
DEEPSEEK_EFFORT = {"minimal": "low", "medium": "high", "xhigh": "high"}
PLAN_FIELDS = ("instructions", "tool_choice", "parallel_tool_calls", "reasoning", "text", "include", "prompt_cache_key")
HOSTED = {"openai": {"web_search"}, "chatgpt": {"web_search"}, "deepseek": {"web_search", "deepseek_web_search", "deepseek_read_url"}}
HEADROOM = 8_000

# sealed thinking that cannot be opened: it was made for another account
SEALED = re.compile(r"invalid_encrypted_content|encrypted[_ ]content.{0,200}(?:verif|decrypt)", re.I)
REFUSALS = (
    ("no_effort", "reasoning", re.compile(r"reasoning[._](?:effort|summary)|'reasoning' is not supported|"
                                        r"not support reasoning", re.I)),
    ("no_encrypted", "include", re.compile(r"encrypted[_ ]content|include", re.I)),
    ("no_custom_tools", "tools", re.compile(r"custom tool|tools\[\d+\]\.type|'custom'", re.I)),
    ("no_temperature", "temperature", re.compile(r"temperature", re.I)),
    ("no_top_p", "top_p", re.compile(r"top_p", re.I)),
    ("no_parallel", "parallel_tool_calls", re.compile(r"parallel_tool_calls", re.I)),
    ("no_forced_tools", "tool_choice", re.compile(r"tool_choice", re.I)),
)


def build(call: Call) -> Sent:
    t, body, quirks = call.target, call.body, call.target.quirks
    kind, names = t.kind.kind, Names(body)
    openai, plan = kind in ("openai", "chatgpt"), kind == "chatgpt"
    out: dict[str, Any] = {"model": t.model["model"], "stream": call.stream or plan}      # (a plan answers as a stream only)
    for f in PLAN_FIELDS if plan else OPENAI_FIELDS if openai else DEEPSEEK_FIELDS:
        if body.get(f) is not None:
            out[f] = body[f]
    plain = "no_custom_tools" in quirks
    out["input"] = [x for i in items(body) if (x := _item(i, kind, plain)) is not None]
    if "no_sealed" in quirks:
        out["input"] = [i for i in out["input"] if i["type"] != "reasoning"]
    if plan:
        _plan(out, body)
    if "tools" in out and not plan:
        out["tools"] = [x for x in out["tools"] if isinstance(x, dict) and
                        (x.get("type") in ("function", "custom", "namespace") or x.get("type") in HOSTED[kind])]
        if plain:
            out["tools"] = [{"type": "function", "strict": False, **f} for f in names.functions]
        if not out["tools"]:
            for f in ("tools", "tool_choice", "parallel_tool_calls"):
                out.pop(f, None)
    if call.emulate:
        out.pop("tool_choice", None)
        out["input"].append({"type": "message", "role": "user",
                             "content": [{"type": "input_text", "text": call.nudge or must_call(body)}]})
    effort = (out.get("reasoning") or {}).get("effort")
    if openai:
        out["store"] = False                    # the conversation stays the member's: nothing kept at the provider
        if effort in ("max",):
            out["reasoning"] = {**out["reasoning"], "effort": "high"}
    elif effort:
        out["reasoning"] = {"effort": DEEPSEEK_EFFORT.get(effort, effort)}
    if kind == "deepseek" and (body.get("hcb_light") or choice(body)[0] == "required" and "tool_choice" in out):
        out["reasoning"] = {"effort": "none"}   # DeepSeek forces a tool only while it does not think
    if out.get("max_output_tokens"):
        cap = out["max_output_tokens"] + (HEADROOM if body.get("hcb_headroom") and "no_effort" not in quirks else 0)
        out["max_output_tokens"] = max(16, min(cap, t.model.get("max_output") or cap))
    for quirk, f in (("no_effort", "reasoning"), ("no_encrypted", "include"), ("no_temperature", "temperature"),
                     ("no_top_p", "top_p"), ("no_parallel", "parallel_tool_calls")):
        if quirk in quirks:
            out.pop(f, None)
    return Sent(f"{t.provider['base_url']}/responses", {"authorization": f"Bearer {t.key}"}, out, names,
                stream=out["stream"], note={"plain": plain and not plan})


def _plan(out: dict, body: dict) -> None:
    """What a ChatGPT plan takes otherwise than OpenAI's API with a key: no item of the role "system", and the tools the
    app runs itself in an `additional_tools` item before everything else, not in `tools`."""
    mine, hosted = [], []
    for t in body.get("tools") or []:
        if isinstance(t, dict):
            (mine if t.get("type") in ("function", "custom", "namespace") else hosted).append(t)
    out["input"] = [{**i, "role": "developer"} if i["type"] == "message" and i.get("role") == "system" else i for i in out["input"]]
    if mine:
        out["input"].insert(0, {"type": "additional_tools", "role": "developer", "tools": mine})
    hosted = [t for t in hosted if t.get("type") in HOSTED["chatgpt"]]
    if hosted:
        out["tools"] = hosted
    if not mine and not hosted and not any(i["type"] == "additional_tools" for i in out["input"]):
        for f in ("tool_choice", "parallel_tool_calls"):
            out.pop(f, None)


def _item(i: dict, kind: str, plain: bool) -> dict | None:
    """One item of the history as this provider takes it; None: left out."""
    t = i["type"]
    if t == "reasoning":
        blob = i.get("encrypted_content")
        if isinstance(blob, str) and blob.startswith(BLOB):
            return None                                     # another provider's thinking
        if kind in ("openai", "chatgpt"):                   # nothing is stored there: only a sealed one means anything
            return {k: v for k, v in i.items() if k != "content" or v} if blob else None
        return {k: v for k, v in i.items() if k != "encrypted_content"} if i.get("content") else None
    if plain and t == "custom_tool_call":
        return {"type": "function_call", "call_id": i.get("call_id"), "name": i.get("name"),
                "arguments": json.dumps({"input": str(i.get("input") or "")}, ensure_ascii=False)}
    if plain and t == "custom_tool_call_output":
        return {**{k: v for k, v in i.items() if k != "id"}, "type": "function_call_output"}
    return i


def learn(sent: Sent, status: int, text: str, tried: set[str]) -> str | None:
    if status not in (400, 422):
        return None
    if TOO_LONG.search(text):
        return None
    if "@no_sealed" not in tried and SEALED.search(text) and any(i["type"] == "reasoning" for i in sent.json["input"]):
        return "@no_sealed"                           # (this conversation's, not the model's: never kept)
    for quirk, name, words in REFUSALS:
        if quirk not in tried and name in sent.json and words.search(text):
            if quirk == "no_custom_tools" and not any(t.get("type") == "custom" for t in sent.json["tools"]):
                continue
            return quirk
    return None


def usage_of(u: dict | None) -> Usage | None:
    if not isinstance(u, dict) or not (u.get("input_tokens") or u.get("output_tokens")):
        return None
    d = u.get("input_tokens_details") or {}
    return Usage(input=num(u.get("input_tokens")), cached=num(d.get("cached_tokens")),
                 cache_write=num(d.get("cache_write_tokens")), output=num(u.get("output_tokens")),
                 reasoning=num((u.get("output_tokens_details") or {}).get("reasoning_tokens")))


async def read(resp: httpx.Response, sent: Sent, target: Any) -> AsyncIterator[Any]:
    """Raw events; for a whole answer one Raw "response". A Count follows the last one."""
    if not sent.stream:
        try:
            d = json.loads(await resp.aread())
        except ValueError:
            raise broken_off(target, NOT_AN_ANSWER) from None
        if d.get("status") == "failed" or d.get("error"):
            raise _failed(target, d)
        if sent.note["plain"]:
            d["output"] = [_back(i, sent.names) for i in d.get("output") or []]
        yield Raw("response", d)
        yield Count(usage_of(d.get("usage")) or _guess(sent, json.dumps(d.get("output"), ensure_ascii=False)))
        yield _stop(d)
        return
    made, items_ = "", []
    async for event, data in sse(resp):
        if data.strip() == "[DONE]":
            continue
        try:
            d = json.loads(data)
        except ValueError:
            raise broken_off(target, NOT_AN_ANSWER) from None
        kind = d.get("type") or event
        if kind == "error":
            e = d.get("error") if isinstance(d.get("error"), dict) else d
            if said := _of_plan(target, e):
                raise said
            raise stream_error(target, e.get("code") or e.get("type"), json.dumps(e, ensure_ascii=False))
        if kind == "response.failed":
            raise _failed(target, d.get("response") or {})
        if isinstance(d.get("delta"), str):
            made += d["delta"]
        if kind == "response.output_item.done" and isinstance(d.get("item"), dict):
            items_.append(d["item"])
        if sent.note["plain"]:
            if kind.startswith("response.function_call_arguments"):
                continue
            if isinstance(d.get("item"), dict):
                d["item"] = _back(d["item"], sent.names)
            if isinstance(d.get("response"), dict) and d["response"].get("output"):
                d["response"]["output"] = [_back(i, sent.names) for i in d["response"]["output"]]
            data = json.dumps(d, ensure_ascii=False)
        if kind in ("response.completed", "response.incomplete"):
            r = d.get("response") or {}
            if items_ and not r.get("output") and target.kind.plan:      # (the items came one by one only)
                d["response"] = r = {**r, "output": items_}
                data = json.dumps(d, ensure_ascii=False)
            yield Count(usage_of(r.get("usage")) or _guess(sent, made))
            yield _stop(r)                              # before the event itself: Codex hangs up the moment it has it
            yield Raw(kind, d, data)
            return
        yield Raw(kind, d, data)
    yield Count(_guess(sent, made))
    raise broken_off(target)


def _guess(sent: Sent, made: str) -> Usage:
    return Usage(input=weigh(sent.json["input"]), output=tokens(made), estimated=True)


def _back(i: dict, names: Names) -> dict:
    """A call of a tool that was sent as a plain function, as the freeform call Codex asked for."""
    if i.get("type") != "function_call":
        return i
    from . import Tool
    made = names.item(Tool(i.get("call_id") or "", i.get("name") or "", i.get("arguments") or ""))
    return {**made, "id": made["id"] if made["type"] == "custom_tool_call" else i.get("id"),
            "status": i.get("status") or "completed"}


def _stop(r: dict) -> Stop:
    if r.get("status") != "incomplete":
        return Stop()
    why = (r.get("incomplete_details") or {}).get("reason")
    return Stop("content_filter" if why == "content_filter" else "length")


def _of_plan(target: Any, e: dict) -> Exception | None:
    """An error only a plan has: it may come after the answer began."""
    if not target.kind.plan:
        return None
    from ... import chatgpt
    return chatgpt.refusal(0, json.dumps({"error": e}, ensure_ascii=False))


def _failed(target: Any, r: dict) -> ProviderError:
    e = r.get("error") if isinstance(r.get("error"), dict) else {"message": str(r.get("error") or "")}
    code = e.get("code") or e.get("type")
    if said := _of_plan(target, e):
        return said
    if code == "invalid_prompt":
        return ProviderError(400, "invalid_prompt", f"{target.name} declined this request. Asking again the same way will "
                             "not help: change the task, or choose another robot model.")
    return stream_error(target, code, json.dumps(e, ensure_ascii=False))


