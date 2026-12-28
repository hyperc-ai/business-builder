"""What the wire adapters share.

An adapter is a module with three functions:

  build(call) -> Sent                     the request for the provider, from a Responses request
  read(resp, sent) -> async deltas        the provider's stream as the few Delta kinds below
  learn(sent, status, text, tried) -> str|None    the name of what the provider refused, when the call may work
                                          without it; one with an @ is about this call only, not the model

Every request is a Responses request by the time it gets here (chatfront.py makes one of a chat request), and every
answer leaves as deltas: render.py makes Responses or Chat Completions of them."""
from __future__ import annotations

import base64
import codecs
import datetime as dt
import hashlib
import json
import re
import uuid
from dataclasses import dataclass, field
from typing import Any, AsyncIterator

import httpx

from ..ledger import Usage

MAX_ERROR = 20_000
BLOB = "hcb1."
IMAGE_TOKENS = 1_600                                # about what one image costs, however long its base64 is


# ---- what comes back

@dataclass
class Text:
    text: str


@dataclass
class Thought:
    """Thinking as it is made, for the member to read."""
    text: str
    summary: bool = False


@dataclass
class ThoughtDone:
    """A thinking block is complete; `blob` holds what must go back to the provider with the next request."""
    blob: str | None = None


@dataclass
class Tool:
    """A whole tool call, given only when the provider's answer ended well: Codex runs a call the moment it is told."""
    id: str
    name: str                                       # as sent to the provider
    arguments: str


@dataclass
class Count:
    usage: Usage


@dataclass
class Stop:
    reason: str = "stop"                            # stop | length | content_filter


@dataclass
class Raw:
    """An event of a provider that speaks Responses itself: passed on as it came."""
    kind: str
    data: dict
    text: str = ""


@dataclass
class Call:
    """One request to build. `emulate`: the tool_choice is asked for in words, the provider cannot be told. `patience`:
    how many seconds in all a provider that is busy is waited for."""
    target: Any
    body: dict
    stream: bool = True
    emulate: bool = False
    nudge: str = ""
    patience: float = 0


@dataclass
class Sent:
    url: str
    headers: dict
    json: dict
    names: "Names"
    stream: bool = True
    images: bool = False
    note: dict = field(default_factory=dict)


class ProviderError(Exception):
    """A call that failed, as the app and the member read it. `status` is the HTTP status the router answers with.
    `kind` names a trouble of the provider's that outlasts the call (troubles.py): limit | refused | quota | busy |
    unreachable; `resume_at`: when it ends, where that is known."""

    def __init__(self, status: int, code: str, words: str, kind: str = "", resume_at: float | None = None) -> None:
        super().__init__(words)
        self.status, self.code, self.words = status, code, words
        self.kind, self.resume_at = kind, resume_at

    def body(self) -> dict:
        kind = "invalid_request_error" if self.status < 500 else "server_error"
        return {"error": {"type": kind, "code": self.code, "message": self.words, "param": None}}


# ---- errors, one meaning each

QUOTA = re.compile(r"insufficient[_ ]?(?:quota|balance|credits?|funds)|credit balance is too low|exceeded your current "
                   r"quota|billing[_ ](?:error|hard)|out of credits?|requires more credits|payment required|"
                   r"enforced_spend_limit_reached|reached your (?:\w+ ){0,2}API usage limits|key limit exceeded", re.I)
AGAIN_ON = re.compile(r"regain access on (\d{4}-\d\d-\d\d)(?: at (\d\d:\d\d) UTC)?", re.I)      # Anthropic's words
TOO_LONG = re.compile(r"context[_ ](?:length|window|size)|maximum (?:context|prompt) length|prompt is too long|too many "
                      r"tokens|exceeds? the (?:available )?(?:context|model'?s max)|input is too long|"
                      r"request_too_large|n_ctx", re.I)
SECRETISH = re.compile(r"\b(?:sk|pk|key|or|xai|gsk)[-_][A-Za-z0-9_\-*.]{6,}|Bearer\s+\S+", re.I)


