"""What the test_models_* files share: a scratch home, the real gateway and router on a real socket, and one strict fake
provider per wire. The fakes refuse what the real providers refuse (unknown fields, unpaired tool results, a forced
tool_choice, thinking that was changed) and answer from a script. No tests in this file."""
from __future__ import annotations

import contextlib
import hashlib
import json
import os
import pathlib
import sys
import tempfile
import threading
import time
import uuid

if "bizbuilder.config" not in sys.modules:              # conftest.py may have done it already
    _tmp = tempfile.mkdtemp(prefix="hcb-models-")
    os.environ.setdefault("HCB_HOME", f"{_tmp}/home")
    os.environ.setdefault("HCB_WORKDIR", f"{_tmp}/work")
    os.environ.setdefault("HCB_EDITION", "community")
_HERE = pathlib.Path(__file__).resolve()
for _p in (_HERE.parents[1], _HERE.parents[2]):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))

import httpx  # noqa: E402
import pytest  # noqa: E402
import uvicorn  # noqa: E402
from fastapi import FastAPI, Request  # noqa: E402
from fastapi.responses import JSONResponse, StreamingResponse  # noqa: E402

P34 = "p34-FAKE-KEY-FOR-TESTS-0001"
OWN_KEY = "own-FAKE-KEY-FOR-TESTS-0002"


def _config():
    from bizbuilder import config
    assert ".hyperc-business" not in str(config.HOME), "a test must never use the member's own home"
    return config


# ---------------------------------------------------------------------------------------------------------------------
# servers
# ---------------------------------------------------------------------------------------------------------------------

@contextlib.contextmanager
def serve(app, port: int = 0):
    """`app` on 127.0.0.1; gives the port."""
    server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=port, log_level="error", lifespan="off",
                                           timeout_graceful_shutdown=1))
    t = threading.Thread(target=server.run, daemon=True)
    t.start()
    end = time.monotonic() + 15
    while not server.started and time.monotonic() < end:
        time.sleep(0.01)
    try:
        yield server.servers[0].sockets[0].getsockname()[1]
    finally:
        server.should_exit = True
        t.join(5)


class Refuse(Exception):
    def __init__(self, status: int, message: str, code: str = "invalid_request_error"):
        super().__init__(message)
        self.status, self.message, self.code = status, message, code


def need(ok, message: str, status: int = 400) -> None:
    if not ok:
        raise Refuse(status, message)


def only(d: dict, allowed: set, where: str) -> None:
    extra = set(d) - allowed
    need(not extra, f"{where}: Extra inputs are not permitted: {', '.join(sorted(extra))}")


class Fake:
    """A provider. `script(n, results)` says what the model does: n is the number of requests before this one, results
    the texts of the tool results after the last user text. It returns a list of steps:

      ("think", text) ("text", text) ("call", name, arguments)     arguments: a dict, or the raw text to send
      ("status", code, body[, headers])  an HTTP error              ("error", body)   an error inside the stream
      ("break",)                   the connection ends early        ("wait", seconds)
      ("finish", reason)           another end than the usual       ("usage", None | dict)"""

    wire = ""

    def __init__(self, script=None, **modes):
        self.script = script or (lambda n, results: [("text", "Hello.")])
        self.modes = modes
        self.seen: list[dict] = []                  # {path, headers, body, raw}
        self.refused: list[str] = []
        self.left = 0                               # streams whose caller went away
        self.running = self.most = 0
        self.app = FastAPI()
        self.app.add_api_route("/{path:path}", self.handle, methods=["GET", "POST"])

    def key_of(self, request: Request) -> str:
        return (request.headers.get("authorization") or "").removeprefix("Bearer ")

    def listing(self, path: str):
        return {"object": "list", "data": [{"id": "model-a", "object": "model"}]}

    def refuse(self, e: Refuse) -> JSONResponse:
        return JSONResponse({"error": {"message": e.message, "type": e.code, "code": e.code}}, e.status)

    async def handle(self, path: str, request: Request):
        raw = await request.body()
        if request.method == "GET":
            got = self.listing(path)
            return JSONResponse(got) if got is not None else JSONResponse({"error": "not found"}, 404)
        body = json.loads(raw)
        self.seen.append({"path": path, "headers": dict(request.headers), "body": body, "raw": raw})
        try:
            need(path == self.path, f"no route {path}", 404)
            for h in request.headers:
                need(not h.startswith("x-hcb"), f"a header of HyperC's reached the provider: {h}")
            need(P34 not in raw.decode() and P34 not in str(request.headers), "the P34 key reached the provider")
            if self.modes.get("key", True):
                need(self.key_of(request) == OWN_KEY, "Incorrect API key provided: own-FAK***0002.", 401)
            results = self.check(body, request)
        except Refuse as e:
            self.refused.append(e.message)
            return self.refuse(e)
        steps = self.script(len(self.seen) - 1, results)
        for s in steps:
            if s[0] == "status":
                return JSONResponse(s[2], s[1], headers=s[3] if len(s) > 3 else None)
        self.running += 1
        self.most = max(self.most, self.running)
        if body.get("stream"):
            return StreamingResponse(self._guard(self.stream(body, steps), request), media_type="text/event-stream")
        try:
            return JSONResponse(self.whole(body, steps))
        finally:
            self.running -= 1

    async def _guard(self, gen, request):
        done = False
        try:
            async for x in gen:
                yield x
            done = True
        finally:
            self.running -= 1
            if not done:
                self.left += 1

    async def _wait(self, s):
        import asyncio
        await asyncio.sleep(s)

    def whole(self, body, steps):
        raise NotImplementedError


