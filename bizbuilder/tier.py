from __future__ import annotations

import datetime
import hashlib
import math
import os
import threading
import time
from typing import Any

from . import account
from . import builder_invites as _invites

REFRESH_S = 60
STALE_S = 900

KINDS = ("naive", "minimal", "full")
CAPS = ("big_models", "paid_robot_models", "partner_fits", "datagw")
LIMITS = ("robot_credits_per_day", "fit_burst", "fit_refill_days", "api_credits_per_month", "data_quota_mb",
          "tier_invites", "weekly_credits",
          "bot_requests_per_week", "bot_credits_per_week", "bot_min_every_s", "bot_deep")
BOT_LIMITS = LIMITS[-4:]
BOT_PLANS = ("bot8", "bot15", "bot29")
BIG_MODELS = ("off", "allowance", "on")
OPTIONAL_CAPS = ("autopilot", "builder_direct")

WORDS = {
    "card_title": "Your plan's limits",
    "unread": "Your plan's limits could not be read just now — HyperC did not answer. They show again by themselves.",
    "data": "Business data: up to {data} for all your businesses together.",
    "invites": None, "invites_wait": None,
    "meters": "Your plan today",
    "datagw_plan": ("HyperC's scrapers and data archive (datagw) are not part of your plan ({plan}) — robots collect "
                    "with web search, public sources and their browser instead."),
    "datagw_host": ("HyperC's scrapers and data archive (datagw) are not reachable from this workspace — robots collect "
                    "with web search, public sources and their browser instead."),
    "datagw_robot": ("HyperC's scrapers plane (datagw) is not part of the member's plan on this workspace — its "
                     "address refuses every call. Do not retry: use `hcb web search`, public sources or the browser."),
    "datagw_search": "not part of the plan",
}

WORDS["invites"], WORDS["invites_wait"] = _invites.WORDS["pill"], _invites.WORDS["wait"]

_lock = threading.Lock()
_state: dict[str, Any] = {"key": "", "hub": None, "hub_at": 0.0, "wallet": None, "wallet_at": 0.0, "at": 0.0,
                          "account": False}
_bg: dict[str, Any] = {"thread": None, "last": 0.0}



def _num(v: Any, *, low: float | None = 0.0) -> float | None:
    if isinstance(v, bool) or not isinstance(v, (int, float)):
        return None
    f = float(v)
    if not math.isfinite(f) or (low is not None and f < low):
        return None
    return f


def _int(v: Any) -> int | None:
    f = _num(v)
    return int(f) if f is not None and f == int(f) else None


def _bool(v: Any) -> bool | None:
    return v if isinstance(v, bool) else None


def _str(v: Any, n: int = 200) -> str | None:
    return v.strip()[:n] if isinstance(v, str) and v.strip() else None


def _words(v: Any) -> dict:
    return {k[:40]: w[:600] for k, w in v.items() if isinstance(k, str) and isinstance(w, str)} \
        if isinstance(v, dict) else {}


def _burst(v: Any) -> dict | None:
    """`fit_burst`: {naive, minimal, full} counts (a null kind: not counted); anything else None."""
    if not isinstance(v, dict):
        return None
    return {k: _int(v.get(k)) for k in KINDS}


def _count(v: Any) -> int | None:
    if isinstance(v, str):
        try:
            v = float(v.strip())
        except ValueError:
            return None
    f = _num(v)
    return int(math.floor(f)) if f is not None else None


def _amount(v: Any) -> float | None:
    if isinstance(v, str):
        try:
            v = float(v.strip())
        except ValueError:
            return None
    return _num(v)


def _flag(v: Any) -> bool | None:
    if isinstance(v, bool):
        return v
    if isinstance(v, (int, float)) and v in (0, 1):
        return bool(v)
    if isinstance(v, str) and v.strip().lower() in ("true", "false", "1", "0", "yes", "no"):
        return v.strip().lower() in ("true", "1", "yes")
    return None


