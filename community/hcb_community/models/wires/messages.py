"""Anthropic's own Messages API, for the member's Claude models.

Native rather than through an OpenAI-shaped shim: prompt caching (a robot sends the same long beginning a hundred
times), and thinking blocks, which Claude needs back unchanged and in place. From the public documentation, API
version 2026-10-21:

* a thinking block is tied to everything that came before it. The same history must give the same bytes, so nothing
  here depends on the time, the turn or the model's mood; tools, system text and old messages are never reworded.
* the current models refuse a forced tool_choice, sampling parameters, a fixed thinking budget and an assistant
  message at the end.
* a tool call counts only when the answer stopped for it (stop_reason tool_use).
* total input = input_tokens + cache_creation_input_tokens + cache_read_input_tokens."""
from __future__ import annotations

import base64
import binascii
import collections
import json
import re
from typing import Any, AsyncIterator

import httpx

from ..ledger import Usage
from . import (NOT_AN_ANSWER, Call, Count, Names, ProviderError, Sent, Stop, Text, Thought, ThoughtDone, Tool, broken_off,
               choice, image_refused, must_call, new_id, num, pack, sse, stream_error, tokens, turns, unpack, weigh)

VERSION = "2026-10-21"
MAX_OUTPUT = 32_000             # when the provider did not say what the model can write
MOST_OUTPUT = 64_000            # a single turn of a robot never needs more, and a runaway one stops
HEADROOM = 8_000                # thinking counts as output: room for it before an in-app robot's short answer
CACHE = {"type": "ephemeral"}
EFFORTS = ("low", "medium", "high", "xhigh", "max")
DROP_BETA = "thinking-binding-controls-2026-08-01"
BOUND = "bound to a different conversation"
IMAGE_TYPES = ("image/jpeg", "image/png", "image/gif", "image/webp")

REFUSALS = (
    ("no_effort", "output_config", re.compile(r"effort", re.I)),
    ("no_thinking_field", "thinking", re.compile(r"thinking|adaptive", re.I)),
    ("no_eager", "tools", re.compile(r"eager_input_streaming", re.I)),
    ("no_cache_control", "cache_control", re.compile(r"cache_control", re.I)),
)

# conversations whose old thinking no longer fits what comes before it (Codex shortened the history): thinking that
# does not fit is dropped by the API from here on, instead of a refusal at every turn
_loose: "collections.OrderedDict[str, None]" = collections.OrderedDict()


def build(call: Call) -> Sent:
    t, body, quirks = call.target, call.body, call.target.quirks
    names, m = Names(body), t.model
    see = m.get("images") is not False and "no_images" not in quirks
    system, msgs, images = messages(body, see=see)
    if call.emulate:
        _user(msgs)["content"].append({"type": "text", "text": call.nudge or must_call(body)})
    if not msgs or msgs[-1]["role"] != "user":              # no prefill: an answer cannot be asked for after an answer
        msgs.append({"role": "user", "content": [{"type": "text", "text": "Go on."}]})
    cap, most = body.get("max_output_tokens"), min(m.get("max_output") or MAX_OUTPUT, MOST_OUTPUT)
    out: dict[str, Any] = {"model": m["model"], "stream": True, "messages": msgs,
                           "max_tokens": min(cap + (HEADROOM if body.get("hcb_headroom") else 0), most) if cap else most}
    if system:
        out["system"] = [{"type": "text", "text": system, "cache_control": CACHE}]
    if names.functions:
        eager = {} if "no_eager" in quirks else {"eager_input_streaming": True}
        out["tools"] = [{"name": f["name"], "description": f["description"], "input_schema": f["parameters"], **eager}
                        for f in names.functions]
        mode, _ = choice(body)
        if mode == "none":
            out["tool_choice"] = {"type": "none"}
        elif body.get("parallel_tool_calls") is False:
            out["tool_choice"] = {"type": "auto", "disable_parallel_tool_use": True}
    if len(msgs) > 1 or body.get("prompt_cache_key"):       # a conversation: the next turn reads what this one wrote
        if "no_cache_control" not in quirks:
            out["cache_control"] = CACHE
    headers = {"anthropic-version": VERSION, "x-api-key": t.key}
    loose = _talk(body) in _loose
    if (loose or m.get("adaptive")) and "no_thinking_field" not in quirks:
        out["thinking"] = {"type": "adaptive", "display": "summarized"}
        if loose:
            out["thinking"]["block_binding"] = {"prefix_mismatch_behavior": "drop_block"}
            headers["anthropic-beta"] = DROP_BETA
    effort = _effort((body.get("reasoning") or {}).get("effort"), m.get("efforts"))
    cfg: dict[str, Any] = {"effort": effort} if effort and "no_effort" not in quirks else {}
    fmt = (body.get("text") or {}).get("format") or {}
    if fmt.get("type") == "json_schema" and isinstance(fmt.get("schema"), dict):
        cfg["format"] = {"type": "json_schema", "schema": fmt["schema"]}
    if cfg:
        out["output_config"] = cfg
    return Sent(f"{t.provider['base_url']}/v1/messages", headers, out, names, images=images,
                note={"talk": _talk(body)})