def pieces(text: str, n: int = 7) -> list[str]:
    return [text[i:i + n] for i in range(0, len(text), n)] or [""]


def args_text(a) -> str:
    return a if isinstance(a, str) else json.dumps(a, ensure_ascii=False)


# ---- Chat Completions

class FakeChat(Fake):
    """modes: ollama (tool_choice unknown to it), openrouter, plain (a strict server: no reasoning fields, no
    stream_options), thinking (a tool turn's reasoning must come back), blind (refuses images), odd (tool calls
    without index or id), no_usage, field (the name of the thinking field), forced (False: refuses tool_choice)."""

    wire, path = "chat", "v1/chat/completions"
    TOP = {"model", "messages", "tools", "tool_choice", "stream", "stream_options", "max_tokens", "temperature", "top_p",
           "parallel_tool_calls", "response_format"}

    def __init__(self, script=None, **modes):
        super().__init__(script, **modes)
        self.thoughts: dict[str, object] = {}       # first call id of a turn -> the thinking it was made with

    def check(self, b: dict, request) -> list[str]:
        m = self.modes
        top = set(self.TOP)
        if m.get("plain"):
            top -= {"stream_options"}
        elif m.get("openrouter"):
            top |= {"reasoning", "cache_control"}
        else:
            top |= {"reasoning_effort"}
        only(b, top, "body")
        if m.get("ollama"):
            need("tool_choice" not in b, "json: unknown field \"tool_choice\"")
        c = b.get("tool_choice")
        if c not in (None, "auto", "none"):
            need(m.get("forced", True), "tool_choice: only \"auto\" is supported by this model")
            need(c == "required" or c.get("type") == "function" and c["function"]["name"], "bad tool_choice")
            need(b.get("tools"), "tool_choice is only allowed when tools are specified")
        for t in b.get("tools") or []:
            only(t, {"type", "function"}, "tools")
            need(t["type"] == "function", f"tools: unknown type {t['type']}")
            only(t["function"], {"name", "description", "parameters", "strict"}, "tools.function")
            need(t["function"]["parameters"]["type"] == "object", "tools.function.parameters.type must be object")
        msgs, i, results = b["messages"], 0, []
        need(msgs and msgs[-1]["role"] in ("user", "tool"), "the last message must be from the user or a tool")
        while i < len(msgs):
            x = msgs[i]
            role = x["role"]
            if role == "system":
                need(i == 0, "System message must be at the beginning.")
                only(x, {"role", "content"}, "system message")
            elif role == "user":
                only(x, {"role", "content"}, "user message")
                need(x["content"], "empty user message")
                need(i == 0 or msgs[i - 1]["role"] != "user", "Conversation roles must alternate")
                if isinstance(x["content"], list):
                    for p in x["content"]:
                        need(p["type"] in ("text", "image_url"), "bad content part")
                        if p["type"] == "image_url":
                            need(not m.get("blind"), "this model does not support image input")
                            need(p["image_url"]["url"].startswith("data:image/"), "only base64 images")
                    results = results if any(p["type"] == "image_url" for p in x["content"]) else []
                else:
                    results = []
            elif role == "assistant":
                only(x, {"role", "content", "tool_calls", "reasoning_content", "reasoning", "reasoning_details"},
                     "assistant message")
                calls = x.get("tool_calls") or []
                need(x.get("content") or calls, "empty assistant message")
                ids = []
                for k in calls:
                    only(k, {"id", "type", "function"}, "tool_calls")
                    need(isinstance(json.loads(k["function"]["arguments"]), dict), "arguments must be a JSON object")
                    ids.append(k["id"])
                need(len(set(ids)) == len(ids) and all(ids), "tool call ids must be unique and not empty")
                if m.get("thinking") and ids:
                    f = m.get("field", "reasoning_content")
                    need(x.get(f) == self.thoughts.get(ids[0]), f"the {f} of a tool turn must be passed back unchanged")
                got = {}
                while i + 1 < len(msgs) and msgs[i + 1]["role"] == "tool":
                    i += 1
                    t = msgs[i]
                    only(t, {"role", "tool_call_id", "content"}, "tool message")
                    need(isinstance(t["content"], str), "tool message content must be a string")
                    got[t["tool_call_id"]] = t["content"]
                need(set(got) == set(ids), "An assistant message with 'tool_calls' must be followed by tool messages "
                                           "responding to each 'tool_call_id'.")
                results += list(got.values())
            else:
                need(False, "messages with role 'tool' must be a response to a preceding message with 'tool_calls'"
                     if role == "tool" else f"unknown role {role}")
            i += 1
        return results

    async def stream(self, b, steps):
        base = {"id": "gen-1", "object": "chat.completion.chunk", "created": 1, "model": b["model"]}
        m, field = self.modes, self.modes.get("field", "reasoning_content")

        def chunk(delta, finish=None, **more):
            return f"data: {json.dumps({**base, 'choices': [{'index': 0, 'delta': delta, 'finish_reason': finish}], **more})}\n\n"
        yield ": OPENROUTER PROCESSING\n\n"
        yield chunk({"role": "assistant", "content": ""})
        finish, usage = None, {"prompt_tokens": 1000, "completion_tokens": 50, "total_tokens": 1050,
                               "prompt_tokens_details": {"cached_tokens": 600}}
        calls, thought = [s for s in steps if s[0] == "call"], ""
        for s in steps:
            if s[0] == "think":
                thought += s[1]
                for i, p in enumerate(pieces(s[1])):
                    if field == "reasoning_details":
                        yield chunk({"reasoning": p, "reasoning_details": [
                            {"type": "reasoning.text", "text": p, "index": 0, "format": "x",
                             **({"signature": "sig-1"} if i == 0 else {})}]})
                    else:
                        yield chunk({field: p})
            elif s[0] == "text":
                for p in pieces(s[1]):
                    yield chunk({"content": p})
            elif s[0] == "wait":
                await self._wait(s[1])
            elif s[0] == "error":
                yield f"data: {json.dumps({**base, 'error': s[1], 'choices': [{'index': 0, 'delta': {}, 'finish_reason': 'error'}]})}\n\n"
                return
            elif s[0] == "break":
                return
            elif s[0] == "finish":
                finish = s[1]
            elif s[0] == "usage":
                usage = s[1]
        ids = [f"call_{uuid.uuid4().hex[:8]}" for _ in calls]
        texts = [pieces(args_text(c[2]), 5) for c in calls]
        if m.get("odd"):                            # whole calls one after another, no index, no id
            for c, t in zip(calls, texts):
                yield chunk({"tool_calls": [{"function": {"name": c[1], "arguments": ""}}]})
                for p in t:
                    yield chunk({"tool_calls": [{"function": {"arguments": p}}]})
        else:                                       # the pieces of parallel calls take turns
            for i, c in enumerate(calls):
                yield chunk({"tool_calls": [{"index": i, "id": ids[i], "type": "function",
                                             "function": {"name": c[1], "arguments": ""}}]})
            for k in range(max(map(len, texts), default=0)):
                for i, t in enumerate(texts):
                    if k < len(t):
                        yield chunk({"tool_calls": [{"index": i, "function": {"arguments": t[k]}}]})
        if ids:
            self.thoughts[ids[0]] = None if not thought else thought if field != "reasoning_details" else \
                [{"type": "reasoning.text", "text": thought, "index": 0, "format": "x", "signature": "sig-1"}]
        yield chunk({}, finish or ("tool_calls" if calls else "stop"))
        if usage and not m.get("no_usage") and (b.get("stream_options") or {}).get("include_usage"):
            yield f"data: {json.dumps({**base, 'choices': [], 'usage': usage})}\n\n"
        yield "data: [DONE]\n\n"


