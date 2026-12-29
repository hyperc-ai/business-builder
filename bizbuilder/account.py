"""Who the user is and what this install can do."""
from __future__ import annotations

import time
from typing import Any

import httpx

from . import config, db, outbound, vault

_cache: dict[str, tuple[float, Any]] = {}


def p34_key() -> str:
    if config.EDITION == "cloud":
        k = config.read_secret_file(config.P34_KEY_FILE)
        if k:
            return k
    return vault.secret("__p34_key")


def byok_key() -> str:
    return vault.secret("__deepseek_byok")


def skipped() -> bool:
    return config.EDITION == "community" and not p34_key() and bool(db.get_setting("skip_login", False))


def logged_in() -> bool:
    return bool(p34_key()) or skipped()


FREE_PROBE_SECONDS = 600


def is_free_key(key: str | None = None) -> bool:
    """An UNADOPTED `free-` key: no account behind it, so no hub and no wallet."""
    k = p34_key() if key is None else key
    if not k or not k.startswith("free-"):
        return False
    return not _free_key_adopted(k)


def _free_key_adopted(key: str) -> bool:
    hit = _cache.get("free_adopted")
    if hit and hit[1][0] == key and time.time() - hit[0] < FREE_PROBE_SECONDS:
        return hit[1][1]
    last = bool(hit and hit[1][0] == key and hit[1][1])
    try:
        r = outbound.get(f"{config.P34_API_URL}/account/balance", timeout=8,
                         headers={"Authorization": f"Bearer {key}", "User-Agent": config.USER_AGENT})
        status = r.status_code
    except httpx.HTTPError:
        status = None
    if status == 200 or (status is not None and 400 <= status < 500):
        adopted, at = status == 200, time.time()
    else:
        adopted, at = last, time.time() - FREE_PROBE_SECONDS + 60
    _cache["free_adopted"] = (at, (key, adopted))
    return adopted


FREE_KEY_NOTE = ("Free key: robots need your own DeepSeek key; P34 fits limited to mock/validate and supported "
                 "playground markets; register for full P34.")


def llm_provider() -> str:
    """'hub' or 'byok'."""
    key = p34_key()
    if skipped() or not key or is_free_key(key):
        return "byok"
    return db.get_setting("llm_provider", "hub")


def capabilities() -> dict:
    key = p34_key()
    free = is_free_key(key)
    prov = llm_provider()
    caps = {
        "edition": config.EDITION,
        "logged_in": logged_in(),
        "skipped": skipped(),
        "key_type": (key.split("-", 1)[0] if key else None),
        "free_key": free,
        "p34": bool(key),
        "local_model": not bool(key),
        "hub": bool(key) and not free,
        "datagw": bool(config.DATAGW_URL) and config.EDITION == "cloud",
        "datagw_note": None,
        "markets_scope": "all" if key and not free else "public",
        "llm_provider": prov,
        "llm_ready": bool(key) if prov == "hub" else bool(byok_key()),
        "certified_identity": config.CERTIFIED_KEY_FILE.exists(),
        "register_url": config.REGISTER_URL,
    }
    if caps["datagw"]:
        try:
            from . import tier
            why = tier.datagw_refusal()
        except Exception:
            why = None
        if why:
            caps.update(datagw=False, datagw_note=why)
    caps["notes"] = []
    if caps["skipped"]:
        caps["notes"] += [
            "Local testing mode: only the public markets committed to the open-source repo are listed.",
            "No P34 access: fits are scored by a naive XGBoost regressor over your labelled trades "
            "(no menu structure, no portfolio sizing). Register to use P34-flash and P34 professional.",
            "HyperC scrapers and market-data sources are not available; the robots collect data "
            "with what your own machine can reach.",
            "Robots run on your own DeepSeek key (Settings → LLM provider).",
        ]
    elif config.EDITION == "community" and key:
        caps["notes"] += ["Community edition: data collection runs only while this computer is on."]
    if free:
        caps["notes"] += [FREE_KEY_NOTE]
    return caps


def _get(url: str, headers: dict, ttl: float, cache_key: str) -> Any:
    hit = _cache.get(cache_key)
    if hit and time.time() - hit[0] < ttl:
        return hit[1]
    r = outbound.get(url, headers={"User-Agent": config.USER_AGENT, **headers}, timeout=20)
    if r.status_code >= 400:
        raise RuntimeError(f"{r.status_code}: {r.text[:300]}")
    data = r.json()
    _cache[cache_key] = (time.time(), data)
    return data


def p34_balance(force: bool = False) -> dict | None:
    key = p34_key()
    if not key:
        return None
    if is_free_key(key):
        return {"error": "free key: no P34 wallet — register for full P34", "free_key": True}
    if force:
        _cache.pop("balance", None)
    try:
        return _get(f"{config.P34_API_URL}/account/balance", {"Authorization": f"Bearer {key}"},
                    60, "balance")
    except Exception as e:
        return {"error": str(e)}


def hub_account(force: bool = False) -> dict | None:
    """LLM usage + budget verdict from the hub (None for BYOK / offline / a free key)."""
    key = p34_key()
    if not key or is_free_key(key):
        return None
    if force:
        _cache.pop("hub_account", None)
    try:
        return _get(f"{config.HUB_URL}/v1/account", {"Authorization": f"Bearer {key}"}, 60, "hub_account")
    except Exception as e:
        return {"error": str(e)}


def forget_tier() -> None:
    _cache.pop("balance", None)
    _cache.pop("hub_account", None)


def usage_summary() -> dict:
    day = time.time() - 86400
    week = time.time() - 7 * 86400
    unit = "usd" if llm_provider() == "byok" else "credits"
    rows = db.q("SELECT source, SUM(tokens_in) ti, SUM(tokens_cached) tc, SUM(tokens_out) tout, "
                "SUM(cost_usd) usd FROM usage WHERE ts>? AND source!='image' AND source NOT LIKE 'bot.%' AND (unit IS NULL OR unit=?) "
                "GROUP BY source", (week, unit))
    today = db.q1("SELECT SUM(cost_usd) usd, SUM(tokens_in+tokens_out) tok FROM usage WHERE ts>? AND source NOT IN ('senior', 'image') "
                  "AND source NOT LIKE 'bot.%' AND (unit IS NULL OR unit=?)", (day, unit)) or {}
    return {
        "today_usd": round(today.get("usd") or 0.0, 4),
        "today_tokens": int(today.get("tok") or 0),
        "week": {r["source"]: {"tokens_in": r["ti"], "tokens_cached": r["tc"], "tokens_out": r["tout"],
                               "usd": round(r["usd"] or 0, 4)} for r in rows},
    }
