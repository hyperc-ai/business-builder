"""Chat Completions: OpenRouter, Ollama, LM Studio, vLLM and every server that calls itself OpenAI compatible.

Always streamed from the provider, whatever the caller asked for: one path to keep right, and a caller that leaves is
noticed. Thinking a provider sends beside its text (`reasoning_content`, `reasoning`, `reasoning_details`) goes back
to it with the next request, as those that send it ask for."""
from __future__ import annotations

import asyncio
import json
import re
import urllib.parse
from typing import Any, AsyncIterator

import httpx

from ..ledger import Usage
from . import (NOT_AN_ANSWER, TOO_LONG, Call, Count, Names, Sent, Stop, Text, Thought, ThoughtDone, Tool, broken_off,
               choice, image_refused, must_call, new_id, num, pack, sse, stream_error, tokens, turns, unpack, weigh)

AFTER_END_S = 20                # the token count comes after the last word; a server that never closes is not waited for
HEADROOM = 8_000                # what a thinking model may think before the short answer an in-app robot asked for

# what a server refuses -> the words its error has; engine.py keeps the name with the model and asks again without it
REFUSALS = (
    ("max_completion_tokens", "max_tokens", re.compile(r"max_completion_tokens")),
    ("no_stream_options", "stream_options", re.compile(r"stream_options|include_usage")),
    ("no_effort", "reasoning_effort", re.compile(r"reasoning|effort|does not support thinking|think", re.I)),
    ("no_effort", "reasoning", re.compile(r"reasoning|effort", re.I)),
    ("no_parallel", "parallel_tool_calls", re.compile(r"parallel", re.I)),
    ("no_forced_tools", "tool_choice", re.compile(r"tool[_ ]choice|tool-call-parser|enable-auto-tool", re.I)),
    ("no_temperature", "temperature", re.compile(r"temperature", re.I)),
    ("no_top_p", "top_p", re.compile(r"top_p", re.I)),
    ("no_cache_control", "cache_control", re.compile(r"cache_control", re.I)),
)
UNSIGNED = {"google": {"thought_signature": "skip_thought_signature_validator"}}      # Google's own word for a call without
OLD_GEMINI = re.compile(r"gemini-[12]\b")               # these sign no calls and ask for no signature
THINKING_REFUSED = re.compile(r"reasoning(?:_content|_details)?\b", re.I)


def build(call: Call) -> Sent:
    t, body, quirks = call.target, call.body, call.target.quirks
    names = Names(body)
    see = "no_images" not in quirks and t.model.get("images") is not False
    msgs, images = messages(body, see=see, replay="no_reasoning_back" not in quirks, by=t.pid)
    if (urllib.parse.urlsplit(t.provider["base_url"]).hostname or "").endswith(".googleapis.com") and \
            not OLD_GEMINI.search(t.model["model"]):
        for m in msgs:                                      # Gemini refuses a step whose first call has no signature
            if m.get("tool_calls"):
                m["tool_calls"][0].setdefault("extra_content", UNSIGNED)
    out: dict[str, Any] = {"model": t.model["model"], "messages": msgs, "stream": True}
    if "no_stream_options" not in quirks:
        out["stream_options"] = {"include_usage": True}
    note: dict[str, Any] = {}
    if names.functions:
        out["tools"] = [{"type": "function", "function": f} for f in names.functions]
        mode, name = choice(body)
        if mode == "required" and not call.emulate:
            out["tool_choice"] = {"type": "function", "function": {"name": name}} if name else "required"
        elif mode == "none" and t.kind.forced_tools and "no_forced_tools" not in quirks:
            out["tool_choice"] = "none"
        if body.get("parallel_tool_calls") is False and "no_parallel" not in quirks:
            out["parallel_tool_calls"] = False
    if call.emulate:
        _ask(msgs, call.nudge or must_call(body))
    elif msgs and msgs[-1]["role"] == "assistant":          # an answer that was cut: strict servers want a question last
        _ask(msgs, "Go on.")
    cap = body.get("max_output_tokens")
    if cap:
        if body.get("hcb_headroom") and "no_headroom" not in quirks:
            cap, note["headroom"] = cap + HEADROOM, True
        out["max_completion_tokens" if "max_completion_tokens" in quirks else "max_tokens"] = \
            min(cap, t.model.get("max_output") or cap)
    for k in ("temperature", "top_p"):
        if body.get(k) is not None and f"no_{k}" not in quirks:
            out[k] = body[k]
    effort = (body.get("reasoning") or {}).get("effort")
    if effort and t.kind.effort_field and "no_effort" not in quirks:
        if t.kind.effort_field == "nested":
            out["reasoning"] = {"effort": effort}
        else:
            out["reasoning_effort"] = {"max": "high", "xhigh": "high", "minimal": "low"}.get(effort, effort)
    fmt = (body.get("text") or {}).get("format") or {}
    if fmt.get("type") == "json_schema":
        out["response_format"] = {"type": "json_schema", "json_schema": {
            k: fmt[k] for k in ("name", "description", "schema", "strict") if fmt.get(k) is not None}}
    elif fmt.get("type") == "json_object":
        out["response_format"] = {"type": "json_object"}
    if t.kind.kind == "openrouter" and "anthropic/" in out["model"] and "no_cache_control" not in quirks:
        out["cache_control"] = {"type": "ephemeral"}        # Claude caches only when asked to
    headers = {"authorization": f"Bearer {t.key}"} if t.key else {}
    return Sent(f"{t.provider['base_url']}/chat/completions", headers, out, names, images=images, note=note)