# ---- Anthropic Messages

class FakeMessages(Fake):
    """modes: old (a model before adaptive thinking and effort), strict_prefix (False: old thinking is not checked)."""

    wire, path = "messages", "v1/messages"
    TOP = {"model", "messages", "max_tokens", "system", "tools", "tool_choice", "stream", "thinking", "output_config",
           "cache_control", "metadata", "stop_sequences"}

    def key_of(self, request):
        assert "authorization" not in request.headers
        return request.headers.get("x-api-key") or ""

    def refuse(self, e):
        kind = {401: "authentication_error", 404: "not_found_error"}.get(e.status, "invalid_request_error")
        return JSONResponse({"type": "error", "error": {"type": kind, "message": e.message}, "request_id": "r"}, e.status)

    def listing(self, path):
        sup = lambda v: {"supported": v}  # noqa: E731
        old = bool(self.modes.get("old"))
        info = {"type": "model", "id": "claude-test-1", "display_name": "Claude Test 1", "max_input_tokens": 1_000_000,
                "max_tokens": 128_000, "capabilities": {
                    "image_input": sup(True), "effort": {"supported": not old, **{
                        e: sup(not old) for e in ("low", "medium", "high", "xhigh", "max")}},
                    "thinking": {"supported": True, "types": {"adaptive": sup(not old), "enabled": sup(old)}}}}
        if path == "v1/models/claude-test-1":
            return info
        return {"data": [info], "has_more": False, "first_id": info["id"], "last_id": info["id"]} \
            if path == "v1/models" else None

    @staticmethod
    def sign(b: dict, before: list, thinking: str) -> str:
        """What a thinking block is tied to: everything before it, but not where the cache marks are."""
        def bare(x):
            if isinstance(x, dict):
                return {k: bare(v) for k, v in x.items() if k != "cache_control"}
            return [bare(v) for v in x] if isinstance(x, list) else x
        head = json.dumps(bare([b.get("tools"), b.get("system"), before, thinking]), sort_keys=True)
        return "sig-" + hashlib.sha256(head.encode()).hexdigest()

    def check(self, b, request):
        need(request.headers.get("anthropic-version") == "2026-10-21", "anthropic-version: header is required")
        for k in ("temperature", "top_p", "top_k"):
            need(k not in b, f"{k}: this parameter is not supported on this API version")
        only(b, self.TOP, "body")
        need(isinstance(b.get("max_tokens"), int) and 1 <= b["max_tokens"] <= 128_000, "max_tokens: out of range")
        old, beta = self.modes.get("old"), request.headers.get("anthropic-beta") or ""
        th = b.get("thinking")
        drop = False
        if th is not None:
            only(th, {"type", "display", "block_binding"}, "thinking")
            need(not old, "adaptive thinking is not supported on this model")
            need(th["type"] == "adaptive", f"thinking.type.{th['type']}: not supported on this model")
            if "block_binding" in th:
                need("thinking-binding-controls-2026-08-01" in beta, "thinking.block_binding: Extra inputs are not permitted")
                drop = th["block_binding"]["prefix_mismatch_behavior"] == "drop_block"
        if "output_config" in b:
            only(b["output_config"], {"effort", "format"}, "output_config")
            need(not old or "effort" not in b["output_config"], "This model does not support the effort parameter.")
        need((b.get("tool_choice") or {}).get("type") in (None, "auto", "none"),
             "tool_choice: forced tool use (any, tool) is not supported on this model")
        marks = json.dumps(b).count('"cache_control"')
        need(marks <= 4, "A maximum of 4 blocks with cache_control may be provided.")
        for t in b.get("tools") or []:
            only(t, {"name", "description", "input_schema", "eager_input_streaming", "cache_control", "strict"}, "tools")
            need(t["input_schema"]["type"] == "object", "tools.input_schema.type: must be object")
        msgs, results = b["messages"], []
        need(msgs[0]["role"] == "user", "messages: first message must use the \"user\" role")
        need(msgs[-1]["role"] == "user", "This model does not support assistant message prefill. The conversation must end "
                                         "with a user message.")
        open_ids: list[str] = []
        for i, x in enumerate(msgs):
            only(x, {"role", "content"}, f"messages.{i}")
            need(isinstance(x["content"], list) and x["content"], f"messages.{i}: content must not be empty")
            kinds = [c["type"] for c in x["content"]]
            if x["role"] == "user":
                got = [c["tool_use_id"] for c in x["content"] if c["type"] == "tool_result"]
                need(sorted(got) == sorted(open_ids), "`tool_use` ids were found without `tool_result` blocks immediately "
                     "after" if set(open_ids) - set(got) else "unexpected `tool_use_id` found in `tool_result` blocks")
                need(kinds[:len(got)] == ["tool_result"] * len(got), "tool_result blocks must come first")
                results = results if got else []
                for c in x["content"]:
                    if c["type"] == "tool_result":
                        only(c, {"type", "tool_use_id", "content", "is_error", "cache_control"}, "tool_result")
                        results.append(" ".join(p.get("text", "<image>") for p in c["content"]))
                    else:
                        self._plain(c)
                open_ids = []
            else:
                need(x["role"] == "assistant", f"messages.{i}.role: unexpected value")
                need(kinds[-1] not in ("thinking", "redacted_thinking"), "The final block in an assistant message cannot be "
                                                                        "thinking")
                before = msgs[:i]
                for j, c in enumerate(x["content"]):
                    if c["type"] == "thinking":
                        only(c, {"type", "thinking", "signature"}, "thinking block")
                        same = c["signature"] == self.sign(b, [*before, *x["content"][:j]], c["thinking"])
                        need(same or drop or self.modes.get("strict_prefix") is False,
                             f"messages.{i}.content.{j}: The block is bound to a different conversation.")
                    elif c["type"] == "tool_use":
                        only(c, {"type", "id", "name", "input"}, "tool_use")
                        need(isinstance(c["input"], dict), "tool_use.input: must be an object")
                        open_ids.append(c["id"])
                    else:
                        self._plain(c)
        need(not open_ids, "`tool_use` ids were found without `tool_result` blocks immediately after")
        return results

    @staticmethod
    def _plain(c):
        if c["type"] == "text":
            only(c, {"type", "text", "cache_control"}, "text block")
            need(c["text"].strip(), "text content blocks must be non-empty")
        else:
            need(c["type"] == "image" and c["source"]["type"] in ("base64", "url"), f"unexpected block {c['type']}")

    async def stream(self, b, steps):
        def ev(kind, **d):
            return f"event: {kind}\ndata: {json.dumps({'type': kind, **d})}\n\n"
        yield ev("message_start", message={"id": "msg_1", "type": "message", "role": "assistant", "content": [], "model":
                                           b["model"], "stop_reason": None, "usage": {
                                               "input_tokens": 100, "cache_creation_input_tokens": 300,
                                               "cache_read_input_tokens": 600, "output_tokens": 1}})
        yield ev("ping")
        i, made, stop, extra = 0, [], None, {}
        for s in steps:
            if s[0] == "think":
                sig = self.sign(b, [*b["messages"], *made], s[1])
                made.append({"type": "thinking", "thinking": s[1], "signature": sig})
                yield ev("content_block_start", index=i, content_block={"type": "thinking", "thinking": "", "signature": ""})
                for p in pieces(s[1]) if s[1] else []:
                    yield ev("content_block_delta", index=i, delta={"type": "thinking_delta", "thinking": p})
                yield ev("content_block_delta", index=i, delta={"type": "signature_delta", "signature": sig})
            elif s[0] == "text":
                made.append({"type": "text", "text": s[1]})
                yield ev("content_block_start", index=i, content_block={"type": "text", "text": ""})
                for p in pieces(s[1]):
                    yield ev("content_block_delta", index=i, delta={"type": "text_delta", "text": p})
            elif s[0] == "call":
                cid = f"toolu_{uuid.uuid4().hex[:10]}"
                raw = args_text(s[2])
                with contextlib.suppress(ValueError):
                    made.append({"type": "tool_use", "id": cid, "name": s[1], "input": json.loads(raw)})
                stop = stop or "tool_use"
                yield ev("content_block_start", index=i, content_block={"type": "tool_use", "id": cid, "name": s[1],
                                                                       "input": {}})
                for p in pieces(raw, 5):
                    yield ev("content_block_delta", index=i, delta={"type": "input_json_delta", "partial_json": p})
            elif s[0] == "wait":
                await self._wait(s[1])
                continue
            elif s[0] == "error":
                yield ev("error", error=s[1])
                return
            elif s[0] == "break":
                return
            elif s[0] == "finish":
                stop, extra = s[1], (s[2] if len(s) > 2 else {})
                continue
            yield ev("content_block_stop", index=i)
            i += 1
        yield ev("message_delta", delta={"stop_reason": stop or "end_turn", "stop_sequence": None, **extra},
                 usage={"output_tokens": 50})
        yield ev("message_stop")


