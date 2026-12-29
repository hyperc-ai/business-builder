from __future__ import annotations

import datetime as dt
import json
import math
import re
import time
from typing import Any

from . import db, events

clock = time.time

DAY_S = 86400.0
CODES = ("robot_allowance_paced", "robot_allowance_used", "big_model_over_allowance")
INITIATOR_HEADER = "X-HCB-Initiator"
INITIATORS = ("robot", "member", "agent")
MEMBER_SOURCES = ("router", "navigator", "schedule", "contract", "instrument", "chat")
UNMETERED_SOURCES = ("embed", "image")
DEFAULTS = {"pacing_min_hold_s": 900, "pacing_hysteresis_share": 0.05}
VERDICT_MAX_AGE_S = 3 * 3600
STATE_KEY = "pacing_state"
SHARE_DEFAULT = 0.8

WORDS = {
    "paced_reason": ("pacing today's robot allowance — robots used {spent} of {allowance} credits, the pace allows "
                     "{line} by now; robots continue at about {resume} UTC"),
    "used_reason": ("today's robot allowance is used ({spent} of {allowance} credits) — robots continue at about "
                    "{resume} UTC"),
    "paced_short": "pacing today's robot allowance — robots continue at about {resume} UTC",
    "paced_notice": ("“{name}”: robots are pacing your plan's daily robot allowance ({allowance} credits a day, spread "
                     "over the UTC day; {reserve} % stays for what you ask yourself). They continue at about {resume} "
                     "UTC by themselves; data collection goes on."),
    "used_notice": ("“{name}”: today's robot allowance of your plan ({allowance} credits) is used. Robots continue at "
                    "about {resume} UTC by themselves; data collection goes on. Pay-as-you-go tokens lift the daily "
                    "ceiling."),
    "event": "robots wait for the robot allowance's pace — {reason}",
    "decide_later": "waiting for the robot allowance's pace",
    "resumed_prompt": "The robot allowance's pace allows work again; continue the interrupted task.",
    "search": ("search waits for the robot allowance's pace — continue without it, or end the step with `hcb done` "
               "(the app continues it when the pace allows)"),
    "plan_share": ("Your plan includes {allowance} credits of robot work a day (UTC), spread evenly: robots reach "
                   "{share} % of it by midnight; {reserve} % stays for what you ask yourself — buttons, answers, "
                   "your own agent."),
    "plan_plain": "Your plan includes {allowance} credits of robot work a day (UTC).",
    "caps_note": ("Your daily caps below only lower it — unless you hold pay-as-you-go tokens: then your caps govern "
                  "and anything above the plan's share is paid from those tokens."),
    "lifted": ("Your pay-as-you-go tokens lift the daily pace: robots spend up to your own daily cap ({cap}); what "
               "goes above your plan's share ({allowance} credits a day) is paid from your tokens."),
    "no_cap": "no cap",
    "label": "Robot allowance",
    "right": "{pct} % used",
    "right_paced": "paced",
    "right_used": "used up",
    "right_lifted": "lifted",
    "sub": "{spent} of {allowance} credits today (UTC) · pace {line}",
    "sub_paced": "{spent} of {allowance} credits today (UTC) · robots continue at about {resume} UTC",
    "sub_lifted": "your pay-as-you-go tokens lift the daily pace — your own caps apply",
    "tip": ("Your plan's robot work for today (UTC): robots spend along a line that reaches {share} % of the "
            "allowance at midnight; {reserve} % stays for what you ask yourself. Past the line a robot pauses and "
            "continues by itself; data collection goes on."),
    "robot_view": ("Robot allowance today (UTC): {spent} of {allowance} credits used by robots; the pace allows {line} "
                   "by now — calls past the pace are refused, end the step with `hcb done`: the app continues it "
                   "later."),
    "robot_view_paced": ("Robot allowance today (UTC): robots are paced ({spent} of {allowance} credits used) — they "
                         "continue at about {resume} UTC; end the step with `hcb done`."),
    "robot_view_lifted": ("Robot allowance: lifted by the member's pay-as-you-go tokens — the member's own daily caps "
                          "apply."),
    "robot_view_none": "not limited",
}
REASON_HEADS = ("pacing today's robot allowance", "today's robot allowance is used")