def _ask(msgs: list[dict], line: str) -> None:
    """One more line for the model, after everything else: what came before stays as the provider cached it."""
    if msgs and msgs[-1]["role"] == "user":
        c = msgs[-1]["content"]
        msgs[-1] = {**msgs[-1], "content": f"{c}\n\n{line}" if isinstance(c, str) else [*c, {"type": "text", "text": line}]}
    else:
        msgs.append({"role": "user", "content": line})


def messages(body: dict, *, see: bool, replay: bool, by: str = "") -> tuple[list[dict], bool]:
    """(the chat messages, whether an image is in them). Images a tool gave go into a user message after the results:
    a `tool` message takes text only. `by`: the provider asked; what another one put on its calls is not sent to it."""
    out: list[dict] = []
    seen_images = False

    def content(ps: list[tuple[str, str]]) -> Any:
        nonlocal seen_images
        if not any(k == "image" for k, _ in ps):
            return "\n\n".join(v for _, v in ps)
        if not see:
            return "\n\n".join(v if k == "text" else "[an image this model cannot see]" for k, v in ps)
        seen_images = True
        return [{"type": "text", "text": v} if k == "text" else {"type": "image_url", "image_url": {"url": v}}
                for k, v in ps]

    for t in turns(body):
        if t["role"] == "system":
            out.append({"role": "system", "content": t["text"]})
        elif t["role"] == "user":
            if out and out[-1]["role"] == "user" and isinstance(out[-1]["content"], list):     # a tool's images
                out[-1]["content"] += [{"type": "text", "text": v} if k == "text" else
                                       {"type": "image_url", "image_url": {"url": v}} for k, v in t["parts"]
                                       if k == "text" or see]
            else:
                out.append({"role": "user", "content": content(t["parts"])})
        else:
            text = "\n\n".join(v for k, v in t["pieces"] if k == "text")
            calls = [v for k, v in t["pieces"] if k == "call"]
            if not text and not calls:
                continue
            m: dict[str, Any] = {"role": "assistant", "content": text or None}
            extra: dict[str, Any] = {}
            for blob in (v for k, v in t["pieces"] if k == "thought"):
                kept = unpack("chat", blob) or {}
                if kept.pop("by", None) == by:
                    extra |= kept.get("extra") or {}
                kept.pop("extra", None)
                for f, v in kept.items() if replay else ():
                    m[f] = m[f] + v if f in m else v
            if calls:
                m["tool_calls"] = [{"id": c["id"], "type": "function",
                                    "function": {"name": c["name"], "arguments": c["arguments"]},
                                    **({"extra_content": extra[c["was"]]} if c["was"] in extra else {})} for c in calls]
            out.append(m)
            pictures: list[tuple[str, str]] = []
            for cid, ps in t["results"]:
                texts = [v for k, v in ps if k == "text"]
                imgs = [v for k, v in ps if k == "image"]
                if imgs and not see:
                    texts.append("[an image this model cannot see]")
                elif imgs:
                    texts.append("[the image is in the next message]")
                    pictures += [("text", f"The image from the tool call {cid}:"), *(("image", v) for v in imgs)]
                out.append({"role": "tool", "tool_call_id": cid, "content": "\n".join(texts)})
            if pictures:
                out.append({"role": "user", "content": content(pictures)})
    return out, seen_images


