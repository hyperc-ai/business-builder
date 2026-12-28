"""One call to a model of the member's own.

run() takes a Responses request and gives the provider's answer as deltas (wires/). Around it: the member's daily
limit, a place among the provider's calls, the request built and mended when the provider refuses a part of it, a
provider that is busy waited for, a forced tool call asked for in words where it cannot be forced, and a row in the
ledger however it ends."""
from __future__ import annotations

import asyncio
import email.utils
import json
import logging
import random
import sqlite3
import time
from dataclasses import replace
from typing import Any, AsyncIterator

import httpx

from .. import chatgpt
from . import gate, ledger, netguard, presets, registry, troubles
from .ledger import Usage
from .wires import (NOT_AN_ANSWER, QUOTA, Call, Count, ProviderError, Raw, Sent, Stop, Text, Thought, Tool, broken_off, chat,
                    choice, error_for, error_text, messages, must_call, network_error, quote, responses, tokens, weigh)

log = logging.getLogger("hcb_community.models")
WIRES = {"chat": chat, "messages": messages, "responses": responses}
MENDS = 6                       # parts one request may lose before its refusal is believed
BUSY = (429, 503, 529)
PATIENCE_S = 300                # how long in all a busy provider is waited for in a robot's call
SHORT_S = 20                    # and in a short call of the app, which has a time limit and tries again itself
FIRST_WAIT_S = 5
SPENT_S = 60                    # so soon after a wait that did not help, nobody waits there again: Codex asks six times

USED_UP_S = 30                  # a plan that is used up is not asked again so soon: a robot tries several times in a row

_used_up: dict[str, tuple[float, str, ProviderError]] = {}      # provider id -> when, with which token, what was said
_spent: dict[str, float] = {}   # provider id -> when a wait there ended without an answer
_share: dict[str, float] = {}   # model id -> how much of its last counted input came from the provider's cache


def _native_force(t: registry.Target, body: dict) -> bool:
    return t.kind.forced_tools and "no_forced_tools" not in t.quirks


def _asked_to_wait(resp: httpx.Response) -> float | None:
    """The seconds in Retry-After: a number, or a date."""
    v = resp.headers.get("retry-after", "").strip()
    try:
        return max(0.0, float(v)) if float(v) < 1e7 else None
    except ValueError:
        pass
    try:
        return max(0.0, email.utils.parsedate_to_datetime(v).timestamp() - time.time())
    except (TypeError, ValueError):
        return None


async def _open(call: Call) -> tuple[httpx.Response, Sent, Any]:
    """The provider's answer, its stream open. A provider that is busy is waited for. A part of the request it names as
    unknown to it is left out and the call made again; what was refused is kept with the model once the call without it
    works, so that it is learned once and an odd error teaches nothing."""
    whole = call.target
    wire = WIRES[whole.kind.wire]
    tried: set[str] = set()
    left_out: list[str] = []
    before = ""
    waited, waits, used = 0.0, 0, ""
    plan = whole.kind.plan
    while True:
        t = call.target
        if plan:
            token = await asyncio.to_thread(chatgpt.ready, used)
            at, whose, limit = _used_up.get(t.pid, (0.0, "", None))
            if limit and whose == token and time.time() - at < USED_UP_S and call.patience >= PATIENCE_S:
                raise limit
        sent = wire.build(call)
        cx = netguard.client(t.pid, t.provider["base_url"])
        headers = {"content-type": "application/json", "accept": "text/event-stream" if sent.stream else
                   "application/json", "user-agent": "business-builder-community", **sent.headers}
        try:
            resp = await cx.send(cx.build_request("POST", sent.url, content=json.dumps(sent.json, ensure_ascii=False)
                                                  .encode("utf-8", "replace"), headers=headers), stream=True)
        except httpx.HTTPError as e:
            raise network_error(t, e) from None
        if resp.status_code < 300:
            _spent.pop(t.pid, None)
            _used_up.pop(t.pid, None)
            learned = {q for q in left_out if not q.startswith("@")}
            if learned:
                registry.learned(t.model["id"], learned)
            return resp, sent, wire
        text = await error_text(resp)
        await resp.aclose()
        said = chatgpt.refusal(resp.status_code, text, resp.headers.get("x-request-id", "")) if plan else None
        if said and resp.status_code == 401 and not used:
            used = token                                    # (it may have ended a moment ago: once more with a new one)
            continue
        if said and said.kind != "busy" and said.status != 400:
            if said.kind == "limit":
                _used_up[t.pid] = (time.time(), token, said)
            raise said
        if resp.status_code in BUSY and not QUOTA.search(text):
            asked = _asked_to_wait(resp)
            pause = FIRST_WAIT_S * 2 ** waits if asked is None else asked
            pause += random.uniform(0, min(5.0, pause / 4))          # several robots do not all come back at once
            if waited + pause > call.patience or time.time() - _spent.get(t.pid, 0) < SPENT_S:
                if call.patience >= PATIENCE_S:
                    _spent[t.pid] = time.time()
                raise said or error_for(t, resp.status_code, text, None if asked is None else time.time() + asked)
            log.info("%s is busy (HTTP %s): asked again in %.0f s", t.name, resp.status_code, pause)
            await asyncio.sleep(pause)
            waited, waits = waited + pause, waits + 1
            continue
        words = quote(text)
        if left_out and words == before:            # the same words without that part: they were about something else
            left_out.pop()
        quirk = wire.learn(sent, resp.status_code, text, tried)
        if quirk is None or quirk.lstrip("@") in whole.quirks or len(tried) >= MENDS:
            raise said or error_for(t, resp.status_code, text)
        log.info("%s: sent again without what the provider refused (%s)", t.model["id"], quirk)
        tried.add(quirk)
        left_out.append(quirk)
        before = words
        call.target = replace(whole, model={**whole.model, "quirks": sorted(
            whole.quirks | {q.lstrip("@") for q in left_out})})
        if quirk == "no_forced_tools":
            call.emulate = choice(call.body)[0] == "required"