def setting(key: str) -> float:
    v = db.get_setting(key, None)
    try:
        return float(DEFAULTS[key] if v is None else v)
    except (TypeError, ValueError):
        return float(DEFAULTS[key])



def _ts(v: Any) -> float | None:
    if isinstance(v, (int, float)) and not isinstance(v, bool):
        return float(v)
    if not isinstance(v, str) or not v.strip():
        return None
    try:
        t = dt.datetime.fromisoformat(v.strip().replace("Z", "+00:00"))
    except ValueError:
        return None
    if t.tzinfo is None:
        t = t.replace(tzinfo=dt.timezone.utc)
    return t.timestamp()


def _iso(ts: float) -> str:
    return dt.datetime.fromtimestamp(ts, dt.timezone.utc).isoformat()


def _hm(ts: float | None) -> str:
    if ts is None:
        return "—"
    t = dt.datetime.fromtimestamp(ts, dt.timezone.utc)
    today = dt.datetime.fromtimestamp(clock(), dt.timezone.utc).date()
    return t.strftime("%H:%M") if t.date() == today else t.strftime("%a %H:%M")


def _n(v: float) -> str:
    from .tier import _n as tn
    return tn(round(float(v), 2))


def day_start(ts: float) -> float:
    return math.floor(ts / DAY_S) * DAY_S


def _meta(run: dict | None) -> dict:
    m = (run or {}).get("meta")
    m = db.jload(m, {}) if isinstance(m, str) else m
    return m if isinstance(m, dict) else {}



def is_member_run(run: dict | None) -> bool:
    """A run the member queued (a button, an answer, an instruction — `meta.member`) or their connected agent did (`meta.initiated_by`): never paced here, counted by the hub against the member's reserve."""
    m = _meta(run)
    return bool(m.get("member")) or m.get("initiated_by") in ("member", "agent")


def initiator(source: str, run: dict | None = None) -> str:
    if source in MEMBER_SOURCES:
        return "member"
    m = _meta(run)
    if m.get("initiated_by") == "agent":
        return "agent"
    if m.get("member") or m.get("initiated_by") == "member":
        return "member"
    return "robot"


def run_of(run_id: str | None) -> dict | None:
    if not run_id:
        return None
    try:
        return db.q1("SELECT id, meta FROM runs WHERE id=?", (run_id,))
    except Exception:
        return None



def code_of(text: str | None) -> str | None:
    """The pacing refusal code a response body or a robot's error carries, or None."""
    t = text or ""
    return next((c for c in CODES if c in t), None)


def is_paced_text(status: int, text: str | None) -> bool:
    return (status == 0 or status >= 400) and code_of(text) is not None


_RESUME_RE = re.compile(r'"resume_at"\s*:\s*"([^"]+)"')
_MESSAGE_RE = re.compile(r'"message"\s*:\s*"((?:[^"\\]|\\.)*)"')


def parse_refusal(text: str | None) -> dict:
    t = text or ""
    out: dict[str, Any] = {"code": code_of(t), "message": None, "resume_at": None, "allowance": None}
    doc = None
    i = t.find("{")
    while i >= 0 and doc is None:
        try:
            doc, _ = json.JSONDecoder().raw_decode(t, i)
        except ValueError:
            doc = None
            i = t.find("{", i + 1)
    err = doc.get("error") if isinstance(doc, dict) else None
    if not isinstance(err, dict) and isinstance(doc, dict) and isinstance(doc.get("detail"), dict):
        err = doc["detail"]
    if isinstance(err, dict):
        out["code"] = err.get("code") if err.get("code") in CODES else out["code"]
        out["message"] = err.get("message") if isinstance(err.get("message"), str) else None
        out["resume_at"] = _ts(err.get("resume_at"))
        out["allowance"] = err.get("allowance") if isinstance(err.get("allowance"), dict) else None
    if out["resume_at"] is None:
        m = _RESUME_RE.search(t)
        out["resume_at"] = _ts(m.group(1)) if m else None
    if out["message"] is None:
        m = _MESSAGE_RE.search(t)
        if m:
            try:
                out["message"] = json.loads(f'"{m.group(1)}"')
            except ValueError:
                out["message"] = m.group(1)
    return out


