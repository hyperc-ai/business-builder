"""DeepSeek access for the app's own robots (supervisor, navigator)."""
from __future__ import annotations

import datetime as dt
import json
import re
import time
from typing import Any, Callable

import httpx

from . import account, config, db, events, llm_journal, outbound

PRICES = {
    "deepseek-flash": {"hit": 0.006, "miss": 0.30, "out": 1.20},
    "deepseek-v4-pro": {"hit": 0.044, "miss": 1.32, "out": 3.96},
}
HUB_MARGIN = 3.0


class BudgetExhausted(RuntimeError):
    pass


class LLMError(RuntimeError):
    pass


class PlanRequired(LLMError):
    pass


class Paced(LLMError):

    def __init__(self, message: str, *, code: str | None = None, resume_at: float | None = None):
        super().__init__(message)
        self.code, self.resume_at = code, resume_at


BOT_PRODUCT = "bot"
BOT_PRODUCT_HEADER = "X-HCB-Product"
BOT_BUDGET_CODE = "bot_budget_used"


class BotPaced(LLMError):

    def __init__(self, message: str, code: str | None = BOT_BUDGET_CODE, resume_at: float | None = None):
        super().__init__(message)
        self.code, self.resume_at = code or BOT_BUDGET_CODE, resume_at


def is_bot_product(product: str | None) -> bool:
    return str(product or "").strip().lower() == BOT_PRODUCT


def _bot_refusal(r: Any) -> BotPaced | None:
    try:
        if int(getattr(r, "status_code", 0)) != 403:
            return None
        text = r.text or ""
    except (TypeError, ValueError, AttributeError):
        return None
    if BOT_BUDGET_CODE not in text:
        return None
    try:
        doc = json.loads(text)
    except ValueError:
        doc = None
    err = doc.get("error") if isinstance(doc, dict) else None
    if not isinstance(err, dict) and isinstance(doc, dict) and isinstance(doc.get("detail"), dict):
        err = doc["detail"]
    err = err if isinstance(err, dict) else {}
    if err.get("code") not in (None, BOT_BUDGET_CODE):
        return None
    from . import pacing
    resume = pacing._ts(err.get("resume_at"))
    try:
        if resume is None and r.headers.get("x-hub-resume-at"):
            resume = pacing._ts(r.headers.get("x-hub-resume-at"))
        if resume is None and r.headers.get("retry-after"):
            resume = time.time() + max(0.0, float(r.headers.get("retry-after")))
    except (TypeError, ValueError, AttributeError):
        pass
    msg = err.get("message")
    msg = msg.strip() if isinstance(msg, str) and msg.strip() else "HyperC Bot used this week's budget of your plan"
    return BotPaced(msg[:600], BOT_BUDGET_CODE, resume)


def is_paced(status: int, text: str) -> bool:
    """A refusal of the robot allowance (pacing.CODES) — never budget, never an outage."""
    from . import pacing
    return pacing.is_paced_text(status, text)


def is_peak(ts: float | None = None) -> bool:
    t = dt.datetime.fromtimestamp(ts or time.time(), dt.timezone.utc)
    if t.weekday() >= 5:
        return False
    return 1 <= t.hour < 4 or 6 <= t.hour < 10


def peak_end(ts: float | None = None) -> float | None:
    ts = ts or time.time()
    if not is_peak(ts):
        return None
    t = dt.datetime.fromtimestamp(ts, dt.timezone.utc)
    return t.replace(hour=4 if t.hour < 4 else 10, minute=0, second=0, microsecond=0).timestamp()


def list_cost(model: str, tokens_in: int, cached: int, tokens_out: int, ts: float | None = None) -> float:
    """DeepSeek's own list price of a call (a model it does not have: the dearest of its two)."""
    p = PRICES.get(model) or {k: max(x[k] for x in PRICES.values()) for k in ("hit", "miss", "out")}
    f = 1.0 if is_peak(ts) else 0.5
    miss = max(tokens_in - cached, 0)
    return f * (cached * p["hit"] + miss * p["miss"] + tokens_out * p["out"]) / 1e6


def member_cost(model: str, tokens_in: int, cached: int, tokens_out: int, ts: float | None = None,
                prices: dict | None = None) -> float:
    """What the member pays for a call, in the current unit (robot_models.cost: the hub's member prices — credits —, or DeepSeek's list price on the member's own key; `prices`: a run's frozen ones)."""
    from . import robot_models
    return robot_models.cost(model, tokens_in, cached, tokens_out, ts, prices)


