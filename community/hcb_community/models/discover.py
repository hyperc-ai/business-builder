"""Which models a provider has, and what it says about one: the context length, prices, whether it sees images.

Every provider lists its models at /models, but only some say more. What is not said stays None and the member fills
it in: a guessed context length would break a robot in the middle of its work."""
from __future__ import annotations

import asyncio
import math
import urllib.parse
from typing import Any

import httpx

from . import netguard, presets
from .registry import Invalid, Target
from .wires import ProviderError, error_for, error_text, messages, network_error

LIST_S = 20
LOOK_S = 2.0                    # a server on this computer answers at once, or the page goes on without it
MOST = 2000


def target(p: dict, model: str = "") -> Target:
    return Target(p, {"model": model, "id": "", "quirks": []}, presets.KINDS[p["kind"]])


async def _get(p: dict, url: str) -> Any:
    t = target(p)
    if t.kind.plan:
        from .. import chatgpt
        await asyncio.to_thread(chatgpt.ready)
    headers = {"accept": "application/json", "user-agent": "business-builder-community"}
    if t.key:
        headers |= {"x-api-key": t.key} if t.kind.wire == "messages" else {"authorization": f"Bearer {t.key}"}
    if t.kind.wire == "messages":
        headers["anthropic-version"] = messages.VERSION
    try:
        async with netguard.client(p["id"], p["base_url"]).stream("GET", url, headers=headers,
                                                                  timeout=httpx.Timeout(LIST_S, connect=10)) as r:
            if r.status_code >= 300:
                text = await error_text(r)
                if t.kind.plan and (no := chatgpt.refusal(r.status_code, text, r.headers.get("x-request-id", ""))):
                    raise no
                e = error_for(t, r.status_code, text)
                if r.status_code == 401:              # (403: a key that may do less, perhaps not list the models)
                    raise WrongKey(e.status, e.code, e.words, e.kind)
                raise Missing(e.status, e.code, e.words) if r.status_code in (404, 405) else e
            raw = await r.aread()
            return httpx.Response(200, content=raw).json()
    except httpx.HTTPError as e:
        raise network_error(t, e) from None
    except ValueError:
        raise Missing(400, "invalid_request", "") from None


class Missing(ProviderError):
    """There is no such page at this address."""


class WrongKey(ProviderError):
    """The provider knows no such key."""


def _root(p: dict) -> str:
    u = urllib.parse.urlsplit(p["base_url"])
    return f"{u.scheme}://{u.netloc}"


def _int(v: Any) -> int | None:
    return int(v) if isinstance(v, (int, float)) and not isinstance(v, bool) and v > 0 else None


def _usd(v: Any) -> float | None:
    """OpenRouter's dollars per token, as text, as dollars per 1M; None for "varies" (-1)."""
    try:
        f = float(v)
    except (TypeError, ValueError):
        return None
    return round(f * 1e6, 6) if math.isfinite(f) and f >= 0 else None


def _rows(d: Any) -> list[dict]:
    rows = d.get("data") if isinstance(d, dict) else d
    if rows is None and isinstance(d, dict):
        rows = d.get("models")
    return [r for r in rows or [] if isinstance(r, dict) and (r.get("id") or r.get("name"))][:MOST]


async def models(p: dict) -> list[dict]:
    """[{model, label, context_window, and what _facts knows}], by name. Raises Invalid with words when the provider
    gives no list."""
    kind = p["kind"]
    try:
        if kind == "anthropic":
            rows, url = [], f"{p['base_url']}/v1/models?limit=1000"
            for _ in range(5):
                d = await _get(p, url)
                rows += _rows(d)
                if not (isinstance(d, dict) and d.get("has_more") and d.get("last_id")):
                    break
                url = f"{p['base_url']}/v1/models?limit=1000&after_id={urllib.parse.quote(str(d['last_id']))}"
        elif kind == "lmstudio":
            try:
                rows = _rows(await _get(p, f"{_root(p)}/api/v0/models"))
            except Missing:
                rows = _rows(await _get(p, f"{p['base_url']}/models"))
        elif kind == "chatgpt":
            d = await _get(p, f"{p['base_url']}/models")
            rows = [{"id": r["slug"], "display_name": r.get("display_name")} for r in (d.get("models") if isinstance(d, dict) else None) or []
                    if isinstance(r, dict) and r.get("slug") and r.get("visibility") == "list"]
        else:
            rows = _rows(await _get(p, f"{p['base_url']}/models"))
    except Missing:
        raise Invalid(f"{p['label']} has no list of models at {p['base_url']}. If the address is right, type the "
                      "model's name yourself.", 502) from None
    except ProviderError as e:
        raise Invalid(e.words, 502, "wrong_key" if isinstance(e, WrongKey) else "") from None
    out = [_facts(kind, r) for r in rows if _speaks(kind, r)]
    if kind == "chatgpt":
        return out                                    # (OpenAI's own order, the best first)
    return sorted(out, key=lambda m: m["model"].lower())


async def find_version(p: dict) -> str | None:
    """A custom server's address without its /v1: the address that has a list, when that is the one with it."""
    if p["kind"] != "custom" or p["base_url"].count("/") != 2:
        return None
    try:
        if _rows(await _get(p, f"{p['base_url']}/models")):
            return None
    except Missing:
        pass
    except ProviderError:
        return None
    try:
        return f"{p['base_url']}/v1" if _rows(await _get(p, f"{p['base_url']}/v1/models")) else None
    except ProviderError:
        return None