def note_refusal(text: str | None, *, resume_at: float | None = None) -> dict:
    """A call was refused by the robot allowance: the refusal's Verdict is folded into the tier's view (no network), the pace engaged with its `resume_at`, and the robots' monitor woken (robot_limits)."""
    info = parse_refusal(text)
    try:
        if resume_at is not None and info["resume_at"] is None:
            info["resume_at"] = resume_at
        from . import tier
        if info["allowance"]:
            tier.absorb_verdict(info["allowance"])
        if info["code"] in ("robot_allowance_paced", "robot_allowance_used"):
            _engage(info["resume_at"], used=info["code"] == "robot_allowance_used")
        from . import robot_limits
        robot_limits.changed()
    except Exception:
        pass
    return info



def _hub_mode_ok() -> bool:
    try:
        from . import hub_store
        v = hub_store.features(ask=False).get("robot_allowance")
    except Exception:
        return True
    return v is None or v == "enforce"


def verdict(now: float | None = None) -> dict | None:
    from . import account, tier
    try:
        if account.llm_provider() != "hub":
            return None
        v = tier.view().get("robot_allowance")
    except Exception:
        return None
    if not v or v.get("mode") != "enforce" or v.get("lifted") or not (v.get("allowance") or 0) > 0:
        return None
    if v.get("carry"):
        return None
    read = _ts(v.get("read_at"))
    now = clock() if now is None else now
    if read is None or now - read > VERDICT_MAX_AGE_S or not _hub_mode_ok():
        return None
    return v


def _spent_since(since: float, *, robots: bool) -> float:
    """This install's spend through the hub since `since` (credits; usage rows) — robots' only (not MEMBER_SOURCES, not a member's or their agent's run), or everything."""
    sql = ("SELECT SUM(u.cost_usd) s FROM usage u LEFT JOIN runs r ON r.id=u.run_id WHERE u.ts>? "
           "AND COALESCE(u.unit, 'credits')='credits' AND u.source NOT LIKE 'bot.%' "
           f"AND u.source NOT IN ({','.join('?' * len(UNMETERED_SOURCES))})")
    args: list[Any] = [since, *UNMETERED_SOURCES]
    if robots:
        sql += (f" AND u.source NOT IN ({','.join('?' * len(MEMBER_SOURCES))}) AND (r.id IS NULL OR NOT "
                "json_valid(r.meta) OR (COALESCE(json_extract(r.meta, '$.member'), 0) IN (0, 'false') AND "
                "COALESCE(json_extract(r.meta, '$.initiated_by'), '') NOT IN ('member', 'agent')))")
        args += list(MEMBER_SOURCES)
    try:
        r = db.q1(sql, tuple(args))
    except Exception:
        return 0.0
    return float((r or {}).get("s") or 0.0)


def estimate(now: float | None = None) -> dict | None:
    """The pace now: the verdict's figures plus this install's spend since it was read, the line recomputed at `now` (the hub stays authoritative)."""
    now = clock() if now is None else now
    v = verdict(now)
    if v is None:
        return None
    allowance = float(v["allowance"])
    share = float(v["robot_share"]) if v.get("robot_share") is not None else SHARE_DEFAULT
    t0 = day_start(now)
    read = _ts(v.get("read_at")) or now
    vday = _ts(v.get("day_start"))
    vday = day_start(read) if vday is None else day_start(vday)
    same = vday == t0
    if same:
        hub_robot = float(v.get("spent_robot") or 0.0)
        hub_all = float(v["spent"]) if v.get("spent") is not None else hub_robot + float(v.get("spent_member") or 0.0)
        since = read
    else:
        hub_robot = hub_all = 0.0
        since = t0
    spent_robot = hub_robot + _spent_since(since, robots=True)
    spent = max(hub_all + _spent_since(since, robots=False), spent_robot)
    elapsed = min(max((now - t0) / DAY_S, 0.0), 1.0)
    line = share * allowance * elapsed
    hyst = float(v["hysteresis"]) if v.get("hysteresis") is not None else \
        setting("pacing_hysteresis_share") * allowance
    resume = _ts(v.get("resume_at")) if same and (v.get("paced") or v.get("robots_ok") is False) else None
    return {"allowance": allowance, "share": share, "line": line, "spent": spent, "spent_robot": spent_robot,
            "headroom": line - spent_robot, "hysteresis": hyst, "used": spent >= allowance,
            "hub_paced": bool(same and (v.get("paced") or v.get("robots_ok") is False)), "resume_at": resume,
            "day_start": t0, "now": now, "words": v.get("words") or {}}