db.register_schema("CREATE INDEX IF NOT EXISTS usage_business ON usage(business_id, ts, cost_usd);")
db.register_schema("CREATE INDEX IF NOT EXISTS usage_pictures ON usage(business_id, ts, cost_usd) WHERE source='image';")
db.ensure_column("usage", "unit", "TEXT")


def record_usage(source: str, model: str, tokens_in: int, cached: int, tokens_out: int,
                 business_id: str | None = None, run_id: str | None = None, *, prices: dict | None = None,
                 charge: float | None = None, unit: str | None = None) -> float:
    from . import robot_models
    usd = charge if charge is not None else member_cost(model, tokens_in, cached, tokens_out, None, prices)
    db.insert("usage", {"ts": db.now(), "business_id": business_id, "run_id": run_id, "source": source,
                        "model": model, "tokens_in": tokens_in, "tokens_cached": cached,
                        "tokens_out": tokens_out, "cost_usd": usd, "unit": unit or robot_models.unit()})
    if not str(source or "").startswith("bot.") and source != "image":
        from . import robot_limits
        robot_limits.changed()
    return usd


def endpoint() -> tuple[str, str]:
    """(base_url ending in /v1, bearer) for the active provider."""
    if account.llm_provider() == "hub":
        return f"{config.HUB_URL}/llm/v1", account.p34_key()
    return f"{config.DEEPSEEK_URL}/v1", account.byok_key()


def local_cap_reached() -> bool:
    cap = float(db.get_setting("daily_agent_budget_usd", 0) or 0)
    if cap <= 0:
        return False
    return account.usage_summary()["today_usd"] >= cap


PROVIDER_OUTAGE = re.compile(
    r"upstream_(?:unavailable|busy|unreachable)|experiencing high (?:demand|load)|\boverloaded(?:_error)?\b|"
    r"\bat capacity\b|exceeded retry limit|stream disconnected|server-side issue, usually temporary|"
    r"temporarily limiting requests|temporary capacity issue|\brejected \(429\)|rate_limit_(?:exceeded|error)|"
    r"(?:status|API Error):?\s*(?:5\d\d|429)\b|"
    r"\b(?:5\d\d|429) (?:Internal Server Error|Bad Gateway|Service Unavailable|Gateway Time-?out|Too Many Requests)\b",
    re.I)


def is_upstream_outage(status: int, text: str) -> bool:
    if is_paced(status, text):
        return False
    return status in (502, 503, 504, 529) or bool(PROVIDER_OUTAGE.search(text or ""))


def is_plan_error(status: int, text: str) -> bool:
    return status == 402 and "paid_plan_required" in (text or "")


def is_budget_error(status: int, text: str) -> bool:
    t = (text or "").lower()
    if status == 503 or is_paced(status, text) or is_upstream_outage(status, text) \
            or is_plan_error(status, text):
        return False
    return status == 402 or "insufficient_balance" in t or "insufficient balance" in t \
        or "balance exhausted" in t or "budget exhausted" in t


def check_robot_limits(business_id: str | None = None, *, member: bool = False) -> None:
    """Before a call: the robots' master switch, the member's own daily caps, and — for a robot's call, never the member's (`member`) — the robot allowance's pace (Paced)."""
    from . import pacing, safety
    if not safety.setting("robots_enabled"):
        raise LLMError("Robots are switched off in Settings")
    reason = safety.spend_limit(business_id, member=member)
    if reason:
        if pacing.is_reason(reason):
            raise Paced(reason)
        raise LLMError(reason)


def _initiator(source: str, run_id: str | None, member: bool | None) -> str:
    from . import pacing
    if member:
        return "member"
    return pacing.initiator(source, pacing.run_of(run_id) if source not in pacing.MEMBER_SOURCES else None)


def _headers(key: str, source: str, business_id: str | None, run_id: str | None,
             initiator: str | None = None, product: str = "") -> dict[str, str]:
    from . import robot_models
    hub = robot_models.hub_headers(source, business_id, run_id, initiator=initiator)
    if hub and is_bot_product(product):
        hub = {**hub, BOT_PRODUCT_HEADER: BOT_PRODUCT}
    return {"Authorization": f"Bearer {key}", "User-Agent": config.USER_AGENT, **hub}


