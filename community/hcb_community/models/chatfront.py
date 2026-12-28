"""A Chat Completions request as the Responses request the engine takes. The app's in-app robots speak Chat; the
member's provider may not."""
from __future__ import annotations

import json
from typing import Any

from .wires import ProviderError


def to_responses(b: dict) -> dict:
    """The app's numbers for an answer's length were chosen for models that do not think first. `hcb_headroom` tells
    the wire to add room for the thinking, and the effort is the lowest: these are short questions. `hcb_light`: nobody
    asked for an effort, so a provider that can answer without thinking does."""
    out: dict[str, Any] = {"model": b.get("model"), "input": _input(b.get("messages")), "stream": bool(b.get("stream"))}
    for f in ("temperature", "top_p", "parallel_tool_calls", "prompt_cache_key"):
        if b.get(f) is not None:
            out[f] = b[f]
    cap = b.get("max_completion_tokens") or b.get("max_tokens")
    if isinstance(cap, int) and not isinstance(cap, bool) and cap > 0:
        out["max_output_tokens"], out["hcb_headroom"] = cap, True
    effort = b.get("reasoning_effort") or (b.get("reasoning") or {}).get("effort")
    out["reasoning"], out["hcb_light"] = {"effort": effort or "low"}, not effort
    tools = [_tool(t) for t in b.get("tools") or [] if isinstance(t, dict)]
    if tools:
        out["tools"] = tools
        c = b.get("tool_choice")
        if isinstance(c, dict):
            f = c.get("function") or {}
            c = {"type": "function", "name": f.get("name")} if f.get("name") else "auto"
        if c:
            out["tool_choice"] = c
    fmt = b.get("response_format") or {}
    if fmt.get("type") == "json_schema":
        out["text"] = {"format": {"type": "json_schema", **(fmt.get("json_schema") or {})}}
    elif fmt.get("type") == "json_object":
        out["text"] = {"format": {"type": "json_object"}}
    return out


def _tool(t: dict) -> dict:
    f = t.get("function") if isinstance(t.get("function"), dict) else None
    return {"type": "function", "strict": False, **{k: f[k] for k in ("name", "description", "parameters") if k in f}} \
        if f else t


def _input(messages: Any) -> list[dict]:
    if not isinstance(messages, list) or not messages:
        raise ProviderError(400, "invalid_request", "The request has no messages.")
    out: list[dict] = []
    for m in messages:
        if not isinstance(m, dict):
            continue
        role = m.get("role")
        if role == "tool":
            out.append({"type": "function_call_output", "call_id": m.get("tool_call_id"), "output": _content(m, "user")})
            continue
        if role == "assistant" and m.get("content") or role != "assistant":
            out.append({"type": "message", "role": role or "user", "content": _content(m, role)})
        for c in m.get("tool_calls") or []:
            f = c.get("function") or {}
            a = f.get("arguments")
            out.append({"type": "function_call", "call_id": c.get("id"), "name": f.get("name"),
                        "arguments": a if isinstance(a, str) else json.dumps(a or {}, ensure_ascii=False)})
    return out


def _content(m: dict, role: str | None) -> Any:
    c = m.get("content")
    if not isinstance(c, list):
        return "" if c is None else str(c)
    out = []
    for p in c:
        if isinstance(p, dict) and p.get("type") == "image_url":
            u = p.get("image_url")
            out.append({"type": "input_image", "image_url": u.get("url") if isinstance(u, dict) else u})
        elif isinstance(p, dict) and p.get("type") == "text":
            out.append({"type": "output_text" if role == "assistant" else "input_text", "text": p.get("text") or ""})
    return out
