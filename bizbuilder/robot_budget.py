from __future__ import annotations

import os
import statistics
import threading
import time
from typing import Any

from . import db

DAY_S = 86400.0
STATE_KEY = "robot_budget_state"
SETTING = "robot_budget"
CARRY_DAYS = 7.0
PAYG_SPREAD_DAYS = 30.0
BUSINESS_SHARE = 0.5
START_MIN_SHARE = 0.05
START_MAX_SHARE = 0.5
TYPICAL_LOOKBACK_S = 14 * DAY_S
TYPICAL_TTL_S = 600.0
PERSIST_S = 60.0
STALE_RATE_S = 3 * DAY_S
SHARE_DEFAULT = 0.8

HEAD = "robots wait for the robot budget to refill"
WORDS = {
    "reason": HEAD + " ({level} of {capacity} credits left, refilling {rate} a day) — robots continue at about "
                     "{resume} UTC",
    "business": ("this business used its share of the robot budget ({spent} of {cap} credits in 24 hours — at most "
                 "half of what the budget holds) — its robots continue when the 24 hours let them; a daily limit"),
    "notice": ("“{name}”: robots wait for the robot budget to refill ({rate} credits a day: {source}; up to a week's "
               "worth carries over). They continue at about {resume} UTC by themselves; data collection goes on."),
    "src_plan": "your plan's {plan} a day",
    "src_payg": "your {balance} pay-as-you-go tokens spread over {days} days",
    "label": "Robot budget",
    "right": "{pct} % left",
    "right_held": "refilling",
    "sub": "{level} of {capacity} credits · refills {rate} a day",
    "sub_held": "{level} of {capacity} credits · robots continue at about {resume} UTC",
    "tip": ("Robots draw on a budget that refills all the time — {rate} credits a day: {source}. Up to a week's worth "
            "carries over, so a busy day can use what quiet days saved; the more pay-as-you-go tokens, the faster it "
            "refills. When it is empty robots pause and continue by themselves as it refills; data collection goes "
            "on. One business takes at most half of it in a day."),
    "robot_view": ("Robot budget: {level} of {capacity} credits left, refilling {rate} a day — spend it on what moves "
                   "the business; when it is empty your calls are refused: end the step with `hcb done`, the app "
                   "continues it later."),
    "robot_view_held": ("Robot budget: empty ({level} of {capacity} credits) — robots continue at about {resume} UTC; "
                        "end the step with `hcb done`."),
    "settings": ("Robot budget: {rate} credits a day ({source}), refilling all the time; up to a week's worth "
                 "({capacity} credits) carries over. Your daily caps below are off unless you set them — set, they "
                 "only lower it."),
}

_lock = threading.Lock()
_typical: dict[str, Any] = {"at": 0.0, "v": None}
_memo: dict[str, Any] = {"at": -1.0, "v": None}


def clock() -> float:
    from . import pacing
    return pacing.clock()


def _n(v: float) -> str:
    v = float(v)
    return f"{v:.2f}".rstrip("0").rstrip(".") if abs(v) < 100 else f"{v:,.0f}"


def _hm(ts: float | None) -> str:
    from . import pacing
    return pacing._hm(ts)


def _on() -> bool:
    if os.environ.get("HCB_ROBOT_BUDGET", "").lower() == "off":
        return False
    v = db.get_setting(SETTING, None)
    return v is None or bool(v)


def _payg_days() -> float:
    try:
        d = float(db.get_setting("robot_budget_payg_days", None) or PAYG_SPREAD_DAYS)
    except (TypeError, ValueError):
        d = PAYG_SPREAD_DAYS
    return d if d >= 1 else PAYG_SPREAD_DAYS


def _balance(wallet: dict | None) -> float:
    """The pay-as-you-go tokens: the accumulating account when the console splits the wallet, else `balance`."""
    if not isinstance(wallet, dict):
        return 0.0
    acc = (wallet.get("accounts") or {}).get("accumulating") if isinstance(wallet.get("accounts"), dict) else None
    v = acc if isinstance(acc, (int, float)) else wallet.get("balance")
    return max(float(v), 0.0) if isinstance(v, (int, float)) and not isinstance(v, bool) else 0.0