# ---- Responses

class FakeResponses(Fake):
    """modes: deepseek (its own rules: thinking as text, a tool forced only without thinking), no_custom (refuses
    freeform tools), no_reasoning (a model that does not think)."""

    wire, path = "responses", "v1/responses"
    TOP = {"model", "input", "instructions", "tools", "tool_choice", "parallel_tool_calls", "reasoning", "store", "stream",
           "include", "prompt_cache_key", "max_output_tokens", "temperature", "top_p", "text"}
    DEEP = {"model", "input", "instructions", "tools", "tool_choice", "reasoning", "stream", "max_output_tokens", "text",
            "temperature", "top_p"}

    def __init__(self, script=None, **modes):
        super().__init__(script, **modes)
        self.path = "responses" if modes.get("deepseek") else "v1/responses"
        self.sealed: set[str] = set()

    def check(self, b, request):
        deep, m = self.modes.get("deepseek"), self.modes
        only(b, self.DEEP if deep else self.TOP, "Unknown parameter")
        if not deep:
            need(b.get("store") is False, "store must be false in this organization")
        if m.get("no_reasoning"):
            need("reasoning" not in b, "Unsupported parameter: 'reasoning.effort' is not supported with this model.")
            need("include" not in b, "Encrypted content is not supported with this model.")
        for t in b.get("tools") or []:
            need(t["type"] in ("function", "custom", *(("deepseek_web_search",) if deep else ("web_search",))),
                 f"Invalid value: '{t['type']}'. tools[0].type")
            if t["type"] == "custom":
                need(not m.get("no_custom"), "tools[3].type: 'custom' tools are not supported with this model")
                need(not deep or t["name"] == "apply_patch", "only the custom tool apply_patch is supported")
        c = b.get("tool_choice")
        if c not in (None, "auto", "none") and deep:
            need((b.get("reasoning") or {}).get("effort") == "none", "tool_choice required is not supported in thinking mode")
        open_, results = {}, []
        items = b["input"] if isinstance(b["input"], list) else [{"type": "message", "role": "user", "content": b["input"]}]
        for i in items:
            t = i["type"]
            if t == "message":
                need(i["role"] in ("user", "assistant", "system", "developer"), "bad role")
                results = [] if i["role"] == "user" else results
            elif t == "reasoning":
                if deep:
                    need(i.get("content"), "reasoning item without content")
                else:
                    need(i.get("encrypted_content") in self.sealed, "The encrypted content could not be verified.")
                    need("content" not in i, "Unknown parameter: 'input[1].content'")
            elif t in ("function_call", "custom_tool_call"):
                need(i["call_id"] not in open_, "duplicate call_id")
                open_[i["call_id"]] = t
            elif t in ("function_call_output", "custom_tool_call_output"):
                need(open_.pop(i["call_id"], None) == t.removesuffix("_output"), "No tool call found for function call output")
                o = i["output"]
                results.append(o if isinstance(o, str) else " ".join(p.get("text", "<image>") for p in o))
            else:
                need(False, f"Invalid value: '{t}'")
        need(not open_, "No tool output found for function call")
        return results

    def _items(self, b, steps):
        kinds = {t.get("name"): t["type"] for t in b.get("tools") or []}
        out = []
        for s in steps:
            if s[0] == "think":
                if self.modes.get("deepseek"):
                    out.append({"type": "reasoning", "id": f"rs_{uuid.uuid4().hex[:8]}", "summary": [],
                                "content": [{"type": "reasoning_text", "text": s[1]}]})
                else:
                    seal = f"enc-{uuid.uuid4().hex}"
                    self.sealed.add(seal)
                    out.append({"type": "reasoning", "id": f"rs_{uuid.uuid4().hex[:8]}", "summary": [
                        {"type": "summary_text", "text": s[1]}], "encrypted_content": seal})
            elif s[0] == "text":
                out.append({"type": "message", "id": f"msg_{uuid.uuid4().hex[:8]}", "role": "assistant", "status": "completed",
                            "content": [{"type": "output_text", "text": s[1], "annotations": [], "logprobs": []}]})
            elif s[0] == "call":
                head = {"id": f"fc_{uuid.uuid4().hex[:8]}", "call_id": f"call_{uuid.uuid4().hex[:8]}", "name": s[1],
                        "status": "completed"}
                out.append({"type": "custom_tool_call", "input": s[2] if isinstance(s[2], str) else s[2]["input"], **head}
                           if kinds.get(s[1]) == "custom" else
                           {"type": "function_call", "arguments": args_text(s[2]), **head})
        return out

    def whole(self, b, steps):
        why = next((s[1] for s in steps if s[0] == "finish"), None)
        err = next((s[1] for s in steps if s[0] == "error"), None)
        return {"id": "resp_1", "object": "response", "created_at": 1, "status": "failed" if err else "incomplete" if why
                else "completed", "error": err, "incomplete_details": {"reason": why} if why else None,
                "model": b["model"] + "-2026-12-01", "output": self._items(b, steps), "usage": {
                    "input_tokens": 1000, "input_tokens_details": {"cached_tokens": 600}, "output_tokens": 50,
                    "output_tokens_details": {"reasoning_tokens": 20}, "total_tokens": 1050}}

    async def stream(self, b, steps):
        n = [0]

        def ev(kind, **d):
            n[0] += 1
            return f"event: {kind}\ndata: {json.dumps({'type': kind, 'sequence_number': n[0], **d}, separators=(',', ':'))}\n\n"
        full = self.whole(b, steps)
        yield ev("response.created", response={**full, "status": "in_progress", "output": [], "usage": None})
        for s in steps:
            if s[0] == "wait":
                await self._wait(s[1])
            elif s[0] == "break":
                return
        for i, it in enumerate(full["output"]):
            yield ev("response.output_item.added", output_index=i, item={**it, "status": "in_progress"})
            if it["type"] == "message":
                for p in pieces(it["content"][0]["text"]):
                    yield ev("response.output_text.delta", item_id=it["id"], output_index=i, content_index=0, delta=p)
            elif it["type"] == "function_call":
                for p in pieces(it["arguments"]):
                    yield ev("response.function_call_arguments.delta", item_id=it["id"], output_index=i, delta=p)
            yield ev("response.output_item.done", output_index=i, item=it)
        yield ev(f"response.{full['status']}", response=full)