def _state() -> dict | None:
    st = db.get_setting(STATE_KEY, None)
    return st if isinstance(st, dict) and st.get("since") else None


def _hub_read_at() -> float:
    try:
        from . import tier
        return float(tier.cached().get("hub_at") or 0.0)
    except Exception:
        return 0.0


def _engage(resume_at: float | None = None, now: float | None = None, *, used: bool = False) -> dict:
    now = clock() if now is None else now
    st = _state()
    if st is None:
        st = {"since": now, "resume_at": resume_at, "day": _iso(day_start(now))[:10], "used": used,
              "hub_at": _hub_read_at()}
        db.set_setting(STATE_KEY, st)
        events.emit("supervisor", WORDS["event"].format(reason=_reason_text(estimate(now), st) or
                                                        WORDS["paced_short"].format(resume=_hm(resume_at))))
    elif (resume_at is not None and resume_at != st.get("resume_at")) or (used and not st.get("used")):
        st = {**st, "resume_at": resume_at if resume_at is not None else st.get("resume_at"),
              "used": bool(used or st.get("used"))}
        db.set_setting(STATE_KEY, st)
    return st


def _disengage() -> None:
    if _state() is not None:
        db.set_setting(STATE_KEY, None)
        from . import robot_limits
        robot_limits.changed()


def off_now(now: float | None = None, st: dict | None = None) -> bool:
    from . import account, tier
    now = clock() if now is None else now
    try:
        if account.llm_provider() != "hub" or not _hub_mode_ok():
            return True
        c = tier.cached()
        v = tier.view(c).get("robot_allowance")
    except Exception:
        return False
    if v:
        read = _ts(v.get("read_at"))
        fresh = read is not None and now - read <= VERDICT_MAX_AGE_S
        return fresh and (bool(v.get("lifted")) or v.get("mode") != "enforce" or not (v.get("allowance") or 0) > 0)
    st = _state() if st is None else st
    return st is not None and float(c.get("hub_at") or 0.0) > float(st.get("hub_at") or 0.0)


def _triggered(est: dict) -> bool:
    if est["used"] or est["headroom"] <= 0:
        return True
    return est["hub_paced"] and (est["resume_at"] is None or est["now"] < est["resume_at"])


def _released(est: dict, st: dict) -> bool:
    if _triggered(est):
        return False
    now = est["now"]
    resume = est["resume_at"] or _ts(st.get("resume_at"))
    if resume is not None:
        return now >= resume
    return est["headroom"] >= est["hysteresis"] and now - float(st.get("since") or now) >= \
        setting("pacing_min_hold_s")


def resume_estimate(est: dict, st: dict | None = None) -> float:
    hub = est["resume_at"] or _ts((st or {}).get("resume_at"))
    if hub is not None and hub > est["now"]:
        return hub
    rate = est["share"] * est["allowance"] / DAY_S
    t0 = est["day_start"]
    held_until = float((st or {}).get("since") or est["now"]) + setting("pacing_min_hold_s")
    if not est["used"] and rate > 0:
        t = t0 + (est["spent_robot"] + est["hysteresis"]) / rate
        if t < t0 + DAY_S:
            return max(t, held_until, est["now"])
    return max(t0 + DAY_S + (est["hysteresis"] / rate if rate > 0 else 0.0), held_until)


def _reason_text(est: dict | None, st: dict | None) -> str:
    if est is None:
        return ""
    resume = _hm(resume_estimate(est, st))
    key = "used_reason" if est["used"] else "paced_reason"
    return WORDS[key].format(spent=_n(est["spent_robot"] if not est["used"] else est["spent"]),
                             allowance=_n(est["allowance"]), line=_n(est["line"]), resume=resume)