def _read_rates() -> dict | None:
    """The rates from the tier as last read (no network) — None when neither the plan nor a balance is known."""
    from . import account, tier
    if account.llm_provider() != "hub":
        return None
    v = tier.view()
    plan_day = None
    va = v.get("robot_allowance")
    if va and va.get("mode") in ("enforce", "report") and (va.get("allowance") or 0) > 0:
        share = float(va["robot_share"]) if va.get("robot_share") is not None else SHARE_DEFAULT
        plan_day = float(va["allowance"]) * share
    elif (v.get("limits") or {}).get("robot_credits_per_day"):
        plan_day = float(v["limits"]["robot_credits_per_day"]) * SHARE_DEFAULT
    if plan_day is None:
        return None
    balance = _balance(v.get("wallet"))
    payg_day = balance / _payg_days()
    rate = (plan_day or 0.0) + payg_day
    if rate <= 0:
        return None
    return {"plan_day": plan_day, "payg_day": payg_day, "balance": balance, "rate_day": rate,
            "capacity": CARRY_DAYS * rate}


def rates(now: float | None = None) -> dict | None:
    """The budget's rates now — the tier's, else the last ones stored (STALE_RATE_S), else None (not active)."""
    if not _on():
        return None
    now = clock() if now is None else now
    try:
        r = _read_rates()
    except Exception:
        r = None
    if r is not None:
        return r
    st = db.get_setting(STATE_KEY, None) or {}
    try:
        from . import account, tier
        if account.llm_provider() != "hub":
            return None
        v = tier.view()
        if (v.get("read_at") or {}).get("hub") and not v.get("stale"):
            return None
    except Exception:
        return None
    if st.get("rate_day") and now - float(st.get("rate_at") or 0) <= STALE_RATE_S:
        rate = float(st["rate_day"])
        return {"plan_day": float(st.get("plan_day") or 0.0), "payg_day": float(st.get("payg_day") or 0.0),
                "balance": float(st.get("balance") or 0.0), "rate_day": rate, "capacity": CARRY_DAYS * rate,
                "stale": True}
    return None


def active(now: float | None = None) -> bool:
    """The budget governs robots now (memoised 2 s: safety.setting asks on every cap read)."""
    t = time.monotonic()
    if _memo["at"] >= 0 and t - _memo["at"] < 2.0:
        return bool(_memo["v"])
    try:
        v = rates(now) is not None
    except Exception:
        v = False
    _memo.update(at=t, v=v)
    return v


def forget() -> None:
    """Tests and a new login: no memo, no typical cost kept."""
    _memo.update(at=-1.0, v=None)
    _typical.update(at=0.0, v=None)


def typical_cost(now: float | None = None) -> float | None:
    t = time.monotonic()
    if _typical["at"] and t - _typical["at"] < TYPICAL_TTL_S:
        return _typical["v"]
    now = clock() if now is None else now
    try:
        from .safety import BOT_ROLES
    except Exception:
        BOT_ROLES = ("bot_codex", "biz_chat")
    try:
        rows = db.q("SELECT cost_usd, meta FROM runs WHERE status IN ('done','stopped','failed') AND cost_usd>0 AND "
                    "kind IN ('main','subtask') AND COALESCE(ended_at, created_at)>? AND COALESCE(role,'') NOT IN "
                    f"({','.join('?' * len(BOT_ROLES))}) ORDER BY created_at DESC LIMIT 400",
                    (now - TYPICAL_LOOKBACK_S, *BOT_ROLES))
    except Exception:
        rows = []
    costs = []
    for r in rows:
        m = db.jload(r.get("meta"), {}) or {}
        if m.get("senior") or m.get("member") or m.get("initiated_by") in ("member", "agent"):
            continue
        costs.append(float(r["cost_usd"]))
    v = statistics.median(costs) if costs else None
    _typical.update(at=t, v=v)
    return v


def start_bar(r: dict, now: float | None = None) -> float:
    cap = r["capacity"]
    typ = typical_cost(now)
    bar = typ if typ is not None else START_MIN_SHARE * cap
    return min(max(bar, START_MIN_SHARE * cap), START_MAX_SHARE * cap)