def _effort(wanted: str | None, known: list[str] | None) -> str | None:
    """The model's level nearest to the one asked for; None when the model has none, or nothing was asked."""
    if not wanted or known == []:
        return None
    levels = [e for e in EFFORTS if e in (known or ("low", "medium", "high"))]
    at = EFFORTS.index(wanted) if wanted in EFFORTS else 0
    return min(levels, key=lambda e: (abs(EFFORTS.index(e) - at), -EFFORTS.index(e))) if levels else None


def _talk(body: dict) -> str:
    return str(body.get("prompt_cache_key") or "")


def _user(msgs: list[dict]) -> dict:
    if not msgs or msgs[-1]["role"] != "user":
        msgs.append({"role": "user", "content": []})
    return msgs[-1]


def _image(url: str) -> dict:
    """An image block, or a line of words for one the API does not take."""
    if url.startswith("https://"):
        return {"type": "image", "source": {"type": "url", "url": url}}
    got = re.match(r"data:([\w/+.-]+);base64,(.*)", url, re.S)
    if got and got.group(1) in IMAGE_TYPES:
        try:
            base64.b64decode(got.group(2)[:64], validate=False)
            return {"type": "image", "source": {"type": "base64", "media_type": got.group(1), "data": got.group(2)}}
        except (binascii.Error, ValueError):
            pass
    return {"type": "text", "text": "[an image in a format this model cannot read]"}


def messages(body: dict, *, see: bool) -> tuple[str, list[dict], bool]:
    """(system text, messages, whether an image is in them)."""
    system, out, images = "", [], False

    def blocks(ps: list[tuple[str, str]]) -> list[dict]:
        nonlocal images
        got = []
        for k, v in ps:
            if k == "text":
                got.append({"type": "text", "text": v})
            elif see:
                images = True
                got.append(_image(v))
            else:
                got.append({"type": "text", "text": "[an image this model cannot see]"})
        return [b for b in got if b["type"] != "text" or b["text"].strip()]       # empty text is refused

    for t in turns(body):
        if t["role"] == "system":
            system = t["text"]
        elif t["role"] == "user":
            got = blocks(t["parts"])
            if got:
                _user(out)["content"] += got                 # after the tool results of the turn, as the API asks
        else:
            content: list[dict] = []
            for k, v in t["pieces"]:
                if k == "thought":
                    b = unpack("messages", v)
                    if isinstance(b, dict) and b.get("type") in ("thinking", "redacted_thinking"):
                        content.append(b)
                elif k == "text":
                    if v.strip():
                        content.append({"type": "text", "text": v})
                else:
                    content.append({"type": "tool_use", "id": v["id"], "name": v["name"],
                                    "input": json.loads(v["arguments"])})
            while content and content[-1]["type"] in ("thinking", "redacted_thinking"):
                content.pop()                                # thinking alone, of a turn that was cut: refused
            if not content:
                continue
            if out and out[-1]["role"] == "assistant":
                _user(out)["content"].append({"type": "text", "text": "Go on."})
            out.append({"role": "assistant", "content": content})
            if t["results"]:
                out.append({"role": "user", "content": [
                    {"type": "tool_result", "tool_use_id": cid,
                     "content": blocks(ps) or [{"type": "text", "text": "(no output)"}]} for cid, ps in t["results"]]})
    if out and out[0]["role"] != "user":
        out.insert(0, {"role": "user", "content": [{"type": "text", "text": "Go on."}]})
    return system, out, images


def learn(sent: Sent, status: int, text: str, tried: set[str]) -> str | None:
    if status != 400:
        return None
    if BOUND in text and sent.note["talk"] not in _loose:
        _loose[sent.note["talk"]] = None
        while len(_loose) > 500:
            _loose.popitem(last=False)
        return "@loose"                                      # this conversation's, not the model's
    for quirk, name, words in REFUSALS:
        if quirk not in tried and name in sent.json and words.search(text) and BOUND not in text:
            return quirk
    quirk = image_refused(text) if sent.images else None
    return quirk if quirk not in tried else None