# ---- HyperC's hub

class FakeHub:
    """Answers with fixed, odd bytes, so that a test can tell a copy from a translation."""

    def __init__(self):
        self.seen: list[dict] = []
        self.mode = "ok"                            # ok | down | refuse | slow
        self.models = [{"id": "deepseek-flash", "owned_by": "deepseek", "label": "DeepSeek V4.1 Flash", "context_window":
                        1_000_000, "efforts": ["low", "high", "max"], "default_effort": "high", "modalities": ["text",
                        "image"], "main_worker": True, "small": True, "plan": "any", "available": True, "peak": None,
                        "pricing_usd_per_mtok": {"hit": 0.01, "miss": 0.3, "out": 1.2}}]
        self.chunks = [b"event: x\r\ndata: {\"a\":  1}\r\n", b"\r\n: note \xe2\x80\xa8\n\n", b"data: [DONE]\n\n"]
        self.gap = 0.0
        self.left = 0
        self.app = FastAPI()
        self.app.add_api_route("/hub/{path:path}", self.handle, methods=["GET", "POST"])

    async def handle(self, path: str, request: Request):
        import asyncio
        raw = await request.body()
        self.seen.append({"path": path, "query": request.url.query, "headers": dict(request.headers), "raw": raw})
        if self.mode == "down":
            return JSONResponse({"error": {"code": "upstream_unavailable"}}, 503)
        if self.mode == "refuse":
            return JSONResponse({"error": {"code": "invalid_key"}}, 401)
        if self.mode == "slow":
            await asyncio.sleep(4)
        if path == "llm/v1/models":
            return {"object": "list", "data": self.models, "margin": 1.2, "paid_plan": True}
        if json.loads(raw or b"{}").get("stream"):
            async def gen():
                done = False
                try:
                    for c in self.chunks:
                        yield c
                        await asyncio.sleep(self.gap)
                    done = True
                finally:
                    self.left += not done
            return StreamingResponse(gen(), media_type="text/event-stream; charset=utf-8", headers={"X-Hub-Odd": "yes"})
        return JSONResponse({"id": "hub", "choices": [{"index": 0, "message": {"role": "assistant", "content": "from the hub"},
                             "finish_reason": "stop"}], "usage": {"prompt_tokens": 10, "completion_tokens": 2}},
                            headers={"X-Bizhub-Charge-Usd": "0.0123"})