def status(now: float | None = None) -> dict | None:
    """The budget now — None when it does not govern."""
    from . import pacing
    now = clock() if now is None else now
    r = rates(now)
    if r is None:
        return None
    new = None
    with _lock:
        st = db.get_setting(STATE_KEY, None) or {}
        cap = r["capacity"]
        if not isinstance(st, dict) or not isinstance(st.get("level"), (int, float)) or st.get("at") is None:
            st = {"level": cap, "at": now, "held": False}
            fresh = True
        else:
            fresh = False
        at = min(float(st["at"]), now)
        refill = r["rate_day"] * (now - at) / DAY_S
        spent = pacing._spent_since(at, robots=True) if now > at else 0.0
        level = max(min(cap, float(st["level"]) - spent + refill), -cap)
        bar = start_bar(r, now)
        held = bool(st.get("held"))
        was = held
        if not held and level <= 0:
            held = True
        elif held and level >= bar:
            held = False
        if fresh or held != was or now - at >= PERSIST_S or (not r.get("stale") and st.get("rate_day") != r["rate_day"]):
            new = {"level": level, "at": now, "held": held}
            if r.get("stale"):
                new.update({k: st.get(k) for k in ("rate_day", "plan_day", "payg_day", "balance", "rate_at")})
            else:
                new.update(rate_day=r["rate_day"], plan_day=r["plan_day"], payg_day=r["payg_day"],
                           balance=r["balance"], rate_at=now)
    if new is not None:
        db.set_setting(STATE_KEY, new)
    resume = None
    if held:
        resume = now + max(bar - level, 0.0) / r["rate_day"] * DAY_S if r["rate_day"] > 0 else None
    return {**r, "level": level, "held": held, "bar": bar, "resume_at": resume}


def reason(now: float | None = None) -> str:
    try:
        s = status(now)
    except Exception:
        return ""
    if not s or not s["held"]:
        return ""
    return WORDS["reason"].format(level=_n(max(s["level"], 0.0)), capacity=_n(s["capacity"]), rate=_n(s["rate_day"]),
                                  resume=_hm(s["resume_at"]))


def is_reason(text: str | None) -> bool:
    return (text or "").startswith(HEAD)


def business_cap() -> float:
    try:
        r = rates()
    except Exception:
        return 0.0
    return round(BUSINESS_SHARE * r["capacity"], 4) if r else 0.0


def business_words(spent: float, cap: float) -> str:
    return WORDS["business"].format(spent=_n(spent), cap=_n(cap))


def _source(s: dict) -> str:
    parts = []
    if s["plan_day"] > 0:
        parts.append(WORDS["src_plan"].format(plan=_n(s["plan_day"])))
    if s["payg_day"] > 0:
        parts.append(WORDS["src_payg"].format(balance=_n(s["balance"]), days=_n(_payg_days())))
    return " plus ".join(parts) or "—"


def notice(name: str) -> str:
    s = status() or {}
    if not s:
        return f"“{name}”: {HEAD}."
    return WORDS["notice"].format(name=name, rate=_n(s["rate_day"]), source=_source(s), resume=_hm(s["resume_at"]))


def meter() -> dict | None:
    """The top bar's robot meter while the budget governs (pacing.meter's shape) — None otherwise."""
    try:
        s = status()
    except Exception:
        return None
    if not s:
        return None
    cap = s["capacity"]
    left = min(max(s["level"], 0.0), cap)
    pct_left = round(left / cap * 100) if cap else 0
    fmt = {"level": _n(left), "capacity": _n(cap), "rate": _n(s["rate_day"]), "pct": pct_left,
           "resume": _hm(s["resume_at"])}
    state = "paced" if s["held"] else ("warn" if left < s["bar"] else "ok")
    return {"budget": True, "allowance": round(cap, 4), "spent": round(cap - left, 4), "level": round(left, 4),
            "rate_day": round(s["rate_day"], 4), "line": None, "pct": 100 - pct_left, "line_pct": None,
            "state": state, "resume_at": pacing_iso(s["resume_at"]), "label": WORDS["label"],
            "tip": WORDS["tip"].format(rate=_n(s["rate_day"]), source=_source(s)),
            "right": WORDS["right_held"] if s["held"] else WORDS["right"].format(**fmt),
            "sub": WORDS["sub_held"].format(**fmt) if s["held"] else WORDS["sub"].format(**fmt)}


def pacing_iso(ts: float | None) -> str | None:
    if ts is None:
        return None
    from . import pacing
    return pacing._iso(ts)


def robot_view() -> str:
    try:
        s = status()
    except Exception:
        return ""
    if not s:
        return ""
    fmt = {"level": _n(max(s["level"], 0.0)), "capacity": _n(s["capacity"]), "rate": _n(s["rate_day"]),
           "resume": _hm(s["resume_at"])}
    return WORDS["robot_view_held" if s["held"] else "robot_view"].format(**fmt)


def settings_line() -> str | None:
    try:
        r = rates()
    except Exception:
        return None
    if not r:
        return None
    return WORDS["settings"].format(rate=_n(r["rate_day"]), source=_source(r), capacity=_n(r["capacity"]))