def _bot_limits(v: dict) -> dict:
    """HyperC Bot's figures among a peer's limits, only those it sent and could be read."""
    got = {"bot_requests_per_week": _count(v.get("bot_requests_per_week")),
           "bot_credits_per_week": _amount(v.get("bot_credits_per_week")),
           "bot_min_every_s": _amount(v.get("bot_min_every_s")), "bot_deep": _flag(v.get("bot_deep"))}
    return {k: x for k, x in got.items() if x is not None}


def _limits(v: Any) -> dict:
    v = v if isinstance(v, dict) else {}
    return {"robot_credits_per_day": _num(v.get("robot_credits_per_day")), "fit_burst": _burst(v.get("fit_burst")),
            "fit_refill_days": _num(v.get("fit_refill_days")),
            "api_credits_per_month": _num(v.get("api_credits_per_month")),
            "data_quota_mb": _int(v.get("data_quota_mb")), "tier_invites": _int(v.get("tier_invites")),
            "weekly_credits": _num(v.get("weekly_credits")), **_bot_limits(v)}


def _bot_block(v: Any) -> dict:
    if not isinstance(v, dict):
        return {}
    out = _bot_limits({"bot_requests_per_week": v.get("requests_per_week"),
                       "bot_credits_per_week": v.get("credits_per_week"),
                       "bot_min_every_s": v.get("min_every_s"), "bot_deep": v.get("deep")})
    bd = _flag(v.get("builder_direct"))
    if bd is not None:
        out["builder_direct"] = bd
    return out


def _builder_direct(caps: dict, *sources: Any) -> dict:
    """`builder_direct` from the caps, else from a peer's limits (it is a console tier_limits key)."""
    if "builder_direct" not in caps:
        for src in sources:
            bd = _flag(src.get("builder_direct")) if isinstance(src, dict) else None
            if bd is not None:
                caps["builder_direct"] = bd
                break
    return caps


def _caps(v: Any) -> dict:
    v = v if isinstance(v, dict) else {}
    big = v.get("big_models")
    out = {"big_models": big if big in BIG_MODELS else None, "paid_robot_models": _bool(v.get("paid_robot_models")),
           "partner_fits": _bool(v.get("partner_fits")), "datagw": _bool(v.get("datagw"))}
    for k in OPTIONAL_CAPS:
        if _bool(v.get(k)) is not None:
            out[k] = v[k]
    return out


def tier_block(v: Any) -> dict | None:
    """The hub's TierBlock checked field by field — None without a plan code."""
    if not isinstance(v, dict) or not _str(v.get("plan"), 32):
        return None
    return {"plan": _str(v.get("plan"), 32), "title": _str(v.get("title"), 120), "builder": _bool(v.get("builder")),
            "caps": _builder_direct(_caps(v.get("caps")), v.get("limits")), "limits": _limits(v.get("limits")),
            "source": _str(v.get("source"), 32)}


VERDICT_NUMS = ("allowance", "robot_share", "line", "hysteresis", "spent", "spent_robot", "spent_member", "reserved")
VERDICT_BOOLS = ("robots_ok", "members_ok", "paced", "lifted")
VERDICT_STRS = ("plan", "title", "day", "day_start", "resets_at", "resume_at", "lifted_by", "read_at")


def verdict(v: Any) -> dict | None:
    """The hub's robot allowance Verdict checked field by field — None unless its mode is enforce/report and it says the day's allowance."""
    if not isinstance(v, dict) or v.get("mode") not in ("enforce", "report") or _num(v.get("allowance")) is None:
        return None
    out: dict[str, Any] = {"version": _int(v.get("version")), "mode": v["mode"]}
    out.update({k: _num(v.get(k)) for k in VERDICT_NUMS})
    out.update({k: _bool(v.get(k)) for k in VERDICT_BOOLS})
    out.update({k: _str(v.get(k), 120) for k in VERDICT_STRS})
    out["words"] = _words(v.get("words"))
    out["carry"] = _carry(v.get("carry"))
    return out


def _carry(v: Any) -> dict | None:
    if not isinstance(v, dict) or _num(v.get("rate_day")) is None or _num(v.get("capacity")) is None:
        return None
    return {"days": _num(v.get("days")), "rate_day": _num(v.get("rate_day")), "capacity": _num(v.get("capacity")),
            "level": _num(v.get("level"), low=None)}