def _count(u: dict, have: Usage | None) -> Usage:
    """message_start's count with what message_delta says over it: its numbers are totals, not additions."""
    h = have or Usage()
    write = u.get("cache_creation_input_tokens")
    read_ = u.get("cache_read_input_tokens")
    fresh = u.get("input_tokens")
    write = h.cache_write if write is None else num(write)
    read_ = h.cached if read_ is None else num(read_)
    fresh = h.input - h.cached - h.cache_write if fresh is None else num(fresh)
    out = u.get("output_tokens")
    think = (u.get("output_tokens_details") or {}).get("thinking_tokens")
    return Usage(input=fresh + write + read_, cached=read_, cache_write=write,
                 output=h.output if out is None else num(out), reasoning=h.reasoning if think is None else num(think))


async def read(resp: httpx.Response, sent: Sent, target: Any) -> AsyncIterator[Any]:
    usage: Usage | None = None
    open_: dict[int, dict] = {}
    calls: list[Tool] = []
    stop: str | None = None
    detail: dict = {}
    ended, made = False, ""
    async for event, data in sse(resp):
        try:
            d = json.loads(data)
        except ValueError:
            raise broken_off(target, NOT_AN_ANSWER) from None
        kind = d.get("type") or event
        if kind == "error":
            e = d.get("error") or {}
            raise stream_error(target, e.get("type"), json.dumps(e, ensure_ascii=False))
        if kind == "message_start":
            u = (d.get("message") or {}).get("usage")
            if u:
                usage = _count(u, usage)
                yield Count(usage)                          # what a caller that leaves now has cost already
        elif kind == "content_block_start":
            b = dict(d.get("content_block") or {})
            open_[d.get("index", 0)] = {"block": b, "json": ""}
        elif kind == "content_block_delta":
            o, x = open_.get(d.get("index", 0)), d.get("delta") or {}
            if o is None:
                continue
            b = o["block"]
            if x.get("type") == "text_delta" and x.get("text"):
                made += x["text"]
                yield Text(x["text"])
            elif x.get("type") == "input_json_delta":
                o["json"] += x.get("partial_json") or ""
            elif x.get("type") == "thinking_delta":
                b["thinking"] = (b.get("thinking") or "") + (x.get("thinking") or "")
                if x.get("thinking"):
                    made += x["thinking"]
                    yield Thought(x["thinking"], summary=True)
            elif x.get("type") == "signature_delta":
                b["signature"] = (b.get("signature") or "") + (x.get("signature") or "")
        elif kind == "content_block_stop":
            o = open_.pop(d.get("index", 0), None)
            if o is None:
                continue
            b = o["block"]
            if b.get("type") in ("thinking", "redacted_thinking"):
                yield ThoughtDone(pack("messages", b))
            elif b.get("type") == "tool_use":
                raw = o["json"].strip() or json.dumps(b.get("input") or {}, ensure_ascii=False)
                made += raw
                calls.append(Tool(str(b.get("id") or new_id("toolu")), str(b.get("name") or ""), raw))
        elif kind == "message_delta":
            x = d.get("delta") or {}
            stop, detail = x.get("stop_reason") or stop, x.get("stop_details") or detail
            if d.get("usage"):
                usage = _count(d["usage"], usage)
                yield Count(usage)
        elif kind == "message_stop":
            ended = True
            break
    who, model = target.name, target.model["model"]
    if not ended or not stop:
        if usage is None:
            yield Count(Usage(input=weigh(sent.json["messages"]), output=tokens(made), estimated=True))
        raise broken_off(target)
    if stop == "refusal":
        why = str(detail.get("category") or "").replace("_", " ")
        raise ProviderError(400, "invalid_prompt", f"{model} declined this request{f' ({why})' if why else ''}. Asking "
                            "again the same way will not help: change the task, or choose another robot model.")
    if stop == "model_context_window_exceeded":
        raise ProviderError(400, "context_length_exceeded", f"The conversation is longer than {model} at {who} can "
                            "read.")
    if stop == "schema_enforcement_failed":
        raise ProviderError(503, "upstream_unavailable", f"{model} did not keep to the form it was given. The robot "
                            "tries again by itself.")
    if stop == "tool_use":
        for c in calls:
            yield c
    yield Stop("length" if stop == "max_tokens" else "stop")