def robot_reason(now: float | None = None) -> str:
    try:
        now = clock() if now is None else now
        from . import robot_budget
        if why := robot_budget.reason(now):
            return why
        est = estimate(now)
        st = _state()
        if est is None:
            if st is not None and off_now(now, st):
                _disengage()
                return ""
            until = _ts((st or {}).get("resume_at")) or (float(st["since"]) + setting("pacing_min_hold_s") if st
                                                         else None)
            if st is not None and until is not None and now < until:
                return WORDS["paced_short"].format(resume=_hm(until))
            _disengage()
            return ""
        if st is None:
            if not _triggered(est):
                return ""
            st = _engage(est["resume_at"], est["now"])
        elif _released(est, st):
            _disengage()
            return ""
        return _reason_text(est, st)
    except Exception:
        return ""


def member_reason(now: float | None = None) -> str:
    try:
        now = clock() if now is None else now
        est = estimate(now)
        if est is not None:
            return _reason_text(est, _state()) if est["used"] else ""
        st = _state()
        if st is not None and off_now(now, st):
            _disengage()
            return ""
        until = _ts((st or {}).get("resume_at"))
        if st is not None and st.get("used") and until is not None and now < until:
            return WORDS["paced_short"].format(resume=_hm(until))
        return ""
    except Exception:
        return ""


def held_until(now: float | None = None) -> float | None:
    try:
        now = clock() if now is None else now
        if not robot_reason(now):
            return None
        from . import robot_budget
        if robot_budget.reason(now):
            until = (robot_budget.status(now) or {}).get("resume_at")
        else:
            until = (estimate(now) or {}).get("resume_at") or _ts((_state() or {}).get("resume_at"))
        return float(until) if until and until > now else None
    except Exception:
        return None


def paced_now(now: float | None = None) -> bool:
    """Whether robots are paced now (robot_reason, without its words)."""
    return bool(robot_reason(now))


def is_reason(text: str | None) -> bool:
    """Whether a refusal's or a status's words are this module's (a pacing reason, never a spending cap's) — the robot budget's included (robot_budget.HEAD)."""
    from . import robot_budget
    return (text or "").startswith(REASON_HEADS) or robot_budget.is_reason(text)



def hold(bid: str | None, reason: str | None = None) -> None:
    if not bid:
        return
    from . import robot_limits
    est = None
    try:
        est = estimate()
    except Exception:
        est = None
    st = _state()
    reason = reason or _reason_text(est, st) or WORDS["paced_reason"].format(
        spent="—", allowance="—", line="—", resume="—")
    robot_limits.hold_business(bid, reason)
    b = db.business(bid)
    if not b or b["status"] != "limited":
        return
    now = clock()
    if not (b["meta"].get("paced") or {}).get("since"):
        db.merge_meta(bid, paced={"since": now, "resume_at": (st or {}).get("resume_at")})
    day = _iso(day_start(now))[:10]
    if b["meta"].get("paced_told_day") == day:
        return
    db.merge_meta(bid, paced_told_day=day)
    from . import robot_budget
    if robot_budget.is_reason(reason):
        text = robot_budget.notice(b["name"])
    elif est is not None:
        key = "used_notice" if est["used"] else "paced_notice"
        text = WORDS[key].format(name=b["name"], allowance=_n(est["allowance"]),
                                 reserve=_n(round(100 - est["share"] * 100, 1)),
                                 resume=_hm(resume_estimate(est, st)))
    else:
        text = f"“{b['name']}”: {reason}."
    db.notify(bid, "info", text)
    events.emit("supervisor", WORDS["event"].format(reason=reason), business_id=bid)
    events.state(bid, "business")


def release(bid: str | None) -> None:
    """The business runs again (the business tick and the state review: orchestrator.release_limited; hold_moved when the allowance holds it now): its pace mark goes."""
    if not bid:
        return
    b = db.business(bid)
    if b and b["meta"].get("paced"):
        db.merge_meta(bid, paced=None)



def _verdict_any() -> dict | None:
    """The hub's verdict whatever pacing does with it (the meter shows a lifted one too)."""
    from . import account, tier
    try:
        if account.llm_provider() != "hub":
            return None
        return tier.view().get("robot_allowance")
    except Exception:
        return None


