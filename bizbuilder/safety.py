"""Spending and autonomy limits every automatic action must pass."""
from __future__ import annotations

import pathlib
import re
import time

from . import account, caller, db, events, prompts

DEFAULTS = {
    "robots_enabled": True,
    "daily_llm_usd_per_business": 3.0,
    "daily_llm_usd_total": 10.0,
    "daily_fits_per_business": 10,
    "max_auto_retries": 2,
}

FIT_BURST_DAYS = 3
FIT_LOOKBACK_S = 30 * 86400
FIT_GUARD_FACTOR = 3
FIT_DAY_S = 86400
FIT_ANCHOR = "fit_allowance_anchor"
FIT_CAP_LEAD = "P34 fit allowance used"
FIT_GUARD_LEAD = "P34 fit guard reached"
FREE_FAILURES = "fits P34 failed with grounding_service_failed or model_fit_failed"


SPEND_CAP_KEYS = ("daily_llm_usd_per_business", "daily_llm_usd_total")
BOT_PLAN_DEFAULTS = {"daily_llm_usd_per_business": 0.3}


def setting(key: str):
    v = db.get_setting(key, None)
    if v is None and key in SPEND_CAP_KEYS:
        from . import robot_budget
        if robot_budget.active():
            return 0.0
    if v is None and key in BOT_PLAN_DEFAULTS:
        try:
            from . import tier
            if tier.bot_plan():
                return BOT_PLAN_DEFAULTS[key]
        except Exception:
            pass
    return DEFAULTS[key] if v is None else v


def spent_today(business_id: str | None = None, *, unit: str | None = None) -> float:
    from . import robot_models
    since, unit = time.time() - 86400, unit or robot_models.unit()
    if business_id:
        r = db.q1("SELECT SUM(cost_usd) s FROM usage WHERE ts>? AND business_id=? AND source NOT IN ('senior', 'image') "
                  "AND source NOT LIKE 'bot.%' AND (unit IS NULL OR unit=?)", (since, business_id, unit))
    else:
        r = db.q1("SELECT SUM(cost_usd) s FROM usage WHERE ts>? AND source NOT IN ('senior', 'image') AND source NOT LIKE 'bot.%' "
                  "AND (unit IS NULL OR unit=?)", (since, unit))
    return float((r or {}).get("s") or 0.0)


def fmt_cost(v: float, unit: str | None = None) -> str:
    if (unit or ("usd" if account.llm_provider() == "byok" else "credits")) == "usd":
        return f"${float(v):.2f} on your own DeepSeek key"
    return f"{float(v):.2f} credits"


def fits_today(business_id: str) -> int:
    r = db.q1("SELECT COUNT(*) n FROM fits WHERE business_id=? AND submitted_at>? AND engine='p34'",
              (business_id, time.time() - 86400))
    return int((r or {}).get("n") or 0)


def counted_fit(f: dict) -> bool:
    from . import p34
    if f.get("engine", "p34") != "p34":
        return False
    if f.get("status") == "failed" and f.get("error_code") in p34.P34_SIDE_CODES:
        return False
    role = f["role"] if "role" in f else p34.context_role(f)
    return role != "reuse"


def _fit_anchor(business_id: str, now: float) -> tuple[float, float] | None:
    try:
        rec = db.get_setting(FIT_ANCHOR, None)
        if not isinstance(rec, dict):
            return None
        at, lvl = float(rec["at"]), (rec.get("left") or {}).get(business_id)
        if lvl is None or isinstance(lvl, bool) or not now - FIT_LOOKBACK_S < at <= now:
            return None
        return at, float(lvl)
    except (KeyError, TypeError, ValueError, AttributeError):
        return None