def learn(sent: Sent, status: int, text: str, tried: set[str]) -> str | None:
    quirk = image_refused(text) if sent.images and status in (400, 404, 422, 500, 501) else None
    if quirk and quirk not in tried:
        return quirk
    if status not in (400, 422, 501):
        return None
    for quirk, name, words in REFUSALS:
        if quirk not in tried and name in sent.json and words.search(text) and \
                not (quirk == "max_completion_tokens" and "max_tokens" not in text):
            return quirk
    if sent.note.get("headroom") and TOO_LONG.search(text) and "no_headroom" not in tried:
        return "no_headroom"
    if THINKING_REFUSED.search(text) and "no_reasoning_back" not in tried and \
            any(k.startswith("reasoning") for m in sent.json["messages"] for k in m):
        return "no_reasoning_back"
    return None


def _usage(u: dict, target: Any) -> Usage:
    d = u.get("prompt_tokens_details") or {}
    return Usage(input=num(u.get("prompt_tokens")), cached=num(d.get("cached_tokens") or u.get("prompt_cache_hit_tokens")),
                 cache_write=num(d.get("cache_write_tokens")), output=num(u.get("completion_tokens")),
                 reasoning=num((u.get("completion_tokens_details") or {}).get("reasoning_tokens")),
                 usd=_charged(u) if target.kind.kind == "openrouter" else None)


def _charged(u: dict) -> float | None:
    """The dollars OpenRouter charged for the call; with a key of the member's own there (is_byok), also what the
    provider behind it charged."""
    paid = u.get("cost")
    if u.get("is_byok"):
        paid = (paid or 0) + ((u.get("cost_details") or {}).get("upstream_inference_cost") or 0)
    return float(paid) if isinstance(paid, (int, float)) and paid >= 0 else None


class _Calls:
    """Tool calls put together from their pieces. Servers differ: some leave out the index or the id, some send
    every parallel call as index 0, some send the arguments as an object. `extra`: what must go back with a call."""

    def __init__(self) -> None:
        self.all: list[dict] = []
        self.at: dict[Any, dict] = {}
        self.extra: dict[str, Any] = {}

    def feed(self, p: dict) -> None:
        f = p.get("function") or {}
        i, cid, name = p.get("index"), p.get("id"), f.get("name")
        c = self.at.get(i) if i is not None else self.all[-1] if self.all else None
        fresh = c is None or bool(cid and c["id"] and cid != c["id"] and name) or \
            (i is None and bool(name) and not cid and bool(c["arguments"]))
        if fresh:
            c = {"id": "", "name": "", "arguments": ""}
            self.all.append(c)
            self.at[i] = c
        c["id"] = c["id"] or str(cid or "")
        if name and not c["name"]:
            c["name"] = str(name)
        a = f.get("arguments")
        c["arguments"] += a if isinstance(a, str) else json.dumps(a, ensure_ascii=False) if a is not None else ""
        c["extra"] = p.get("extra_content") or c.get("extra")

    def done(self) -> list[Tool]:
        out, used = [], set()
        for c in self.all:
            if not c["name"]:
                continue
            cid = c["id"] if c["id"] and c["id"] not in used else new_id("call")
            used.add(cid)
            if c.get("extra"):
                self.extra[cid] = c["extra"]
            out.append(Tool(cid, c["name"], c["arguments"].strip() or "{}"))
        return out