def builder_invites(v: Any) -> dict | None:
    """`/v1/account.builder_invites` checked — None without `enabled` and `left`."""
    if not isinstance(v, dict) or _bool(v.get("enabled")) is None or _int(v.get("left")) is None:
        return None
    return {"enabled": v["enabled"], "left": _int(v["left"]), "granted": _int(v.get("granted")),
            "used": _int(v.get("used")), "waiting_for_workspace": bool(v.get("waiting_for_workspace"))}


def fit_window(v: Any) -> dict | None:
    if not isinstance(v, dict) or _bool(v.get("limited")) is None:
        return None
    kinds = {}
    for k in KINDS:
        e = (v.get("kinds") or {}).get(k) if isinstance(v.get("kinds"), dict) else None
        if isinstance(e, dict):
            kinds[k] = {"used": _int(e.get("used")) or 0, "pending": _int(e.get("pending")) or 0,
                        "limit": _int(e.get("limit")), "left": _int(e.get("left")), "label": _str(e.get("label"), 80)}
    return {"tier": _str(v.get("tier"), 32), "tier_title": _str(v.get("tier_title"), 120), "limited": v["limited"],
            "refill_days": _num(v.get("refill_days")), "window_open": bool(v.get("window_open")),
            "window_start": _str(v.get("window_start"), 64), "resets_at": _str(v.get("resets_at"), 64),
            "kinds": kinds, "summary": _str(v.get("summary"), 600)}


def tier_summary(v: Any) -> dict | None:
    if not isinstance(v, dict) or not _str(v.get("plan"), 32):
        return None
    caps = v.get("capabilities") if isinstance(v.get("capabilities"), dict) else {}
    lines = v.get("lines") if isinstance(v.get("lines"), dict) else {}
    bot = _bot_block(v.get("bot"))
    return {"plan": _str(v.get("plan"), 32), "title": _str(v.get("title"), 120),
            "limits": {**_limits(v), **{k: x for k, x in bot.items() if k in BOT_LIMITS}},
            "caps": _builder_direct(_caps(caps), v, bot), "builder": _bool(caps.get("business_builder")),
            "monthly_grant": _num(v.get("monthly_grant")),
            "trial_expires_at": _str(v.get("trial_expires_at"), 64),
            "short": _str(v.get("short"), 300),
            "lines": {k: _str(lines.get(k), 600) for k in ("allowance", "fits", "workspace")}}


def _plan_credits(v: Any) -> dict | None:
    if not isinstance(v, dict):
        return None
    return {"mode": _str(v.get("mode"), 16), "weekly": _num(v.get("weekly")), "used": _num(v.get("used")),
            "left": _num(v.get("left")), "replenishes_at": _str(v.get("replenishes_at"), 64),
            "accumulates": _bool(v.get("accumulates")), "lapses": _bool(v.get("lapses")),
            "lapse_from": _str(v.get("lapse_from"), 64)}


def accounts(w: Any) -> dict | None:
    if not isinstance(w, dict):
        return None
    a = w.get("accounts") if isinstance(w.get("accounts"), dict) else {}
    p = a.get("plan") if isinstance(a.get("plan"), dict) else (
        w.get("plan_account") if isinstance(w.get("plan_account"), dict) else None)
    c = a.get("accumulating") if isinstance(a.get("accumulating"), dict) else (
        w.get("accumulating_account") if isinstance(w.get("accumulating_account"), dict) else None)
    if p is None and c is None:
        return None
    return {"plan": {"left": _num(p.get("left")), "cap": _num(p.get("cap")),
                     "refills_at": _str(p.get("refills_at"), 64), "lapses": _bool(p.get("lapses")),
                     "lapse_from": _str(p.get("lapse_from"), 64),
                     "market_usable": _bool(p.get("market_usable"))} if p else None,
            "accumulating": _num(c.get("balance"), low=None) if c else None}


def two_accounts(wallet: Any = None) -> bool:
    if wallet is None:
        return _two(cached().get("wallet") or {})
    if not isinstance(wallet, dict):
        return False
    return _two({"accounts": accounts(wallet), "plan_credits": _plan_credits(wallet.get("plan_credits"))})