class _Meter:
    """What one try used, as far as it is known when it ends, however it ends."""

    def __init__(self) -> None:
        self.usage: Usage | None = None
        self.made = 0                               # tokens of the answer, guessed, since the provider's last count
        self.asked = 0
        self.at = time.time()

    def see(self, d: Any) -> None:
        if isinstance(d, Count):
            self.usage, self.made = d.usage, 0
        elif isinstance(d, (Text, Thought)):
            self.made += tokens(d.text)
        elif isinstance(d, Raw) and isinstance(d.data.get("delta"), str):
            self.made += tokens(d.data["delta"])

    def total(self, mid: str) -> Usage:
        u = self.usage
        if u and not u.estimated:
            if u.input:
                _share[mid] = min(1.0, u.cached / u.input)
            return replace(u, output=u.output + self.made, estimated=True) if self.made else u
        u = u or Usage(input=self.asked, output=self.made, estimated=True)
        return replace(u, cached=int(u.input * _share.get(mid, 0)))      # a long history is mostly read from the cache


async def _once(call: Call, meter: _Meter) -> AsyncIterator[Any]:
    resp, sent, wire = await _open(call)
    meter.asked = weigh(sent.json.get("messages") or sent.json.get("input") or "")
    try:
        async for d in wire.read(resp, sent, call.target):
            meter.see(d)
            yield (sent, d)
    except httpx.ReadTimeout as e:
        raise network_error(call.target, e) from None
    except httpx.HTTPError:
        raise broken_off(call.target) from None
    except (AttributeError, KeyError, IndexError, TypeError, ValueError):
        log.exception("%s: an answer that could not be read", call.target.model["id"])
        raise broken_off(call.target, NOT_AN_ANSWER) from None
    finally:
        await resp.aclose()                         # a caller that left: the provider stops at once


def _price(t: registry.Target, u: Usage, at: float) -> float:
    p = t.model.get("prices")
    return ledger.cost(p, u, presets.times(t.kind, t.model["model"], p, u.input, at))


def _record(t: registry.Target, meter: _Meter, outcome: str, business: str) -> None:
    if outcome == "failed" and meter.usage is None and not meter.made:
        return                                      # refused before a word: nothing was billed
    u = meter.total(t.model["id"])
    try:
        ledger.record(t.pid, t.model["model"], u, _price(t, u, meter.at), outcome, business)
    except Exception:  # noqa: BLE001 - the answer is the member's; a full disk costs only the count
        log.exception("the spend of a call was not recorded")