def quote(text: str, key: str = "") -> str:
    """The provider's own words, short and safe to show: never the key (`key`: the one that was sent, whatever it looks
    like), and never words the app takes for the state of the member's HyperC wallet or plan (bizbuilder/llm.py reads
    error texts)."""
    from bizbuilder import llm
    t = text
    try:
        d = json.loads(text)
        e = d.get("error", d) if isinstance(d, dict) else d
        if isinstance(e, dict):
            raw = (e.get("metadata") or {}).get("raw") if isinstance(e.get("metadata"), dict) else None
            t = str(e.get("message") or e.get("detail") or e.get("error") or text)
            t += f" ({raw})" if isinstance(raw, str) and raw else ""
        elif e:
            t = str(e)
    except (ValueError, AttributeError):
        pass
    t = t.replace(key, "[hidden]") if len(key) > 3 else t
    t = " ".join(SECRETISH.sub("[hidden]", t).split())[:300]
    if QUOTA.search(t) or llm.is_paced(400, t) or llm.is_plan_error(402, t) or llm.is_budget_error(400, t):
        return ""
    return t


def _said(target: Any, text: str) -> str:
    q = quote(text, target.key)
    return f" It said: {q}" if q else ""


def error_for(target: Any, status: int, text: str, resume_at: float | None = None) -> ProviderError:
    """A provider's HTTP error as the router's. A refused key, an empty account or a limit is the provider's trouble,
    not the robot's: a 503 the app waits out and tells the member about, never the 402 that would pause every business
    for HyperC's wallet."""
    who, model, at = target.name, target.model["model"], target.provider["base_url"]
    if status == 402 or QUOTA.search(text):
        day = AGAIN_ON.search(text)
        if day:
            return ProviderError(503, "upstream_unavailable", f"Your account at {who} has reached its spending limit until "
                                 f"{day.group(1)}. Raise the limit at {who}, or choose another robot model in Models.",
                                 "quota", _utc(*day.groups()))
        return ProviderError(503, "upstream_unavailable", f"{who} says your account there cannot pay for this call. Add "
                             f"credit or raise its limit at {who}, or choose another robot model in Models.", "quota")
    if status in (401, 403):
        return ProviderError(503, "upstream_unavailable", f"{who} refused the key saved for it (HTTP {status}). Enter a "
                             f"working key in Models, or choose another robot model.{_said(target, text)}", "refused")
    if status == 429:
        return ProviderError(503, "upstream_busy", f"{who} is limiting how fast you may call it right now. The robot "
                             "tries again by itself. If it goes on, lower “Calls at once” in Models.", "busy", resume_at)
    if status == 413 or status in (400, 422, 500) and TOO_LONG.search(text):
        return ProviderError(400, "context_length_exceeded", f"The conversation is longer than {model} at {who} can "
                             f"read.{_said(target, text)}")
    if status in (404, 405) and _no_chat(target, text):
        end = "Check it in Models." if at.endswith("/v1") else "It usually ends in /v1: change it in Models."
        return ProviderError(400, NO_CHAT, f"This address has no chat service: {at}. {end}")
    if status == 404:
        return ProviderError(400, "model_not_found", f"{who} has no model {model} at {at}, or your key may not use it. "
                             f"Check the name in Models.{_said(target, text)}")
    if status == 529:
        return ProviderError(503, "upstream_busy", f"{who} is overloaded right now. The robot tries again by itself.",
                             "busy", resume_at)
    if 300 <= status < 400:
        return ProviderError(400, "invalid_request", f"{who} answered with a move to another address. Enter the new "
                             "address in Models: your key is not sent after it.")
    if status >= 500 or status == 408:
        return ProviderError(503, "upstream_unavailable", f"{who} failed to answer (HTTP {status}). The robot tries "
                             f"again by itself.{_said(target, text)}", "busy", resume_at)
    return ProviderError(400, "invalid_request", f"{who} refused the request (HTTP {status}).{_said(target, text)}")


NO_CHAT = "no_chat_service"