def _merge(details: list[dict], new: Any) -> None:
    """Pieces of one reasoning detail (same index and type) become one; the order stays."""
    for d in new if isinstance(new, list) else []:
        if not isinstance(d, dict):
            continue
        last = details[-1] if details else None
        if last and d.get("type") == last.get("type") and d.get("index") == last.get("index") and \
                d.get("index") is not None:
            for k, v in d.items():
                last[k] = last[k] + v if k in ("text", "summary", "data") and isinstance(last.get(k), str) and \
                    isinstance(v, str) else v if v is not None else last.get(k)
        else:
            details.append(dict(d))


async def read(resp: httpx.Response, sent: Sent, target: Any) -> AsyncIterator[Any]:
    calls, usage = _Calls(), None
    details: list[dict] = []
    thought, field_name, thinking, text, finish, ended = "", "", False, "", None, False
    stream = sse(resp)

    def close_thought(extra: dict | None = None) -> ThoughtDone:
        keep: dict[str, Any] = {"reasoning_details": details} if details else {field_name: thought} if thought else {}
        if extra:
            keep |= {"extra": extra, "by": target.pid}
        return ThoughtDone(pack("chat", keep) if keep else None)

    while True:
        try:
            _, data = await (asyncio.wait_for(anext(stream), AFTER_END_S) if finish else anext(stream))
        except (StopAsyncIteration, TimeoutError):
            break
        except httpx.HTTPError:
            if finish:
                break
            raise
        if data.strip() == "[DONE]":
            ended = True
            break
        try:
            d = json.loads(data)
        except ValueError:
            raise broken_off(target, NOT_AN_ANSWER) from None
        if not isinstance(d, dict):
            continue
        if d.get("error"):
            e = d["error"] if isinstance(d["error"], dict) else {"message": str(d["error"])}
            raise stream_error(target, e.get("code") or e.get("type"), json.dumps(e, ensure_ascii=False))
        if isinstance(d.get("usage"), dict) and (d["usage"].get("prompt_tokens") or d["usage"].get("completion_tokens")):
            usage = _usage(d["usage"], target)                      # the last one holds: some send a running count
        for ch in (d.get("choices") or [])[:1]:
            delta = ch.get("delta") or ch.get("message") or {}
            for f in ("reasoning_content", "reasoning"):
                r = delta.get(f)
                if isinstance(r, str) and r:
                    field_name, thinking = field_name or f, True
                    if f == field_name:
                        thought += r
                        yield Thought(r)
            if delta.get("reasoning_details"):
                thinking = True
                _merge(details, delta["reasoning_details"])
            c = delta.get("content")
            if isinstance(c, list):
                c = "".join(str(p.get("text") or "") for p in c if isinstance(p, dict) and p.get("type") == "text")
            c = c or delta.get("refusal")
            if c:
                if thinking:
                    yield close_thought()
                    thought, details, thinking = "", [], False
                text += c
                yield Text(c)
            for p in delta.get("tool_calls") or []:
                if isinstance(p, dict):
                    calls.feed(p)
            finish = ch.get("finish_reason") or finish
    if not finish and not ended:
        raise broken_off(target)
    if finish in ("error", "aborted", "insufficient_system_resource"):
        raise broken_off(target)
    cut = finish in ("length", "max_tokens", "content_filter")
    made_calls = [] if cut else calls.done()
    if thinking or calls.extra:
        yield close_thought(calls.extra)
    for t in made_calls:
        yield t
    if usage is None:
        made = text + thought + "".join(c["arguments"] for c in calls.all)
        usage = Usage(input=weigh(sent.json["messages"]), output=tokens(made), estimated=True)
    yield Count(usage)
    yield Stop("content_filter" if finish == "content_filter" else "length" if cut else "stop")