def _two(wal: dict) -> bool:
    """two_accounts() of a checked wallet part (_wallet_part's `accounts` and `plan_credits`)."""
    return wal.get("accounts") is not None or (wal.get("plan_credits") or {}).get("accumulates") is False


MONTHS = ("January", "February", "March", "April", "May", "June", "July", "August", "September", "October",
          "November", "December")


def _instant(iso: Any) -> datetime.datetime | None:
    if not isinstance(iso, str) or "-" not in iso:
        return None
    try:
        t = datetime.datetime.fromisoformat(iso.strip().replace("Z", "+00:00"))
    except ValueError:
        return None
    return (t if t.tzinfo else t.replace(tzinfo=datetime.timezone.utc)).astimezone(datetime.timezone.utc)


def long_date(t: datetime.datetime) -> str:
    return f"{t.day} {MONTHS[t.month - 1]} {t.year}"


def plan_rule(wallet: Any = None) -> dict:
    if wallet is None:
        wal = cached().get("wallet") or {}
        return _rule(wal.get("accounts"), wal.get("plan_credits"))
    if not isinstance(wallet, dict):
        return _rule(None, None)
    return _rule(accounts(wallet), _plan_credits(wallet.get("plan_credits")))


def _rule(acc: dict | None, pc: dict | None) -> dict:
    """plan_rule() of checked parts (accounts(), _plan_credits())."""
    ap, pc = (acc or {}).get("plan") or {}, pc or {}
    lapses = ap.get("lapses")
    if lapses is None:
        lapses = pc.get("lapses")
    if lapses is None and pc.get("accumulates") is not None:
        lapses = not pc["accumulates"]
    lapse_from = ap.get("lapse_from") or pc.get("lapse_from")
    out = {"rule": None, "lapse_from": lapse_from, "until": None}
    if lapses is None:
        return out
    if lapses:
        return {**out, "rule": "lapse"}
    at, refill = _instant(lapse_from), _instant(ap.get("refills_at") or pc.get("replenishes_at"))
    if at is not None and (refill is None or at >= refill):
        return {**out, "rule": "roll_until", "until": long_date(at)}
    return {**out, "rule": "roll"}


def _hub_part(d: dict) -> dict:
    bot = d.get("bot") if isinstance(d.get("bot"), dict) else {}
    return {"tier": tier_block(d.get("tier")), "robot_allowance": verdict(d.get("robot_allowance")),
            "builder_invites": builder_invites(d.get("builder_invites")),
            "bot_plan": _bot_block(bot.get("plan"))}


def _wallet_part(w: dict) -> dict:
    return {"plan": _str(w.get("plan"), 32), "balance": _num(w.get("balance"), low=None),
            "available": _num(w.get("available"), low=None), "monthly_grant": _num(w.get("monthly_grant")),
            "plan_credits": _plan_credits(w.get("plan_credits")), "fit_window": fit_window(w.get("fit_window")),
            "tier": tier_summary(w.get("tier")), "invite_backed": _bool(w.get("invite_backed")),
            "accounts": accounts(w)}



def _fingerprint(key: str) -> str:
    return hashlib.sha256(key.encode()).hexdigest()[:16] if key else ""


def _has_account(key: str) -> bool:
    return bool(key) and not account.is_free_key(key)


def _key() -> tuple[str, bool]:
    key = account.p34_key()
    fp = _fingerprint(key)
    with _lock:
        if _state["key"] != fp:
            _state.update(key=fp, hub=None, hub_at=0.0, wallet=None, wallet_at=0.0, account=False)
    return fp, _has_account(key)


def absorb(hub: Any = None, wallet: Any = None, *, fp: str | None = None) -> None:
    try:
        cur, has = _key()
        if fp is not None and fp != cur:
            return
        now = time.time()
        with _lock:
            if not has:
                _state.update(at=now, account=False, hub=None, hub_at=0.0, wallet=None, wallet_at=0.0)
                return
            _state.update(at=now, account=True)
            if isinstance(hub, dict) and not hub.get("error"):
                _state.update(hub=_hub_part(hub), hub_at=now)
            if isinstance(wallet, dict) and not wallet.get("error"):
                _state.update(wallet=_wallet_part(wallet), wallet_at=now)
    except Exception:
        pass