# ---------------------------------------------------------------------------------------------------------------------
# the app's side
# ---------------------------------------------------------------------------------------------------------------------

class World:
    """The gateway, the router and the app's database of one test."""

    def __init__(self, hub: FakeHub, port: int):
        from hcb_community import gateway, shared
        self.hub, self.port = hub, port
        self.url = gateway.address("llm/v1")
        self.token = shared.gateway_secrets()["token"]
        self.stack = contextlib.ExitStack()

    def sign_in(self, key: str = P34) -> None:
        from bizbuilder import robot_models, vault
        vault.put("__p34_key", kind="api_key", secret=key, notes="test")
        robot_models.forget()

    def sign_out(self) -> None:
        from bizbuilder import robot_models, vault
        vault.delete("__p34_key")
        robot_models.forget()

    def bearer(self) -> str:
        from bizbuilder import account
        return account.p34_key() or self.token

    def add(self, fake: Fake, kind: str, model: str = "model-a", key: str | None = OWN_KEY, **fields) -> str:
        """Serve `fake`, add it as a provider of `kind` with one model; the model's id."""
        from hcb_community.models import registry
        port = self.stack.enter_context(serve(fake.app))
        base = f"http://127.0.0.1:{port}" + ("/v1" if fake.wire == "chat" or fake.wire == "responses" and
                                             kind != "deepseek" else "")
        p = registry.add_provider(kind, fields.pop("label", ""), base, key)
        limits = {k: fields.pop(k) for k in ("max_parallel",) if k in fields}
        if limits:
            registry.edit_provider(p["id"], limits)
        facts = fields.pop("facts", None)
        p = registry.add_model(p["id"], {"model": model, "context_window": 200_000, **fields}, facts)
        return next(m["id"] for m in p["models"] if m["model"] == model)

    def post(self, path: str, body: dict, **kw) -> httpx.Response:
        headers = {"Authorization": f"Bearer {kw.pop('bearer', None) or self.bearer()}", "X-HCB-Install": "i-1",
                   "X-HCB-Source": "test", **kw.pop("headers", {})}
        return httpx.post(f"{self.url}/{path}", json=body, headers=headers, timeout=60, trust_env=False, **kw)

    def ledger(self) -> list[dict]:
        from hcb_community.models import ledger
        with ledger._db() as con:
            cur = con.execute("SELECT * FROM calls ORDER BY ts")
            return [dict(zip([c[0] for c in cur.description], r)) for r in cur.fetchall()]