def _no_chat(target: Any, text: str) -> bool:
    """Whether a 404 speaks of the address and not of the model. Only an address the member typed can be wrong so."""
    return target.provider["base_url"] != target.kind.base_url and target.model["model"].lower() not in text.lower() \
        and not re.search(r"model|endpoints found", text, re.I)


def _utc(day: str, clock: str | None) -> float | None:
    try:
        return dt.datetime.fromisoformat(f"{day}T{clock or '00:00'}+00:00").timestamp()
    except ValueError:
        return None


# words about one picture (its size, its format), and those of a model that takes none
BAD_PICTURE = re.compile(r"\bsize|large|exceed|\d ?MB|bytes|pixel|dimension|resolution|decod|process|corrupt|format|"
                         r"media[_ ]type|mime|load|fetch|base64|invalid image|too many|at most [1-9]", re.I)
SEES_NONE = re.compile(r"support|unsupported|unknown variant|no endpoints|not a multi-?modal|at most 0|mmproj|"
                       r"not (?:enabled|allowed|accept)|content.{0,40}(?:string|str\b)", re.I)


def image_refused(text: str) -> str | None:
    """What an error about images teaches: "no_images", the model takes none; "@no_images", one of these pictures cannot
    be used, so this call is made without them and nothing is held against the model; None: not about images."""
    text = re.sub(r"data:[\w/+.-]*;base64,[\w/+=]*", "", text)       # some servers send back what they refuse
    if not re.search(r"image|vision|multi-?modal|mmproj|content.{0,40}(?:string|str\b)", text, re.I):
        return None
    return "no_images" if SEES_NONE.search(text) and not BAD_PICTURE.search(text) else "@no_images"


def stream_error(target: Any, code: Any, text: str) -> ProviderError:
    """An error that came inside a stream that had begun: `code` is whatever the provider calls it."""
    c = str(code or "").lower()
    status = int(c) if c.isdigit() else {
        "overloaded_error": 529, "overloaded": 529, "server_is_overloaded": 529, "slow_down": 529,
        "rate_limit_error": 429, "rate_limit_exceeded": 429, "authentication_error": 401, "permission_error": 403,
        "invalid_api_key": 401, "billing_error": 402, "insufficient_quota": 402, "not_found_error": 404,
        "model_not_found": 404, "request_too_large": 413, "context_length_exceeded": 413,
        "invalid_request_error": 400, "invalid_prompt": 400, "invalid_request": 400}.get(c, 502)
    return error_for(target, status, text)


def broken_off(target: Any, detail: str = "") -> ProviderError:
    return ProviderError(503, "upstream_unavailable", f"{target.name} broke off its answer before the end. The robot "
                         f"tries again by itself.{detail}", "unreachable")


NOT_AN_ANSWER = " It sent something that is not a model's answer."


def network_error(target: Any, e: Exception) -> ProviderError:
    who, at = target.name, target.provider["base_url"]
    if isinstance(e, httpx.UnsupportedProtocol):            # netguard.Refused, at connection time
        return ProviderError(400, "address_refused", f"{who}: {e}")
    if isinstance(e, httpx.ReadTimeout):
        return ProviderError(503, "upstream_unavailable", f"{who} sent nothing for 15 minutes. If the model runs on your "
                             "own computer, it may be too large for it: try a smaller one.", "unreachable")
    if isinstance(e, (httpx.ConnectError, httpx.ConnectTimeout)):
        start = f" Start {who} on this computer and try again." if target.kind.local else \
            " Check your internet connection and the address in Models."
        why = " Its certificate is not valid." if "certificate" in str(e).lower() else ""
        return ProviderError(503, "upstream_unavailable", f"{who} cannot be reached at {at}.{why}{start}", "unreachable")
    return broken_off(target)


# ---- Server-Sent Events