async def run(t: registry.Target, body: dict, *, stream: bool = True, business: str = "",
              patience: float | None = None) -> AsyncIterator[Any]:
    """(sent, delta) pairs of the answer; ProviderError when there is none. `stream` matters only to a provider that
    speaks Responses: the others are always read as a stream. `business`: whose call it is, for the ledger."""
    limit = t.provider.get("daily_usd_limit")
    asked = weigh(body.get("input") or "") + tokens(str(body.get("instructions") or ""))
    held = _price(t, Usage(input=asked, cached=int(asked * _share.get(t.model["id"], 0)), output=1000), time.time())
    patience = (PATIENCE_S if stream else SHORT_S) if patience is None else patience
    async with gate.place(t.pid, int(t.provider.get("max_parallel") or t.kind.parallel)):
        try:
            _hold(t, limit, held)
            try:
                has_tools = any(isinstance(x, dict) and x.get("type") in ("function", "custom", "namespace")
                                for x in body.get("tools") or [])
                _refuse_hosted(t, body, has_tools)
                call = Call(t, body, stream, patience=patience)
                if choice(body)[0] != "required" or not has_tools:
                    async for pair in _try(call, business):
                        if isinstance(pair[1], Stop):
                            troubles.over(t.pid)
                        yield pair
                else:
                    for pair in await _forced(call, business):
                        yield pair
                    troubles.over(t.pid)
            finally:
                ledger.release(t.pid, held)
        except ProviderError as e:
            troubles.note(t, e)
            raise


def _hold(t: registry.Target, limit: float | None, usd: float) -> None:
    try:
        if ledger.hold(t.pid, limit, usd):
            return
        full = troubles.limit(t)
    except (sqlite3.Error, OSError) as e:           # (without a limit nothing is read)
        log.warning("what %s cost today cannot be read: %s", t.pid, e)
        raise ProviderError(503, "upstream_unavailable", f"What {t.name} cost today cannot be read right now, so your "
                            "daily limit cannot be checked. The robot tries again by itself.", "busy") from None
    if full:
        raise ProviderError(503, "upstream_unavailable", full["words"], full["kind"], full["resume_at"])
    raise ProviderError(503, "upstream_busy", f"The calls running at {t.name} now may use up the rest of your daily limit "
                        f"(${limit:g}). The robot tries again by itself, or raise the limit in Models.", "busy")


async def _try(call: Call, business: str) -> AsyncIterator[Any]:
    meter, outcome = _Meter(), "stopped"
    gen = _once(call, meter)
    try:
        async for pair in gen:
            if isinstance(pair[1], Stop):
                outcome = "ok"
            yield pair
    except ProviderError:
        outcome = "failed"
        raise
    finally:
        try:
            await gen.aclose()
        finally:                                    # a caller that left cancels the line above too
            _record(call.target, meter, outcome, business)


def _refuse_hosted(t: registry.Target, body: dict, has_tools: bool) -> None:
    """A request made only for a search the provider would run itself: said, since an answer without the search would
    be made up."""
    if has_tools or not body.get("tools"):
        return
    kinds = {str(x.get("type")) for x in body["tools"] if isinstance(x, dict)}
    if not kinds & responses.HOSTED.get(t.kind.kind, set()):
        raise ProviderError(400, "unsupported_tool", f"{t.model['model']} at {t.name} cannot search the web by itself. "
                            "Sign in to HyperC for its web search.")


async def _forced(call: Call, business: str) -> list[Any]:
    """An answer that must hold a tool call: the provider is told where it can be, else asked in words, and asked once
    more when it wrote text instead. Nothing is passed on before the call is there."""
    t, body = call.target, call.body
    call.emulate = not _native_force(t, body)
    for again in (False, True):
        if again:
            call.emulate = True
            call.nudge = "You wrote text, but no tool was called. " + must_call(body)
        got = [pair async for pair in _try(call, business)]
        if any(_is_call(d) for _, d in got):
            return got
        stop = next((d for _, d in reversed(got) if isinstance(d, Stop)), Stop())
        if stop.reason == "length" and again:
            raise ProviderError(400, "tool_call_missing", f"{t.model['model']} at {t.name} used up its answer before it "
                                "called a tool. Choose another model for this role, or a lower reasoning effort.")
    raise ProviderError(400, "tool_call_missing", f"{t.model['model']} at {t.name} was asked twice to call a tool and "
                        "wrote text instead. Choose a model that is good at calling tools for this role.")


def _is_call(d: Any) -> bool:
    if isinstance(d, Tool):
        return True
    if not isinstance(d, Raw):
        return False
    kinds = ("function_call", "custom_tool_call")
    return (d.data.get("item") or {}).get("type") in kinds or \
        any(i.get("type") in kinds for i in d.data.get("output") or [] if isinstance(i, dict))