@pytest.fixture
def world(monkeypatch):
    """A clean home, signed out, with the app's model seams in place."""
    config = _config()
    from bizbuilder import account, db, robot_models, vault
    from hcb_community import gateway, seams, seeds, shared
    from hcb_community.models import engine, ledger, registry, router, troubles
    from hcb_community.models.wires import messages
    for kept in (messages._loose, troubles._now, engine._spent, engine._share):
        kept.clear()
    router._last.update(key="", why="", at=0.0)
    db.init()
    hub = FakeHub()
    for f in (registry.FILE, "hub_models.json", seeds.STATE, ledger.FILE, ledger.FILE + "-wal", ledger.FILE + "-shm"):
        (shared.base() / f).unlink(missing_ok=True)
    ledger._ready.clear()
    ledger._held.clear()
    for r in db.q("SELECT name FROM vault"):
        vault.delete(r["name"])
    for k in ("exec_model", "flash_model", "search_model", robot_models.SETTING, robot_models.GONE_SETTING):
        db.x("DELETE FROM settings WHERE key=?", (k,))
    db.x("DELETE FROM businesses")
    account._cache.clear()
    robot_models.forget()
    for s in seams.SEAMS:
        if s.where in ("llm.endpoint", "account.llm_provider", "robot_models.TRANSPORT", "robot_models.account"):
            owner, attr = s.find()
            monkeypatch.setattr(owner, attr, s.make(getattr(owner, attr)))
    with serve(hub.app) as hub_port:
        monkeypatch.setattr(config, "HUB_URL", f"http://127.0.0.1:{hub_port}/hub")
        sock = gateway.bind(0)
        gateway.start(sock)
        w = World(hub, sock.getsockname()[1])
        try:
            yield w
        finally:
            w.stack.close()
            gateway.stop()
            robot_models.forget()


def events(text: str) -> list[tuple[str, dict]]:
    """(event, data) of a stream's text."""
    out = []
    for block in text.replace("\r\n", "\n").split("\n\n"):
        kind = next((ln[7:] for ln in block.split("\n") if ln.startswith("event: ")), "")
        data = next((ln[6:] for ln in block.split("\n") if ln.startswith("data: ")), None)
        if data and data != "[DONE]":
            out.append((kind, json.loads(data)))
    return out


def user(text: str) -> dict:
    return {"type": "message", "role": "user", "content": [{"type": "input_text", "text": text}]}


SHELL = {"type": "function", "name": "exec_command", "description": "Runs a command", "strict": False, "parameters": {
    "type": "object", "properties": {"cmd": {"type": "string"}}, "required": ["cmd"]}}
PATCH = {"type": "custom", "name": "apply_patch", "description": "Edits files. This is a FREEFORM tool, so do not wrap the "
         "patch in JSON.", "format": {"type": "grammar", "syntax": "lark", "definition": "start: begin_patch"}}