async def sse(resp: httpx.Response) -> AsyncIterator[tuple[str, str]]:
    """(event, data) of a stream. Lines end at \\n, \\r\\n or \\r only: a line splitter that knows Unicode would cut a
    JSON string at U+2028."""
    dec = codecs.getincrementaldecoder("utf-8")("replace")
    buf, event, data = "", "", []
    async for chunk in resp.aiter_bytes():
        buf += dec.decode(chunk)
        cut = len(buf) - 1 if buf.endswith("\r") else len(buf)      # a \r may be half of a \r\n
        lines = re.split(r"\r\n|\n|\r", buf[:cut])
        buf = lines.pop() + buf[cut:]
        for line in lines:
            if not line:
                if data:
                    yield event, "\n".join(data)
                event, data = "", []
            elif line.startswith("data:"):
                data.append(line[5:].removeprefix(" "))
            elif line.startswith("event:"):
                event = line[6:].strip()
    if buf.strip().startswith("data:"):
        data.append(buf.strip()[5:].removeprefix(" "))
    if data:
        yield event, "\n".join(data)


async def error_text(resp: httpx.Response) -> str:
    out = b""
    try:
        async for chunk in resp.aiter_bytes():
            out += chunk
            if len(out) > MAX_ERROR:
                break
    except httpx.HTTPError:
        pass
    return out[:MAX_ERROR].decode("utf-8", "replace")


# ---- small helpers

def new_id(prefix: str) -> str:
    return f"{prefix}_{uuid.uuid4().hex[:24]}"


def pack(wire: str, value: Any) -> str:
    """Thinking to carry in a reasoning item's `encrypted_content`: Codex hands it back untouched."""
    return BLOB + base64.b64encode(json.dumps([wire, value], ensure_ascii=False, separators=(",", ":"))
                                   .encode()).decode()


def unpack(wire: str, blob: Any) -> Any:
    """What pack() put there for this wire; None for anything else."""
    if not isinstance(blob, str) or not blob.startswith(BLOB):
        return None
    try:
        w, value = json.loads(base64.b64decode(blob[len(BLOB):]))
        return value if w == wire else None
    except (ValueError, TypeError):
        return None


def tokens(text: str) -> int:
    """A guess where no count is given: four characters a token, one for each character of scripts without spaces."""
    wide = sum(1 for c in text if ord(c) > 0x2E7F)
    return wide + (len(text) - wide + 3) // 4


def weigh(value: Any) -> int:
    """tokens() of a request's messages, with every image in them counted as one."""
    images = 0

    def plain(v: Any) -> Any:
        nonlocal images
        if isinstance(v, str) and v.startswith("data:") and ";base64," in v[:200] or \
                isinstance(v, dict) and v.get("type") == "base64":
            images += 1
            return ""
        if isinstance(v, dict):
            return {k: plain(x) for k, x in v.items()}
        return [plain(x) for x in v] if isinstance(v, list) else v
    text = json.dumps(plain(value), ensure_ascii=False)
    return images * IMAGE_TOKENS + tokens(text)


def num(v: Any) -> int:
    """A token count as it was sent; 0 for none, a negative one and what is no number."""
    try:
        return max(0, int(v or 0))
    except (TypeError, ValueError, OverflowError):
        return 0


def items(body: dict) -> list[dict]:
    """The request's input as a list of items."""
    inp = body.get("input")
    if isinstance(inp, str):
        return [{"type": "message", "role": "user", "content": inp}]
    return [{**i, "type": i.get("type") or "message"} for i in inp or [] if isinstance(i, dict)]


def parts(content: Any) -> list[tuple[str, str]]:
    """("text", …) and ("image", url) pieces of a message's or a tool result's content."""
    if isinstance(content, str):
        return [("text", content)] if content else []
    out = []
    for p in content if isinstance(content, list) else []:
        if isinstance(p, str):
            out.append(("text", p))
        elif not isinstance(p, dict):
            continue
        elif p.get("type") in ("input_text", "output_text", "text", "refusal", "summary_text"):
            t = p.get("text") or p.get("refusal") or ""
            if t:
                out.append(("text", str(t)))
        elif p.get("type") in ("input_image", "image_url"):
            u = p.get("image_url")
            u = u.get("url") if isinstance(u, dict) else u
            out.append(("image", str(u)) if u else ("text", "[an image that was not sent along]"))
        elif p.get("type") == "input_file":
            out.append(("text", f"[a file this model cannot open: {p.get('filename') or 'unnamed'}]"))
    return out