def _paced(r: Any) -> Paced:
    """The hub's refusal of the robot allowance as Paced: the hub's own words for the member (its `message`), the verdict it carried folded into the pace (pacing.note_refusal)."""
    from . import pacing
    retry = None
    try:
        hdr = r.headers.get("x-hub-resume-at") or ""
        retry = pacing._ts(hdr) if hdr else None
    except AttributeError:
        pass
    info = pacing.note_refusal(r.text, resume_at=retry)
    return Paced(info.get("message") or pacing.robot_reason() or f"{r.status_code}: {r.text[:300]}",
                 code=info.get("code"), resume_at=info.get("resume_at"))


def _text_only(messages: list[dict], model: str) -> list[dict]:
    if not any(isinstance(m.get("content"), list) for m in messages if isinstance(m, dict)):
        return messages
    from . import robot_models
    if robot_models.sees_images(model):
        return messages
    out = []
    for m in messages:
        c = m.get("content") if isinstance(m, dict) else None
        if isinstance(c, list):
            text = " ".join(str(p.get("text") or "") for p in c if isinstance(p, dict) and p.get("type") == "text")
            if any(isinstance(p, dict) and p.get("type") != "text" for p in c):
                text += " [a screenshot this model cannot see]"
            m = {**m, "content": text.strip()}
        out.append(m)
    return out


def chat(messages: list[dict], *, tools: list[dict] | None = None, tool_choice: Any = None,
         model: str | None = None, max_tokens: int = 2000, source: str = "supervisor",
         business_id: str | None = None, run_id: str | None = None, timeout: float = 120, tries: int = 3,
         member: bool | None = None, product: str = "", stand_in: Callable[[str], bool] | None = None) -> dict:
    """One chat completion, metered under `source`."""
    from . import robot_models
    bot = is_bot_product(product)
    who = _initiator(source, run_id, member)
    mine = who != "robot"
    if not bot:
        check_robot_limits(business_id, member=mine)
    base, key = endpoint()
    if not key:
        raise LLMError("no LLM credential: log in with a P34 key or set a DeepSeek key (Settings)")
    if not bot and local_cap_reached():
        raise BudgetExhausted("daily agent budget set in Settings is used up")
    model = model or robot_models.small_model()

    def body_for(m: str) -> dict[str, Any]:
        b: dict[str, Any] = {"model": m, "messages": _text_only(messages, m), "max_tokens": max_tokens}
        if robot_models.thinking(m):
            b["thinking"] = {"type": "disabled"}
        if tools:
            b["tools"] = tools
            b["tool_choice"] = tool_choice or "required"
        return b
    body = body_for(model)
    headers = _headers(key, source, business_id, run_id, who, product)
    last_err = ""
    attempt = 0
    started = time.time()
    while attempt < max(1, int(tries)):
        if not bot:
            check_robot_limits(business_id, member=mine)
        try:
            r = outbound.post(f"{base}/chat/completions", json=body, timeout=timeout, headers=headers)
        except httpx.HTTPError as e:
            last_err = f"network: {e}"
            attempt += 1
            if attempt < tries:
                time.sleep(2 * attempt)
            continue
        refused = _bot_refusal(r)
        if refused is not None:
            raise refused
        if r.status_code >= 400 and is_paced(r.status_code, r.text):
            raise _paced(r)
        if is_plan_error(r.status_code, r.text):
            fb = None if stand_in and not stand_in(robot_models.DEFAULT_SMALL) else robot_models.small_fallback(model)
            if not fb:
                raise PlanRequired(r.text[:400])
            model, body = fb, body_for(fb)
            continue
        if r.status_code >= 400 and is_budget_error(r.status_code, r.text):
            raise BudgetExhausted(r.text[:400])
        if r.status_code >= 500 or r.status_code == 429:
            last_err = f"{r.status_code}: {r.text[:300]}"
            attempt += 1
            if attempt < tries:
                time.sleep(3 * attempt)
            continue
        if r.status_code >= 400:
            raise LLMError(f"{r.status_code}: {r.text[:500]}")
        data = r.json()
        u = data.get("usage") or {}
        cached = int(u.get("prompt_cache_hit_tokens") or (u.get("prompt_tokens_details") or {}).get("cached_tokens") or 0)
        cost = record_usage(source, model, int(u.get("prompt_tokens") or 0), cached,
                            int(u.get("completion_tokens") or 0), business_id, run_id, charge=robot_models.charge_of(r))
        if bot and isinstance(data, dict):
            data["hcb_cost"] = cost
        llm_journal.record("chat", body, data, source=source, model=model, business_id=business_id, run_id=run_id,
                           started=started)
        return data
    raise LLMError(last_err or "LLM call failed")