def absorb_verdict(raw: Any) -> bool:
    """Fold in the robot allowance Verdict a hub refusal carried (`error.allowance` — pacing.note_refusal): the hub's newest word on the pace, no network."""
    v = verdict(raw)
    if v is None:
        return False
    try:
        _cur, has = _key()
        if not has:
            return False
        with _lock:
            hub = dict(_state.get("hub") or {"tier": None, "robot_allowance": None, "builder_invites": None})
            hub["robot_allowance"] = v
            _state.update(hub=hub, account=True)
        return True
    except Exception:
        return False


def absorb_fit_window(raw: Any) -> bool:
    fw = fit_window(raw)
    if fw is None:
        return False
    try:
        _cur, has = _key()
        if not has:
            return False
        with _lock:
            wal = dict(_state.get("wallet") or {k: None for k in ("plan", "balance", "available", "monthly_grant",
                                                                    "plan_credits", "tier", "invite_backed",
                                                                    "accounts")})
            wal["fit_window"] = fw
            _state.update(wallet=wal, account=True)
        return True
    except Exception:
        return False


def absorb_invites(raw: Any) -> bool:
    bi = builder_invites(raw)
    if bi is None:
        return False
    try:
        _cur, has = _key()
        if not has:
            return False
        with _lock:
            hub = dict(_state.get("hub") or {"tier": None, "robot_allowance": None, "builder_invites": None})
            hub["builder_invites"] = bi
            _state.update(hub=hub, account=True)
        return True
    except Exception:
        return False


def refresh(force: bool = False) -> dict:
    try:
        fp, has = _key()
        hub = wallet = None
        if has:
            if force:
                account.forget_tier()
            hub, wallet = account.hub_account(), account.p34_balance()
        absorb(hub, wallet, fp=fp)
    except Exception:
        pass
    return cached()


def cached() -> dict:
    """The last read (a copy), no network."""
    with _lock:
        return dict(_state)


def forget() -> None:
    with _lock:
        _state.update(key="", hub=None, hub_at=0.0, wallet=None, wallet_at=0.0, at=0.0, account=False)
        _bg["last"] = 0.0
    account.forget_tier()


def view(st: dict | None = None) -> dict:
    st = cached() if st is None else st
    hub = st.get("hub") or {}
    wal = st.get("wallet") or {}
    block, summ = hub.get("tier"), wal.get("tier")
    base = block or summ or {}
    limits = dict((block or {}).get("limits") or {k: None for k in LIMITS})
    for k, v in ((summ or {}).get("limits") or {}).items():
        if limits.get(k) is None:
            limits[k] = v
    caps = dict((block or {}).get("caps") or {k: None for k in CAPS})
    for k, v in ((summ or {}).get("caps") or {}).items():
        if caps.get(k) is None:
            caps[k] = v
    for k, v in (hub.get("bot_plan") or {}).items():
        if k == "builder_direct":
            caps[k] = v
        elif v is not None:
            limits[k] = v
    builder = (block or {}).get("builder")
    if builder is None:
        builder = (summ or {}).get("builder")
    lines = (summ or {}).get("lines")
    newest = max(float(st.get("hub_at") or 0.0), float(st.get("wallet_at") or 0.0))
    wallet = {k: wal.get(k) for k in ("plan", "balance", "available", "monthly_grant", "plan_credits",
                                      "accounts")} if wal else None
    return {"known": bool(base), "from": "hub" if block else "p34" if summ else None,
            "source": (block or {}).get("source"),
            "plan": base.get("plan"),
            "title": ((summ or {}).get("title") if (summ or {}).get("trial_expires_at") and wal.get("invite_backed") is False
                      and base.get("plan") == "invite" else base.get("title") or (summ or {}).get("title")),
            "builder": builder,
            "trial_expires_at": (summ or {}).get("trial_expires_at"),
            "caps": caps, "limits": limits,
            "lines": lines if lines and any(lines.values()) else None,
            "robot_allowance": hub.get("robot_allowance"), "builder_invites": hub.get("builder_invites"),
            "fit_window": wal.get("fit_window"), "invite_backed": wal.get("invite_backed"), "wallet": wallet,
            "two_accounts": _two(wal), "plan_rule": _rule(wal.get("accounts"), wal.get("plan_credits")),
            "read_at": {"hub": st.get("hub_at") or None, "p34": st.get("wallet_at") or None},
            "stale": bool(newest) and time.time() - newest > STALE_S}