def meter() -> dict | None:
    from . import robot_budget
    m = robot_budget.meter()
    if m is not None:
        if m["state"] != "paced" and _state() is not None:
            m["state"], m["right"] = "paced", WORDS["right_paced"]
        return m
    v = _verdict_any()
    if not v or v.get("mode") != "enforce" or not (v.get("allowance") or 0) > 0:
        return None
    share = float(v["robot_share"]) if v.get("robot_share") is not None else SHARE_DEFAULT
    words = {"label": WORDS["label"], "tip": WORDS["tip"].format(share=_n(round(share * 100, 1)),
                                                                 reserve=_n(round(100 - share * 100, 1)))}
    if v.get("lifted"):
        return {"allowance": float(v["allowance"]), "spent": float(v.get("spent") or 0.0), "line": None, "pct": None,
                "line_pct": None, "state": "lifted", "resume_at": None, **words, "right": WORDS["right_lifted"],
                "sub": WORDS["sub_lifted"]}
    est = estimate()
    if est is None:
        return None
    st = _state()
    paced = st is not None or _triggered(est)
    a = est["allowance"]
    pct = round(min(est["spent"] / a, 1.0) * 100) if a else 0
    state = "used" if est["used"] else "paced" if paced else ("warn" if est["headroom"] < est["hysteresis"] else "ok")
    resume = resume_estimate(est, st) if state in ("used", "paced") else None
    fmt = {"spent": _n(est["spent"]), "allowance": _n(a), "line": _n(est["line"]), "pct": pct, "resume": _hm(resume)}
    return {"allowance": a, "spent": round(est["spent"], 4), "line": round(est["line"], 4), "pct": pct,
            "line_pct": round(min(est["line"] / a, 1.0) * 100) if a else 0, "state": state,
            "resume_at": _iso(resume) if resume else None, **words,
            "right": WORDS["right_used"] if state == "used" else WORDS["right_paced"] if state == "paced" else
            WORDS["right"].format(**fmt),
            "sub": WORDS["sub_paced"].format(**fmt) if state in ("used", "paced") else WORDS["sub"].format(**fmt)}


def robot_view() -> str:
    """One line for `hcb whoami` and the per-run block: the pace as the robots should know it — the robot budget's line first while it governs (the hub's pace beside it unless lifted)."""
    from . import robot_budget
    line = robot_budget.robot_view()
    if line:
        pace = _pace_view()
        return line if pace in (WORDS["robot_view_none"], WORDS["robot_view_lifted"]) else f"{line} {pace}"
    return _pace_view()


def _pace_view() -> str:
    v = _verdict_any()
    if not v or v.get("mode") != "enforce":
        return WORDS["robot_view_none"]
    if v.get("lifted"):
        return WORDS["robot_view_lifted"]
    est = estimate()
    if est is None:
        return WORDS["robot_view_none"]
    st = _state()
    fmt = {"spent": _n(est["spent_robot"]), "allowance": _n(est["allowance"]), "line": _n(est["line"])}
    if st is not None or _triggered(est):
        return WORDS["robot_view_paced"].format(**fmt, resume=_hm(resume_estimate(est, st)))
    return WORDS["robot_view"].format(**fmt)


def settings_lines(cap: float) -> list[str]:
    from . import robot_budget
    budget = robot_budget.settings_line()
    v = _verdict_any()
    if budget:
        if not v or v.get("mode") != "enforce" or v.get("lifted"):
            return [budget]
        share = float(v["robot_share"]) if v.get("robot_share") is not None else SHARE_DEFAULT
        return [budget, WORDS["plan_share"].format(allowance=_n(float(v.get("allowance") or 0.0)),
                                                   share=_n(round(share * 100, 1)),
                                                   reserve=_n(round(100 - share * 100, 1)))]
    if not v or v.get("mode") != "enforce":
        return []
    allowance = _n(float(v.get("allowance") or 0.0))
    if v.get("lifted"):
        return [WORDS["lifted"].format(cap=f"{_n(cap)} credits" if cap > 0 else WORDS["no_cap"], allowance=allowance)]
    share = float(v["robot_share"]) if v.get("robot_share") is not None else SHARE_DEFAULT
    return [WORDS["plan_share"].format(allowance=allowance, share=_n(round(share * 100, 1)),
                                       reserve=_n(round(100 - share * 100, 1))), WORDS["caps_note"]]