def text_of(content: Any, sep: str = "\n") -> str:
    return sep.join(t for k, t in parts(content) if k == "text")


def arguments(raw: Any) -> str:
    """A past call's arguments as a JSON object: several servers parse them again and fail on anything else."""
    if isinstance(raw, dict):
        return json.dumps(raw, ensure_ascii=False)
    try:
        if isinstance(json.loads(raw or "{}"), dict):
            return raw or "{}"
    except (ValueError, TypeError):
        pass
    return json.dumps({"input": str(raw or "")}, ensure_ascii=False)


# ---- tools

FREEFORM = re.compile(r"\s*This is a FREEFORM tool[^.]*\.", re.I)
NAME_BAD = re.compile(r"[^a-zA-Z0-9_-]")


class Names:
    """The request's tools as plain functions, and the way back from a function's name to the tool it stands for."""

    def __init__(self, body: dict) -> None:
        self.functions: list[dict] = []
        self.hosted: list[str] = []
        self._back: dict[str, dict] = {}
        for t in body.get("tools") or []:
            if isinstance(t, dict):
                self._add(t, None)

    def _add(self, t: dict, space: str | None) -> None:
        kind = t.get("type")
        if kind == "namespace":
            for inner in t.get("tools") or []:
                self._add(inner, str(t.get("name") or ""))
            return
        if kind not in ("function", "custom") or not t.get("name"):
            self.hosted.append(str(kind))
            return
        name = self.sent(t["name"], space)
        if name in self._back:
            return
        self._back[name] = {"kind": kind, "name": t["name"], "namespace": space}
        desc = str(t.get("description") or "")
        if kind == "custom":
            f = t.get("format") if isinstance(t.get("format"), dict) else {}
            desc = FREEFORM.sub("", desc).strip() + "\nPut the whole text in `input`, as it is."
            if f.get("definition"):
                desc += f" It must match this {f.get('syntax') or ''} grammar:\n{f['definition']}"
            params = {"type": "object", "properties": {"input": {"type": "string", "description": "The whole text"}},
                      "required": ["input"], "additionalProperties": False}
        else:
            params = t.get("parameters") if isinstance(t.get("parameters"), dict) else {}
            params = {**params, "type": "object", "properties": params.get("properties") or {}}
        self.functions.append({"name": name, "description": desc, "parameters": params})

    @staticmethod
    def sent(name: Any, space: Any = None) -> str:
        whole = NAME_BAD.sub("_", f"{space}__{name}" if space else str(name))
        return whole if len(whole) <= 64 else f"{whole[:55]}_{hashlib.sha256(whole.encode()).hexdigest()[:8]}"

    def item(self, t: Tool) -> dict:
        """The provider's call as the Responses item Codex expects."""
        b = self._back.get(t.name) or {"kind": "function", "name": t.name, "namespace": None}
        head = {"id": new_id("ctc" if b["kind"] == "custom" else "fc"), "call_id": t.id, "name": b["name"],
                "status": "completed", **({"namespace": b["namespace"]} if b["namespace"] else {})}
        if b["kind"] == "custom":
            return {"type": "custom_tool_call", "input": self._freeform(t.arguments), **head}
        return {"type": "function_call", "arguments": t.arguments, **head}

    @staticmethod
    def _freeform(raw: str) -> str:
        """The text of a freeform call: `input`, or the one string given under another name, or what came."""
        try:
            d = json.loads(raw)
        except ValueError:
            return raw
        if isinstance(d, str):
            return d
        if isinstance(d, dict):
            v = d.get("input")
            if not isinstance(v, str):
                texts = [x for x in d.values() if isinstance(x, str)]
                v = texts[0] if len(texts) == 1 else None
            if v is not None:
                return v
        return raw


def choice(body: dict) -> tuple[str, str | None]:
    """(mode, tool name): auto | none | required, with the name when one tool is asked for."""
    c = body.get("tool_choice")
    if isinstance(c, dict):
        if c.get("type") == "allowed_tools":
            return ("required" if c.get("mode") == "required" else "auto"), None
        name = c.get("name") or (c.get("function") or {}).get("name")
        return ("required", Names.sent(name, c.get("namespace"))) if name else ("auto", None)
    return (c if c in ("none", "required") else "auto"), None