def fit_allowance(business_id: str, now: float | None = None) -> dict | None:
    rate = int(setting("daily_fits_per_business") or 0)
    if rate <= 0:
        return None
    now = time.time() if now is None else float(now)
    burst, per_s = rate * FIT_BURST_DAYS, rate / 86400.0
    since = now - FIT_LOOKBACK_S
    left, at, n24 = float(burst), since, 0
    anchor = _fit_anchor(business_id, now)
    changed = anchor[0] if anchor else since
    if anchor:
        at, left = changed, min(float(burst), anchor[1])
    rows = db.q("SELECT submitted_at t, engine, status, error_code, CASE WHEN json_valid(request) THEN "
                "json_extract(request, '$.context.role') END role FROM fits WHERE business_id=? AND engine='p34' AND "
                "submitted_at>? AND submitted_at<=? ORDER BY submitted_at", (business_id, since, now))
    full: list[float] = []
    for r in rows:
        t = float(r["t"])
        if r.get("role") != "reuse" and t > now - FIT_DAY_S:
            full.append(t)
        if not counted_fit(r):
            continue
        n24 += t > now - FIT_DAY_S
        if t <= changed:
            continue
        left = min(float(burst), left + (t - at) * per_s) - 1
        at = t
    left = min(float(burst), left + (now - at) * per_s)
    frees = None if left >= 1 - 1e-6 else now + (1 - left) / per_s
    guard = burst * FIT_GUARD_FACTOR
    binds = "allowance" if frees is not None else None
    if len(full) >= guard:
        gfrees = full[len(full) - guard] + FIT_DAY_S
        if frees is None or gfrees > frees:
            frees, binds = gfrees, "guard"
    full_left = 0 if binds else max(0, min(int(left + 1e-6), guard - len(full)))
    return {"rate": rate, "burst": burst, "left": left, "full_left": full_left, "counted_24h": n24,
            "full_24h": len(full), "guard": guard, "binds": binds, "frees_at": frees, "now": now}


def fit_rate_changed(value, now: float | None = None) -> None:
    try:
        new = int(float(value or 0))
        old = int(float(setting("daily_fits_per_business") or 0))
    except (TypeError, ValueError):
        return
    if new == old:
        return
    if new <= 0:
        db.x("DELETE FROM settings WHERE key=?", (FIT_ANCHOR,))
        return
    now = time.time() if now is None else float(now)
    nburst = float(new * FIT_BURST_DAYS)
    levels: dict[str, float] = {}
    for r in db.q("SELECT DISTINCT business_id FROM fits WHERE engine='p34' AND business_id IS NOT NULL AND "
                  "submitted_at>? AND submitted_at<=?", (now - FIT_LOOKBACK_S, now)):
        a = fit_allowance(r["business_id"], now) if old > 0 else None
        if a is None:
            lvl = nburst
        elif new < old:
            lvl = min(nburst, a["left"])
        else:
            lvl = a["left"] + nburst - a["burst"]
        levels[r["business_id"]] = round(lvl, 6)
    db.set_setting(FIT_ANCHOR, {"at": now, "rate": new, "was": old, "left": levels})


def set_setting(key: str, value) -> None:
    """A setting saved by the member's Settings, an agent's or the demo (db.set_setting) — a change of the fit allowance's rate carried over first (fit_rate_changed)."""
    if key == "daily_fits_per_business":
        fit_rate_changed(value)
    db.set_setting(key, value)


def fit_cap_frees_at(business_id: str, now: float | None = None) -> float | None:
    a = fit_allowance(business_id, now)
    return a["frees_at"] if a else None


def allowance_words(a: dict | None) -> str:
    if not a:
        return ""
    return f"{a['burst']} full P34 fits at once, then {a['rate']} a day"


def allowance_terms(rate: int | None = None) -> str:
    rate = int(setting("daily_fits_per_business") or 0) if rate is None else int(rate or 0)
    if rate <= 0:
        return ""
    return allowance_words({"burst": rate * FIT_BURST_DAYS, "rate": rate}) + ", refilling continuously"


def _worth(days: int) -> str:
    return f"{days} day's worth" if days == 1 else f"{days} days' worth"


def allowance_settings_words() -> dict:
    """Settings → the allowance's field — {label, hint, tip}, its numbers from FIT_BURST_DAYS and the default rate (GET /api/settings `tips.daily_fits_per_business`; app.js lays them out)."""
    d = int(DEFAULTS["daily_fits_per_business"])
    return {"label": "Full P34 fits / business / day",
            "hint": f"{_worth(FIT_BURST_DAYS)} at once · 0 = no cap",
            "tip": (f"How many full P34 fits (each grounds and fits the whole history) a business may send a day; unused "
                    f"ones add up to {_worth(FIT_BURST_DAYS)} ({d * FIT_BURST_DAYS} at once at {d} a day), refilling "
                    f"continuously — no reset at midnight. Never counted: fits that reuse the business's kept P34 "
                    f"context, and {FREE_FAILURES}. “Fit now” is never refused, but a full one uses the allowance.")}