def plan_code() -> str | None:
    try:
        st = cached()
    except Exception:
        return None
    hub, wal = st.get("hub") or {}, st.get("wallet") or {}
    for code in ((hub.get("tier") or {}).get("plan"), (wal.get("tier") or {}).get("plan"), wal.get("plan")):
        if isinstance(code, str) and code.strip():
            return code.strip().lower()
    return None


def bot_plan() -> bool:
    return plan_code() in BOT_PLANS


def capability(name: str) -> Any:
    v = view()
    return v["builder"] if name == "builder" else v["caps"].get(name)



def _n(v: float) -> str:
    return f"{v:.2f}".rstrip("0").rstrip(".") if v != int(v) else f"{int(v):,}"


def data_size(mb: int) -> str:
    if mb >= 1024:
        return f"{_n(round(mb / 1024, 1))} GB"
    return f"{mb} MB"


def boot() -> dict:
    """The bootstrap's `tier` — from the cache, never the network."""
    v = view()
    return {"known": v["known"], "plan": v["plan"], "title": v["title"], "builder": v["builder"]}


def usage_view(guest: bool = False) -> dict:
    from . import data_quota, fit_burst, pacing
    v = view()
    return {"known": v["known"], "plan": v["plan"], "title": v["title"], "stale": v["stale"],
            "heading": WORDS["meters"],
            "robots": _quiet(pacing.meter), "fits": _quiet(fit_burst.meter), "data": _quiet(data_quota.meter),
            "invites": None if guest else _quiet(_invites.pill)}


def _fits_meter() -> dict | None:
    from . import fit_burst
    return fit_burst.meter()


def _quiet(fn) -> Any:
    try:
        return fn()
    except Exception:
        return None


def _hub_has_tiers() -> bool:
    """The hub says it has tiers (/health.features `tiers`) — from the cached /health only, never the network."""
    try:
        from . import hub_store
        v = hub_store.features(ask=False).get("tiers")
    except Exception:
        return False
    return bool(v) and not (isinstance(v, str) and v.strip().lower() in ("off", "0", "false", "no", "none"))


def settings_words() -> dict:
    from . import safety
    st = cached()
    v = view(st)
    out = {"show": v["known"] or (bool(st.get("account")) and _hub_has_tiers()), "known": v["known"],
           "title": WORDS["card_title"], "plan": v["title"] or v["plan"], "lines": [], "note": None, "invites": None,
           "meters": WORDS["meters"]}
    if not v["known"]:
        out["note"] = WORDS["unread"] if out["show"] else None
        return out
    lim, lines = v["limits"], out["lines"]
    if v.get("trial_expires_at") and v.get("invite_backed") is False and v["plan"] == "invite":
        summary = ((st.get("wallet") or {}).get("tier") or {})
        if summary.get("short"):
            lines.append(summary["short"])
    if v["lines"]:
        lines += [x for x in (v["lines"].get("allowance"), v["lines"].get("fits"), v["lines"].get("workspace")) if x]
    from . import pacing
    va = v["robot_allowance"]
    from . import robot_budget
    if (va and va["mode"] == "enforce") or robot_budget.active():
        lines += pacing.settings_lines(float(safety.setting("daily_llm_usd_total") or 0))
    elif not v["lines"] and lim["robot_credits_per_day"]:
        lines.append(pacing.WORDS["plan_plain"].format(allowance=_n(lim["robot_credits_per_day"])))
    if not v["lines"] and lim["data_quota_mb"]:
        lines.append(WORDS["data"].format(data=data_size(lim["data_quota_mb"])))
    fw = v["fit_window"]
    if fw and fw["limited"] and fw["summary"] and not _quiet(_fits_meter):
        lines.append(fw["summary"])
    if v["caps"].get("datagw") is False:
        lines.append(WORDS["datagw_plan"].format(plan=v["title"] or v["plan"]))
    bi = v["builder_invites"]
    if bi and bi["enabled"]:
        out["invites"] = _quiet(_invites.pill)
        if not out["invites"]:
            lines.append(_invites.settings_line(bi))
    return out