def must_call(body: dict) -> str:
    """The line that asks for a tool call where the provider cannot be told to make one."""
    _, name = choice(body)
    return (f"Answer with a call of the tool `{name}` now." if name else "Answer with a call of one of your tools now.") \
        + " Write no text instead of it."


# ---- the request's history, one step at a time

def turns(body: dict) -> list[dict]:
    """The input as turns both chat formats are made of:

      {"role": "system", "text"}                                   only at the start
      {"role": "user", "parts": [(kind, value)...]}
      {"role": "assistant", "pieces": [("thought", blob) | ("text", str) | ("call", {id, was, name, arguments})...],
       "results": [(call id, parts)...]}                            one result for every call, in the calls' order

    Providers refuse a call without its result and a result without its call, so both are mended here: a call that was
    never answered (a robot stopped in the middle) gets a line that says so, and a result whose call is gone becomes
    the user's text. Ids are made unique (`was`: the id as it came). The same history always gives the same turns: a
    provider's cache, and the thinking tied to what came before it, depend on it."""
    out: list[dict] = []
    lead = [str(body["instructions"])] if body.get("instructions") else []
    waiting: dict[str, list[int]] = {}          # the caller's call id -> places in `results` still empty
    used: set[str] = set()

    def last(role: str) -> dict | None:
        return out[-1] if out and out[-1]["role"] == role else None

    def user(ps: list[tuple[str, str]]) -> None:
        if not ps:
            return
        waiting.clear()
        t = last("user")
        if t is None:
            t = {"role": "user", "parts": []}
            out.append(t)
        t["parts"] += ps

    def assistant() -> dict:
        t = last("assistant")
        if t is None or any(r[1] is not None for r in t["results"]):     # answered already: a new turn
            waiting.clear()
            t = {"role": "assistant", "pieces": [], "results": []}
            out.append(t)
        return t

    for it in items(body):
        kind = it["type"]
        if kind == "message":
            role = it.get("role")
            if role in ("system", "developer") and not out:
                lead.append(text_of(it.get("content")))
            elif role == "assistant":
                txt = text_of(it.get("content"), "")
                if txt:
                    assistant()["pieces"].append(("text", txt))
            else:
                user(parts(it.get("content")))
        elif kind == "reasoning":
            if it.get("encrypted_content"):
                assistant()["pieces"].append(("thought", it["encrypted_content"]))
        elif kind in ("function_call", "custom_tool_call"):
            t, cid = assistant(), str(it.get("call_id") or it.get("id") or "")
            mine = NAME_BAD.sub("_", cid) or f"call{len(used)}"
            n = 1
            while mine in used:
                n += 1
                mine = f"{NAME_BAD.sub('_', cid) or 'call'}_{n}"
            used.add(mine)
            raw = json.dumps({"input": str(it.get("input") or "")}, ensure_ascii=False) if kind == "custom_tool_call" \
                else arguments(it.get("arguments"))
            t["pieces"].append(("call", {"id": mine, "was": cid, "arguments": raw,
                                         "name": Names.sent(it.get("name"), it.get("namespace"))}))
            waiting.setdefault(cid, []).append(len(t["results"]))
            t["results"].append([mine, None])
        elif kind in ("function_call_output", "custom_tool_call_output"):
            got = parts(it.get("output"))
            places = waiting.get(str(it.get("call_id") or ""))
            t = last("assistant")
            if places and t:
                t["results"][places.pop(0)][1] = got or [("text", "(no output)")]
            else:
                user([("text", "The result of an earlier tool call:"), *got])
    for t in out:
        if t["role"] == "assistant":
            t["results"] = [(cid, r if r is not None else [("text", "(this call was stopped before it had a result)")])
                            for cid, r in t["results"]]
    lead = [x for x in lead if x]
    return ([{"role": "system", "text": "\n\n".join(lead)}] if lead else []) + out