def cache_offered(business: dict | str | None) -> bool:
    try:
        from . import p34_context
        b = db.business(business) if isinstance(business, str) else business
        return bool(b and b.get("id") and p34_context.offered(b))
    except Exception:
        return False


def is_fit_cap(reason: str | None) -> bool:
    return str(reason or "").startswith((FIT_CAP_LEAD, FIT_GUARD_LEAD))


def held_at_cap(b: dict | None) -> bool:
    """May this business's robot work use the spend caps' release headroom (allow / spend_limit `release`: held from RELEASE_HEADROOM under a cap, not only at it)?"""
    if not b or b.get("status") != "limited":
        return False
    return bool((b.get("meta") or {}).get("robot_limit")) or not is_fit_cap(b.get("status_reason"))


_FIT_CAP_AT = re.compile(r"the next full fit can go at ([^.;]+ UTC)")


def fit_cap_held(reason: str | None) -> str:
    r = str(reason or "")
    if not is_fit_cap(r):
        return ""
    what = "the P34 fit guard" if r.startswith(FIT_GUARD_LEAD) else "its P34 fit allowance"
    m = _FIT_CAP_AT.search(r)
    return f"{what} (the next full fit can go at {m.group(1)})" if m else what


def minute_up(ts: float) -> float:
    return float(-(-float(ts) // 60) * 60)


def _fit_clock(ts: float) -> str:
    return time.strftime("%a %d %b %H:%M UTC", time.gmtime(minute_up(ts)))


def _robot_clock(ts: float, now: float) -> str:
    ts = minute_up(ts)
    mins = max(1, int(-(-(ts - now) // 60)))
    h, m = divmod(mins, 60)
    return time.strftime("%Y-%m-%d %H:%M UTC", time.gmtime(ts)) + (f" (in {h} h {m} min)" if h else f" (in {m} min)")


def _until_clock(ts: float, robot: bool) -> str:
    return time.strftime("%Y-%m-%d %H:%M UTC" if robot else "%a %d %b %H:%M UTC", time.gmtime(float(ts) // 60 * 60))


def _not_counted(v3: bool) -> str:
    """What the allowance does not count, as a sentence: FREE_FAILURES, and the reuse of the kept context only where the cache is offered (cache_offered)."""
    if v3:
        return f"Reuses of the kept P34 context, and {FREE_FAILURES}, are not counted."
    return f"{FREE_FAILURES[0].upper()}{FREE_FAILURES[1:]} are not counted."


def fit_cap_words(a: dict | None, *, to: str, name: str = "", auto: bool = True, clock: str | None = None,
                  v3: bool = True, ends: float | None = None, short: bool = False) -> str:
    if not a:
        return ""
    if to == "label":
        out = (f"P34: {allowance_words(a)}, refilling continuously (no reset at midnight) — "
               + ("reuses of the kept P34 context and " if v3 else "") + f"{FREE_FAILURES} are not counted")
        if a.get("binds") == "guard":
            out += (f"; its guard (at most {a['guard']} full fits in any 24 hours) holds the next full fit until "
                    f"{_fit_clock(a['frees_at'])}")
        elif a.get("binds"):
            out += f"; the next full fit can go at {_fit_clock(a['frees_at'])}"
        return out
    if not a.get("binds") or a.get("frees_at") is None:
        return ""
    at, guard = float(a["frees_at"]), a["binds"] == "guard"
    if to == "clause":
        when = clock or _fit_clock(at)
        if guard:
            return (f"the P34 fit guard (at most {a['guard']} full fits in any 24 hours while P34 keeps failing on its "
                    f"side) lets the next full fit go at {when}")
        return f"the P34 fit allowance ({allowance_words(a)}, refilling continuously) lets the next full fit go at {when}"
    robot = to == "robot"
    when = clock or (_robot_clock(at, float(a.get("now") or time.time())) if robot else _fit_clock(at))
    if guard:
        n, free = int(a["full_24h"]), int(a["full_24h"]) - int(a["counted_24h"])
        base = (f"{FIT_GUARD_LEAD}: {n} full P34 fits in the last 24 hours, {free} of them failed "
                f"grounding_service_failed or model_fit_failed (the allowance does not count those) — at most "
                f"{a['guard']} in any 24 hours; the next full fit can go at {when}."
                + (" A reuse of the kept context is not limited." if v3 else ""))
    else:
        base = (f"{FIT_CAP_LEAD}: {allowance_words(a)}, refilling continuously — no reset at midnight; the next full "
                f"fit can go at {when}. " + _not_counted(v3))
    if to == "status":
        return base
    until = _until_clock(ends, robot) if ends is not None and not auto else ""
    if to == "member":
        then = ("The app sends the menu's fit by itself then — or press “Fit now” to fit at once (it uses the "
                "allowance), or raise the allowance in Settings." if auto else
                "This menu ends before a full fit could answer, so the app does not send its fit — the next menu with "
                "time for its fit is fitted once the allowance lets it, or raise the allowance in Settings."
                if short else
                f"This menu ends before then (its fit may be sent until {until}), so the app does not send its fit — "
                "press “Fit now” to fit it at once (it uses the allowance), or raise the allowance in Settings."
                if until else
                "Fit again after then — or press “Fit now” to fit at once (it uses the allowance), or raise the "
                "allowance in Settings.")
        return f"“{name}”: {base} {then}" if name else f"{base} {then}"
    if robot:
        then = ("End this step with `hcb done` — the supervisor sends the menu's fit by itself once the allowance lets "
                "it." if auto else
                "This menu ends before a full fit could answer: nothing sends its fit — end this step with `hcb done`."
                if short else
                f"This menu ends before then (its fit may be sent until {until}): nothing sends its fit — end this step "
                "with `hcb done`." if until else
                "Fit again after then, or end this step with `hcb done`.")
        only = ("Only the member can raise the allowance (Settings)." if short else
                "Only the member can fit now (“Fit now”) or raise the allowance (Settings).")
        return (f"Not sent: {base} Do not retry before then, and do not plan around midnight or trim the tables for "
                f"it. {then} {only}")
    raise ValueError(f"fit_cap_words: unknown audience {to!r}")


def fit_cap_refusal(a: dict | None, why: str, *, to: str, name: str = "", auto: bool = True, v3: bool = True,
                    ends: float | None = None, short: bool = False) -> str:
    words = fit_cap_words(a, to=to, name=name, auto=auto, v3=v3, ends=ends, short=short)
    if words:
        return words
    if to == "robot":
        return f"Not sent: {why}"
    return f"“{name}”: {why}" if name else why


def fit_cap_reason(business_id: str, now: float | None = None, *, v3: bool | None = None) -> str:
    a = fit_allowance(business_id, now)
    if not a or not a.get("binds"):
        return ""
    return fit_cap_words(a, to="status", v3=cache_offered(business_id) if v3 is None else v3)


def manual_fit_limit(v3: bool = True) -> str:
    return ("never refused by the P34 fit allowance, but a full fit uses it"
            + (" — a reuse of the kept context does not" if v3 else ""))


def fit_now_tip(v3: bool = True) -> str:
    return f"Submit the current tables to P34 now (charged to your wallet; {manual_fit_limit(v3)})"


def fit_again_confirm(v3: bool = True) -> str:
    return f"P34 charges this fit to your wallet; it is {manual_fit_limit(v3)}."


MANUAL_FIT_LIMIT = manual_fit_limit()
FIT_NOW_TIP = fit_now_tip()
FIT_AGAIN_CONFIRM = fit_again_confirm()


def member_hold(business: dict | None = None) -> str:
    if not setting("robots_enabled"):
        return "robots are switched off for this install (Settings → Robots enabled)"
    if business is not None:
        if not business.get("started"):
            return "the member has not started the robot for this business"
        if business.get("status") in ("paused", "archived"):
            return f"business is {business.get('status')}"
    return ""


def allow(kind: str, business: dict | None = None, *, senior: bool = False, member: bool = False,
          release: bool = False, reuse: bool = False) -> tuple[bool, str]:
    why = member_hold(business)
    if why:
        return False, why
    if business is not None and business.get("status") in ("budget", "resources"):
        return False, f"business is {business.get('status')}"
    if kind == "run" and not senior:
        reason = spend_limit(business["id"] if business else None, member=member, release=release)
        if reason:
            return False, reason
    if business is not None and kind == "fit" and not reuse:
        why = fit_cap_reason(business["id"])
        if why:
            return False, why
    return True, ""


RELEASE_HEADROOM = 0.10


def caps_now() -> dict:
    """The member's spend caps as they are (robot_limits.hold_business records them on the business it holds)."""
    return {"total": float(setting("daily_llm_usd_total") or 0), "business": business_cap()[0]}


def business_cap() -> tuple[float, bool]:
    cap = float(setting("daily_llm_usd_per_business") or 0)
    if cap > 0 or db.get_setting("daily_llm_usd_per_business", None) is not None:
        return cap, False
    from . import robot_budget
    share = robot_budget.business_cap()
    return (share, True) if share > 0 else (0.0, False)


def release_bar(business_id: str | None, key: str, cap: float) -> float:
    b = db.business(business_id) if business_id else None
    was = (((b or {}).get("meta") or {}).get("robot_limit_caps") or {}).get(key)
    if isinstance(was, (int, float)) and not isinstance(was, bool) and float(cap) > float(was):
        return 1.0
    return 1.0 - RELEASE_HEADROOM


def spend_limit(business_id: str | None = None, *, member: bool = False, release: bool = False,
                unit: str | None = None) -> str:
    spent = (lambda bid=None: spent_today(bid, unit=unit)) if unit else spent_today
    total = float(setting("daily_llm_usd_total") or 0)
    if total > 0 and spent() >= total * (release_bar(business_id, "total", total) if release else 1.0):
        return f"daily robot spend limit for this install reached ({fmt_cost(total, unit)})"
    cap, share = business_cap()
    if business_id and cap > 0 and not (share and member):
        used = spent(business_id)
        if used >= cap * (release_bar(business_id, "business", cap) if release else 1.0):
            if share:
                from . import robot_budget
                return robot_budget.business_words(used, cap)
            return f"daily robot spend limit for this business reached ({fmt_cost(cap, unit)})"
    from . import pacing
    return pacing.member_reason() if member else pacing.robot_reason()


RUN_CAP_WORDS = "this run reached its own cap of {cap} (a clean-up robot spends at most that) — it ends here"
RISK_RUN_CAP_WORDS = ("this run reached its own cap of {cap} (a run of an assessment the app started by itself "
                      "spends at most that) — it ends here")
BOT_ROLES = ("bot_codex", "biz_chat")


def run_cap(run: dict) -> str:
    if (run.get("role") or "") in BOT_ROLES:
        return ""
    meta = db.jload(run.get("meta"), {}) or {}
    cap = meta.get("cap_credits")
    if isinstance(cap, bool) or not isinstance(cap, (int, float)) or cap <= 0:
        return ""
    if float(run.get("cost_usd") or 0) >= float(cap):
        if meta.get("risk_step"):
            return RISK_RUN_CAP_WORDS.format(cap=fmt_cost(float(cap)))
        return RUN_CAP_WORDS.format(cap=fmt_cost(float(cap)))
    return ""


def run_limit(run: dict, *, release: bool = False) -> str:
    if (run.get("role") or "") in BOT_ROLES:
        return ""
    if not setting("robots_enabled"):
        return "robots are switched off for this install (Settings → Robots enabled)"
    meta = db.jload(run.get("meta"), {}) or {}
    if meta.get("senior"):
        return ""
    from . import pacing
    return spend_limit(run.get("business_id"), member=pacing.is_member_run(run) and not meta.get("paced_error"),
                       release=release)


REGULATED = "regulated_markets_authorized"
REGULATED_AT = "regulated_markets_authorized_at"
REGULATED_LABEL = "I have explicit authorization to work on regulated, gated and licensed markets"
RUN_KEY = "regulated_authorized"
ROBOT_KINDS = ("main", "subtask", "publish", "monitor")


def regulated_authorized() -> bool:
    return db.get_setting(REGULATED, False) is True


def regulated_since() -> float | None:
    v = db.get_setting(REGULATED_AT, None)
    try:
        return float(v) if v is not None else None
    except (TypeError, ValueError):
        return None


def attestation() -> dict:
    on, at = regulated_authorized(), regulated_since()
    return {
        "key": REGULATED, "title": "Markets you may work on", "label": REGULATED_LABEL, "on": on, "at": at,
        "since_label": ("Switched on" if on else "Switched off") if at else "",
        "tip": ("Tells your robots that you hold the licences, registrations, ungating or compliance approvals these "
                "markets require. It is your statement, not a HyperC approval; the law and each market's terms still "
                "apply, and markets HyperC does not open for claiming stay closed."),
        "note": ("Your robots treat this as given and stop pausing to ask about it; they still hand identity checks, "
                 "licence numbers, 2FA and terms to you. Your own statement, not a HyperC approval: the law and each "
                 "market's terms still apply, markets HyperC does not open for claiming stay closed, and it does not "
                 "certify regulated-market use under the P34 API Terms."),
        "confirm": {
            "title": "Confirm your authorization",
            "text": ("You confirm that you hold **explicit authorization** — the licences, registrations, ungating or "
                     "compliance approvals required — to work on regulated, gated and licensed markets.\n\n"
                     "Your robots will treat this as given and stop pausing to ask whether you may. They still hand "
                     "identity checks (KYC), licence numbers, 2FA and terms to accept to you, and never get around a "
                     "restriction.\n\n"
                     "This is your own statement, not a HyperC approval: the law and each market's terms still apply, "
                     "markets HyperC does not open for claiming stay closed, and it does not certify regulated-market "
                     "use under the P34 API Terms."),
            "ok": "I confirm", "ok_tip": "Switch it on and tell every business's robot now"},
        "saved": ("Saved — your robots now treat the authorization as given" if on else
                  "Saved — your robots no longer treat the authorization as given"),
    }


def robot_attestation() -> dict:
    at = regulated_since()
    return {"authorized": regulated_authorized(), "setting": REGULATED_LABEL,
            "since": time.strftime("%Y-%m-%d %H:%M UTC", time.gmtime(at)) if at else None,
            "rule": "AGENTS.md hard rule 12"}


def agent_refusal(value, who: str) -> str | None:
    if value is True and not caller.is_member(who) and not regulated_authorized():
        return (f"Only the member switches on “{REGULATED_LABEL}”, in Settings: it is their own statement, and "
                f"{who} cannot make it for them. An agent may switch it off.")
    return None


SPEND_CAPS = {"daily_llm_usd_per_business": "Daily robot spend per business",
              "daily_llm_usd_total": "Daily robot spend for the install",
              "daily_fits_per_business": "Full P34 fits a day per business",
              "max_concurrent_runs": "Robots working at once"}
NO_CAP_ZERO = ("daily_llm_usd_per_business", "daily_llm_usd_total", "daily_fits_per_business")
SETTINGS_REFUSED = ("Only the member changes `{key}` (Settings): {Who} may only make the robots stricter — lower a "
                    "spending cap or how many robots work at once, switch the robots off, the regulated-markets "
                    "attestation off, agents' improvement proposals off or fewer a day, or the browser to this "
                    "machine.")


def _number(v) -> float | None:
    try:
        return None if isinstance(v, bool) else float(v)
    except (TypeError, ValueError):
        return None


def _cap(key: str, v: float | None) -> float | None:
    """A cap as a bound: 0 is no cap at all (infinite) for NO_CAP_ZERO's keys."""
    return float("inf") if v is not None and key in NO_CAP_ZERO and v <= 0 else v


def agent_setting_refusal(key: str, value, who: str) -> str | None:
    if caller.is_member(who):
        return None
    from . import browser_link, cloud_browser, hub_commands, image_make, improvements
    if key == REGULATED or key in improvements.SETTINGS or key == hub_commands.SETTING:
        return None
    if key in cloud_browser.SETTINGS:
        return None
    if key in ("risk_backfill", "risk_backfill_scope", "risk_backfill_per_day"):
        return None
    if key in browser_link.SETTINGS:
        return None
    if key in image_make.SETTINGS:
        return None
    if key == "robots_enabled":
        if value is True and not setting("robots_enabled"):
            return (f"Only the member switches the robots on (Settings → Robots enabled): {who} may switch them off, "
                    "never on.")
        return None
    if key not in SPEND_CAPS:
        return SETTINGS_REFUSED.format(key=key, Who=who[:1].upper() + who[1:])
    if key == "max_concurrent_runs":
        from . import orchestrator
        cur = float(orchestrator.robot_slots())
    else:
        cur = _number(setting(key))
    new = _number(value)
    if new is not None and cur is not None and _cap(key, new) <= _cap(key, cur):
        return None
    return (f"Only the member raises how much the robots may spend (Settings → {SPEND_CAPS[key]}): {who} may lower "
            "it, never raise it or remove it.")


AUTOPILOT_WORDS = {
    "plan": "Your plan does not include placing trades automatically — the robot prepares each portfolio and you "
            "place it yourself.",
}


def autopilot_refusal(on: bool, b: dict, who: str) -> str | None:
    """PATCH businesses/<id> {autopilot: true}: with autopilot on the robot may commit trades — the member's money — through the market's flow, so only the member switches it on; an agent may switch it off."""
    if on and not b.get("autopilot"):
        from . import tier
        if tier.capability("autopilot") is False:
            return AUTOPILOT_WORDS["plan"]
    if on and not b.get("autopilot") and not caller.is_member(who):
        return (f"Only the member switches autopilot on for “{b['name']}” (its page): with it on the robot may commit "
                f"trades through the market's flow — the member's money. {who[:1].upper()}{who[1:]} may switch it "
                "off, never on.")
    return None


def regulated_changed(on: bool, who: str = caller.MEMBER) -> None:
    from . import businesses
    db.set_setting(REGULATED_AT, time.time())
    events.emit("system", f"Settings: “{REGULATED_LABEL}” switched {'ON' if on else 'OFF'} by {who} — every "
                          f"business's robot manual (AGENTS.md hard rule 12) now says so",
                data={"setting": REGULATED, "value": on, "by": who})
    for b in db.businesses():
        businesses.refresh_agent_files(b)


def agents_md_state(b: dict) -> str | None:
    try:
        text = (pathlib.Path(b["folder"]) / "AGENTS.md").read_text()
    except (OSError, KeyError, TypeError):
        return None
    on = regulated_authorized()
    if prompts.regulated_rule(on, REGULATED_LABEL) in text and (prompts.REGULATED_ON_MARK in text) == on:
        return "current"
    if on:
        return "missing_on"
    return "stale_on" if prompts.REGULATED_ON_MARK in text else "old"


def _seen_by_thread(thread_id: str | None, exclude_run: str) -> bool | None:
    if not thread_id:
        return None
    for r in db.q("SELECT meta FROM runs WHERE thread_id=? AND id!=? ORDER BY created_at DESC LIMIT 50",
                  (thread_id, exclude_run)):
        m = db.jload(r["meta"], {}) or {}
        if RUN_KEY in m:
            return bool(m[RUN_KEY])
    return False


def _strip_block(prompt: str) -> str:
    """A replayed or restarted prompt: the block it carried goes (attach_authorization decides afresh)."""
    head = "\n\n" + prompts.REGULATED_BLOCK_HEADER
    i = prompt.find(head)
    if i < 0:
        return prompt
    j = prompt.find("\n\n## ", i + len(head))
    return prompt[:i] + (prompt[j:] if j >= 0 else "")


def attach_authorization(run: dict, b: dict | None) -> dict:
    try:
        if not b or run.get("kind") not in ROBOT_KINDS:
            return run
        on = regulated_authorized()
        if agents_md_state(b) not in ("current", None):
            from . import businesses
            businesses.refresh_agent_files(b)
        meta = db.jload(run.get("meta"), {}) or {}
        if meta.get(RUN_KEY) is on:
            return run
        prompt = _strip_block(run.get("prompt") or "")
        seen = _seen_by_thread(run.get("thread_id"), run["id"])
        if seen is not None and seen != on:
            prompt += prompts.regulated_block(on, REGULATED_LABEL)
        meta[RUN_KEY] = on
        fields = {"meta": db.jdump(meta), "prompt": prompt}
        db.update("runs", "id", run["id"], fields)
        return {**run, **fields}
    except Exception as e:
        events.emit("error", f"telling the run about the regulated-markets setting failed: {e}", run_id=run.get("id"),
                    business_id=run.get("business_id"))
        return run