def _host_datagw() -> bool | None:
    try:
        from . import host_info
        st = host_info.storage()
        return st.get("datagw") if st else None
    except Exception:
        return None


def datagw_refusal() -> str | None:
    try:
        v = view()
    except Exception:
        v = {"caps": {}}
    if (v.get("caps") or {}).get("datagw") is False:
        return WORDS["datagw_plan"].format(plan=v.get("title") or v.get("plan") or "")
    if _host_datagw() is False:
        return WORDS["datagw_host"]
    return None


def datagw_robot() -> str | None:
    """The robots' words for the same (agent_api's `datagw`, the caps line of their instructions) — None when it may be used."""
    return WORDS["datagw_robot"] if datagw_refusal() else None



PLAN_HEADER = "\n\n## Data storage and plan allowances now\n"


def plan_view() -> dict:
    """GET /api/plan-limits (any caller, read only): the tier (no wallet figures), the meters and Settings' card."""
    from . import data_quota, fit_burst, pacing
    v = {k: x for k, x in view().items() if k not in ("wallet",)}
    return {"tier": v, "robots": _quiet(pacing.meter), "fits": _quiet(fit_burst.meter), "data": _quiet(data_quota.meter),
            "invites": _quiet(_invites.pill), "data_storage": _quiet(data_quota.view), "words": _quiet(settings_words)}


def robot_plan(b: dict | None = None) -> dict:
    from . import data_quota, fit_burst, pacing
    v = view()

    def line(fn, *a) -> str:
        try:
            return fn(*a)
        except Exception:
            return "unknown"
    return {"tier": v["plan"] or "unknown", "title": v["title"] or None,
            "data_storage": line(data_quota.robot_view, b), "robot_allowance": line(pacing.robot_view),
            "p34_fits": line(fit_burst.robot_view)}


def prompt_lines(b: dict | None = None) -> list[str]:
    from . import data_quota, fit_burst, pacing
    out: list[str] = []
    try:
        out += data_quota.prompt_lines(b)
    except Exception:
        pass
    for fn, none in ((pacing.robot_view, pacing.WORDS["robot_view_none"]),
                     (fit_burst.robot_view, fit_burst.WORDS["robot_view_none"])):
        try:
            line = fn()
        except Exception:
            continue
        if line and line != none:
            out.append(line)
    return out


def prompt_block(b: dict | None = None) -> str:
    lines = prompt_lines(b)
    return PLAN_HEADER + "\n".join(lines) if lines else ""


def attach(run: dict, b: dict | None) -> dict:
    try:
        if not b or run.get("kind") not in ("main", "subtask"):
            return run
        prompt = run.get("prompt") or ""
        i = prompt.find(PLAN_HEADER)
        cut = prompt
        if i >= 0:
            j = prompt.find("\n\n## ", i + len(PLAN_HEADER))
            cut = prompt[:i] + (prompt[j:] if j >= 0 else "")
        block = prompt_block(b)
        if not block and cut == prompt:
            return run
        from . import db
        fields = {"prompt": cut + block}
        db.update("runs", "id", run["id"], fields)
        return {**run, **fields}
    except Exception as e:
        from . import events
        events.emit("error", f"adding the plan's limits to the run failed: {e}", run_id=run.get("id"),
                    business_id=run.get("business_id"))
        return run



def _enabled() -> bool:
    return os.environ.get("HCB_TIER_REFRESH", "on").strip().lower() != "off"


def tick() -> None:
    if not _enabled():
        return
    t = _bg["thread"]
    if t is not None and t.is_alive():
        return
    now = time.time()
    if now - _bg["last"] < REFRESH_S:
        return
    _bg["last"] = now
    _bg["thread"] = threading.Thread(target=_refresh_bg, daemon=True, name="tier-refresh")
    _bg["thread"].start()


def _refresh_bg() -> None:
    refresh()
    try:
        from . import hub_store
        if hub_store.key():
            hub_store.health_state()
    except Exception:
        pass