def _speaks(kind: str, r: dict) -> bool:
    """Leaves out what cannot answer a robot: embedding, speech and picture models."""
    name = str(r.get("id") or r.get("name")).lower()
    if r.get("type") in ("embeddings", "embedding") or "embed" in name:
        return False
    if kind == "openai" and any(w in name for w in ("whisper", "tts", "dall-e", "image", "audio", "realtime", "moderation",
                                                    "transcribe", "sora", "davinci", "babbage", "instruct")):
        return False
    if kind == "openrouter":
        out = (r.get("architecture") or {}).get("output_modalities")
        return not isinstance(out, list) or "text" in out
    return True


def _facts(kind: str, r: dict) -> dict:
    name = str(r.get("id") or r.get("name"))
    out: dict[str, Any] = {"model": name, "label": str(r.get("display_name") or r.get("name") or name)[:80],
                           "context_window": None}
    if kind == "anthropic":
        c = r.get("capabilities") if isinstance(r.get("capabilities"), dict) else {}

        def can(*path: str) -> bool | None:
            at: Any = c
            for k in path:
                at = at.get(k) if isinstance(at, dict) else None
            return at.get("supported") if isinstance(at, dict) else None
        out |= {"context_window": _int(r.get("max_input_tokens")), "max_output": _int(r.get("max_tokens")),
                "images": can("image_input"), "adaptive": can("thinking", "types", "adaptive")}
        if can("effort") is not None:
            out["efforts"] = [e for e in messages.EFFORTS if can("effort", e)] if can("effort") else []
    elif kind == "openrouter":
        price = r.get("pricing") if isinstance(r.get("pricing"), dict) else {}
        miss, made = _usd(price.get("prompt")), _usd(price.get("completion"))
        hit = _usd(price.get("input_cache_read"))
        seen = (r.get("architecture") or {}).get("input_modalities")
        takes = r.get("supported_parameters")
        out |= {"context_window": _int(r.get("context_length")),
                "max_output": _int((r.get("top_provider") or {}).get("max_completion_tokens")),
                "images": "image" in seen if isinstance(seen, list) else None,
                "prices": None if miss is None or made is None else {"hit": miss if hit is None else hit, "miss": miss,
                                                                    "out": made}}
        if isinstance(takes, list) and "tools" not in takes:
            out["label"] = f"{out['label'][:60]} (no tools)"
    elif kind == "lmstudio":
        out |= {"context_window": _int(r.get("loaded_context_length")) or _int(r.get("max_context_length")),
                "images": r.get("type") == "vlm" if r.get("type") else None}
    elif kind == "deepseek":
        from bizbuilder import llm
        p = llm.PRICES.get(name)
        if p and {"hit", "miss", "out"} <= set(p):
            out["prices"] = {k: float(p[k]) for k in ("hit", "miss", "out")}
        seen = r.get("input_modalities")
        levels = (r.get("effort") or {}).get("supported_levels")
        out |= {"context_window": _int(r.get("context_window")), "max_output": _int(r.get("max_output_tokens")),
                "images": "image" in seen if isinstance(seen, list) else None,
                "efforts": [str(x) for x in levels] if isinstance(levels, list) and levels else None}
    else:
        meta = r.get("meta") if isinstance(r.get("meta"), dict) else {}            # llama.cpp
        out["context_window"] = _int(r.get("max_model_len")) or _int(r.get("context_length")) or \
            _int(r.get("context_window")) or _int(meta.get("n_ctx")) or presets.KINDS[kind].contexts.get(name)
    return out


async def local(kinds: list[presets.Kind]) -> list[dict]:
    """[{kind, label, models: how many}] for each of these servers that answers at its usual address now."""
    async def ask(k: presets.Kind) -> dict | None:
        p = {"id": f"look-{k.kind}", "kind": k.kind, "label": k.label, "base_url": k.base_url}
        try:
            return {"kind": k.kind, "label": k.label, "models": len(await asyncio.wait_for(models(p), LOOK_S))}
        except (Invalid, ProviderError, TimeoutError):
            return None
    return [x for x in await asyncio.gather(*(ask(k) for k in kinds)) if x]


async def one(p: dict, model: str) -> dict:
    """What the provider says about one model; {} when it says nothing or cannot be asked now."""
    try:
        if p["kind"] == "anthropic":
            d = await _get(p, f"{p['base_url']}/v1/models/{urllib.parse.quote(model, safe='')}")
            facts = _facts("anthropic", d) if isinstance(d, dict) and d.get("id") else {}
        else:
            facts = next((m for m in await models(p) if m["model"] == model), {})
    except (ProviderError, Invalid):
        return {}
    if facts.get("label") == model:
        facts.pop("label")
    return facts


async def ollama_context(p: dict, model: str) -> int | None:
    """The context length Ollama gave the model it has loaded now: its own setting, not the model's best."""
    try:
        d = await _get(p, f"{_root(p)}/api/ps")
    except ProviderError:
        return None
    for r in d.get("models") or [] if isinstance(d, dict) else []:
        if model in (r.get("name"), r.get("model"), str(r.get("name") or "").removesuffix(":latest")):
            return _int(r.get("context_length"))
    return None


async def lmstudio_context(p: dict, model: str) -> int | None:
    """The same of LM Studio: the length the model was loaded with."""
    try:
        rows = _rows(await _get(p, f"{_root(p)}/api/v0/models"))
    except ProviderError:
        return None
    return next((_int(r.get("loaded_context_length")) for r in rows if r.get("id") == model), None)