def responses(body: dict, *, source: str, business_id: str | None = None, run_id: str | None = None,
              timeout: float = 240, member: bool | None = None, product: str = "",
              stop: Callable[[], bool] | None = None) -> dict:
    """POST /responses (non-streaming) on the active provider and meter it."""
    from . import robot_models
    bot = is_bot_product(product)
    who = _initiator(source, run_id, member)
    mine = who != "robot"
    if not bot:
        check_robot_limits(business_id, member=mine)
    base, key = endpoint()
    if not key:
        raise LLMError("no LLM credential: log in with a P34 key or set a DeepSeek key (Settings)")
    if not bot and local_cap_reached():
        raise BudgetExhausted("daily agent budget set in Settings is used up")
    model = body.get("model") or robot_models.small_model()
    body = {**body, "model": model, "stream": False}
    headers = _headers(key, source, business_id, run_id, who, product)
    last_err = ""
    started = time.time()
    for attempt in range(2):
        if attempt and stop is not None and stop():
            break
        if not bot:
            check_robot_limits(business_id, member=mine)
        try:
            r = outbound.post(f"{base}/responses", json=body, timeout=timeout, headers=headers)
        except httpx.HTTPError as e:
            last_err = f"network: {e}"
            time.sleep(2 * (attempt + 1))
            continue
        refused = _bot_refusal(r)
        if refused is not None:
            raise refused
        if r.status_code >= 400 and is_paced(r.status_code, r.text):
            raise _paced(r)
        if is_plan_error(r.status_code, r.text):
            raise PlanRequired(r.text[:400])
        if r.status_code >= 400 and is_budget_error(r.status_code, r.text):
            raise BudgetExhausted(r.text[:400])
        if r.status_code >= 500 or r.status_code == 429:
            last_err = f"{r.status_code}: {r.text[:300]}"
            time.sleep(3 * (attempt + 1))
            continue
        if r.status_code >= 400:
            raise LLMError(f"{r.status_code}: {r.text[:500]}")
        data = r.json()
        u = data.get("usage") or {}
        cached = int((u.get("input_tokens_details") or {}).get("cached_tokens") or 0)
        cost = record_usage(source, model, int(u.get("input_tokens") or 0), cached,
                            int(u.get("output_tokens") or 0), business_id, run_id, charge=robot_models.charge_of(r))
        if bot and isinstance(data, dict):
            data["hcb_cost"] = cost
        llm_journal.record("responses", body, data, source=source, model=model, business_id=business_id,
                           run_id=run_id, started=started)
        return data
    raise LLMError(last_err or "LLM call failed")


def tool(name: str, description: str, properties: dict, required: list[str] | None = None) -> dict:
    return {"type": "function", "function": {
        "name": name, "description": description,
        "parameters": {"type": "object", "properties": properties,
                       "required": required if required is not None else list(properties)}}}


def pick_action(system: str, user: str, tools: list[dict], *, source: str,
                business_id: str | None = None, run_id: str | None = None,
                max_tokens: int = 1500, tries: int = 3, timeout: float = 120) -> tuple[str, dict]:
    """Force exactly one tool call; returns (tool_name, arguments)."""
    data = chat([{"role": "system", "content": system}, {"role": "user", "content": user}],
                tools=tools, tool_choice="required", source=source, business_id=business_id,
                run_id=run_id, max_tokens=max_tokens, tries=tries, timeout=timeout)
    msg = (data.get("choices") or [{}])[0].get("message") or {}
    calls = msg.get("tool_calls") or []
    if not calls:
        raise LLMError(f"model returned no action: {(msg.get('content') or '')[:300]}")
    fn = calls[0].get("function") or {}
    try:
        args = json.loads(fn.get("arguments") or "{}")
    except ValueError:
        args = {"_raw": fn.get("arguments")}
    return fn.get("name") or "", args


def log_decision(business_id: str | None, who: str, name: str, args: dict, run_id: str | None = None) -> None:
    events.emit("supervisor", f"{who} → {name}", business_id=business_id, run_id=run_id,
                data={"action": name, "args": args})
