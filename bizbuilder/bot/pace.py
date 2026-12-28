from __future__ import annotations

import itertools
import json
import logging
import math
import re
import threading
import time
from dataclasses import dataclass
from typing import Any

from .. import db

log = logging.getLogger("bizbuilder.bot.pace")

clock = time.time

db.register_schema("""
CREATE TABLE IF NOT EXISTS bot_requests(id TEXT PRIMARY KEY, ts REAL NOT NULL, task_id TEXT, kind TEXT DEFAULT 'task');
CREATE INDEX IF NOT EXISTS bot_requests_ts ON bot_requests(ts);
""")


GRID_S = 1800.0
WEEK_S = 7 * 86400.0
DAY_S = 86400.0
BINS = int(WEEK_S // GRID_S)
DAY_BINS = int(DAY_S // GRID_S)
HORIZON_S = 96 * 3600.0
CEILING = 0.5
MARGIN = 0.02
MARGIN_MIN = 0.03
FLOOR = 0.005
RESERVE = 0.10
RESERVE_SHARE = 0.25
LEND = 0.5
CAP_SHARE, CAP_MIN, CAP_MAX = 0.2, 0.4, 0.35
START = 1 / 7
ALPHA, K_MIN, K_MAX = 0.2, 0.5, 3.0
CACHE_S = 2.0
RESERVATION_TTL_S = 900.0
WAITER_TTL_S = 900.0
MIN_WAIT_S, MAX_WAIT_S = 30.0, WEEK_S
SLOW = 0.7
TYPICAL_TASK = 0.008
TYPICAL_TURN = 0.004
REQUEST_REPLAY_S = 30 * 86400.0
UPSELL_EVERY_S = 86400.0
REQUEST_LOW = 0.2
STATE_KEY = "bot.pace_state"
BIAS_KEY = "bot.pace_bias"
PLAN_KEY = "bot.pace_plan"
DEEP_AVAILABLE = True

PLAN_TABLE: dict[str, dict[str, Any]] = {
    "none": {"title": "No bot plan", "requests": 0, "credits": 0.0, "min_every_s": 86400.0, "deep": False},
    "invite": {"title": "Invite trial", "requests": 3, "credits": 0.4, "min_every_s": 86400.0, "deep": False},
    "bot8": {"title": "Bot Lite", "requests": 10, "credits": 1.2, "min_every_s": 6 * 3600.0, "deep": False},
    "bot15": {"title": "Bot Plus", "requests": 50, "credits": 4.0, "min_every_s": 2 * 3600.0, "deep": False},
    "bot29": {"title": "Bot Pro", "requests": 200, "credits": 10.0, "min_every_s": 1800.0, "deep": True},
    "starter": {"title": "Bot + Business Builder", "requests": 200, "credits": 12.0, "min_every_s": 1800.0,
                "deep": True},
    "base": {"title": "Full auto workspace", "requests": 200, "credits": 20.0, "min_every_s": 1800.0, "deep": True},
    "pro": {"title": "Pro", "requests": 200, "credits": 40.0, "min_every_s": 1800.0, "deep": True},
    "base5x": {"title": "Full auto workspace (5x)", "requests": 200, "credits": 40.0, "min_every_s": 1800.0,
               "deep": True},
    "base20x": {"title": "Full auto workspace (20x)", "requests": 200, "credits": 40.0, "min_every_s": 1800.0,
                "deep": True},
    "lifetime": {"title": "Lifetime membership", "requests": 200, "credits": 12.0, "min_every_s": 1800.0,
                 "deep": True},
    "local": {"title": "This computer", "requests": 1000, "credits": 20.0, "min_every_s": 1800.0, "deep": False},
    "unknown": {"title": "Your plan", "requests": 3, "credits": 0.4, "min_every_s": 86400.0, "deep": False},
}
LADDER = ("bot8", "bot15", "bot29", "starter")
PRICES = {"bot8": 8, "bot15": 15, "bot29": 29, "starter": 49}
PLANS_URL = "https://bot.hyperc.com/app/bot/plans"

WORDS = {
    "paced": {"en": "Paused by your plan's pace until {when} — I'll pick this up then.",
              "es": "En pausa por el ritmo de tu plan hasta las {when}; lo retomo entonces.",
              "ru": "Пауза по лимиту тарифа до {when} — продолжу тогда."},
    "paced_soon": {"en": "Paused by your plan's pace for a few minutes — I'll pick this up by itself.",
                   "es": "En pausa unos minutos por el ritmo de tu plan; lo retomo solo.",
                   "ru": "Небольшая пауза по лимиту тарифа — продолжу сам."},
    "too_big": {"en": "This step costs more than your plan allows at once — I'll split the work.",
                "es": "Este paso cuesta más de lo que tu plan permite de una vez; dividiré el trabajo.",
                "ru": "Этот шаг дороже, чем тариф позволяет за раз, — разобью работу на части."},
    "no_plan": {"en": "Your account has no bot plan yet — pick one to start: {url}",
                "es": "Tu cuenta aún no tiene un plan del bot; elige uno para empezar: {url}",
                "ru": "У аккаунта пока нет тарифа бота — выберите тариф: {url}"},
    "requests_out": {"en": "This week's requests are used — the next one is free at {when}.",
                     "es": "Las solicitudes de esta semana se agotaron; la próxima queda libre a las {when}.",
                     "ru": "Запросы на эту неделю закончились — следующий освободится в {when}."},
    "bad_request": {"en": "That request could not be counted — try again.",
                    "es": "No se pudo contar esa solicitud; inténtalo de nuevo.",
                    "ru": "Не удалось учесть запрос — попробуйте ещё раз."},
    "state_ok": {"en": "On pace.", "es": "Al ritmo del plan.", "ru": "В пределах тарифа."},
    "state_slowed": {"en": "Slowed so the plan lasts the week.",
                     "es": "Más lento para que el plan dure toda la semana.",
                     "ru": "Замедлено, чтобы тарифа хватило на неделю."},
    "state_paused": {"en": "Background work paused until {when}.",
                     "es": "Trabajo en segundo plano en pausa hasta las {when}.",
                     "ru": "Фоновая работа на паузе до {when}."},
    "state_paused_all": {"en": "Paused until {when}.", "es": "En pausa hasta las {when}.",
                         "ru": "Пауза до {when}."},
    "state_requests_out": {"en": "No requests left until {when}.",
                           "es": "Sin solicitudes hasta las {when}.",
                           "ru": "Запросов нет до {when}."},
    "state_no_plan": {"en": "No bot plan.", "es": "Sin plan del bot.", "ru": "Нет тарифа бота."},
    "tel_plan": {"en": "Plan: {title} — {quota} requests and {budget} credits a week.",
                 "es": "Plan: {title}: {quota} solicitudes y {budget} créditos por semana.",
                 "ru": "Тариф: {title} — {quota} запросов и {budget} кредитов в неделю."},
    "tel_no_plan": {"en": "Plan: none — you can talk, but work needs a bot plan.",
                    "es": "Plan: ninguno; puedes conversar, pero el trabajo requiere un plan del bot.",
                    "ru": "Тариф: нет — можно общаться, но для работы нужен тариф бота."},
    "tel_week": {"en": "This week: {pct} % of the budget used, {left} of {quota} requests left.",
                 "es": "Esta semana: {pct} % del presupuesto usado, quedan {left} de {quota} solicitudes.",
                 "ru": "На этой неделе: израсходовано {pct} % бюджета, осталось {left} из {quota} запросов."},
    "tel_ok": {"en": "Pace: normal.", "es": "Ritmo: normal.", "ru": "Темп: обычный."},
    "tel_no_budget": {"en": "This week: no budget for work.", "es": "Esta semana: sin presupuesto para trabajo.",
                      "ru": "На этой неделе: бюджета на работу нет."},
    "tel_no_work": {"en": "Pace: work waits until the member picks a plan; say so once if they ask for work.",
                    "es": "Ritmo: el trabajo espera a que el miembro elija un plan; dilo una vez si pide trabajo.",
                    "ru": "Темп: работа ждёт выбора тарифа — скажите об этом один раз, если попросят работу."},
    "tel_slowed": {"en": "Pace: slowed so the plan lasts the week — mention it once if the member waits.",
                   "es": "Ritmo: más lento para que el plan dure la semana; menciónalo una vez si el miembro espera.",
                   "ru": "Темп: замедлен, чтобы тарифа хватило на неделю, — скажите об этом один раз, если "
                         "участник ждёт."},
    "tel_paused": {"en": "Pace: background work paused until {when}; chat still works.",
                   "es": "Ritmo: trabajo en segundo plano en pausa hasta las {when}; el chat sigue funcionando.",
                   "ru": "Темп: фоновая работа на паузе до {when}; чат работает."},
    "tel_paused_all": {"en": "Pace: paused until {when}.", "es": "Ritmo: en pausa hasta las {when}.",
                       "ru": "Темп: пауза до {when}."},
    "tel_requests_out": {"en": "Requests: none left until {when} — talking is free.",
                         "es": "Solicitudes: ninguna hasta las {when}; conversar es gratis.",
                         "ru": "Запросы: закончились до {when} — общение бесплатно."},
    "upsell_slowed": {"en": "Your plan is running slow this week — {title} gives you more room ({price}/mo).",
                      "es": "Tu plan va lento esta semana; {title} te da más margen ({price}/mes).",
                      "ru": "На этой неделе тариф работает медленнее — {title} даёт больше ({price}/мес)."},
    "upsell_paused": {"en": "Your plan's budget is paused for now — {title} gives you more ({price}/mo).",
                      "es": "El presupuesto de tu plan está en pausa; {title} te da más ({price}/mes).",
                      "ru": "Бюджет тарифа сейчас на паузе — {title} даёт больше ({price}/мес)."},
    "upsell_requests": {"en": "Requests are running low — {title} gives {quota} a week ({price}/mo).",
                        "es": "Te quedan pocas solicitudes; {title} da {quota} por semana ({price}/mes).",
                        "ru": "Запросы заканчиваются — {title} даёт {quota} в неделю ({price}/мес)."},
}


@dataclass
class Admit:
    ok: bool
    wait_s: float = 0.0
    resume_at: float | None = None
    code: str = ""
    words: str = ""
    ticket: int = 0
    est: float = 0.0

    def __bool__(self) -> bool:
        return bool(self.ok)



def lookahead_rate(room: float, exits: list[float], grid: float, steps: int) -> float:
    best = math.inf
    acc = 0.0
    n = len(exits)
    for j in range(max(1, int(steps))):
        acc += exits[j] if j < n else 0.0
        v = (room + acc) / ((j + 1) * grid)
        if v < best:
            best = v
    return max(0.0, best)


def capacity(B: float, share: float = CAP_SHARE, least: float = CAP_MIN, most: float = CAP_MAX) -> float:
    """The task bucket's capacity: ``share``·B, at least ``least`` credits, at most ``most``·B."""
    return max(0.0, min(max(share * B, least), most * B))


def older_share(waiting: dict, user: bool, now: float) -> float | None:
    """What a call of kind ``user`` must leave in the task bucket for a call of the other kind that has waited longer (``waiting``: {True: member, False: task} → (since, share, …) | None), else None."""
    other, mine = waiting.get(not user), waiting.get(user)
    if other is None:
        return None
    since = mine[0] if mine is not None else now
    return other[1] if other[0] < since else None


def bucket_ok(avail: float, rest: float, user: bool, lend: float = LEND, older: float | None = None) -> bool:
    """May a call take ``rest`` from the task bucket holding ``avail``?"""
    if older is not None:
        return avail - older >= rest
    if user:
        return avail > 0.0
    return avail >= (1.0 - lend) * rest


def refill(chat: float, level: float, add: float, chat_cap: float, cap: float,
           share: float = RESERVE_SHARE) -> tuple[float, float]:
    """``add`` credits of refill into (the member's reserve, the task bucket): the reserve takes ``share`` of it while below capacity, the task bucket the rest, up to ``cap``."""
    to_chat = min(max(0.0, chat_cap - chat), add * share) if chat < chat_cap else 0.0
    return chat + to_chat, min(cap, level + add - to_chat)


def debit(chat: float, level: float, actual: float, user: bool) -> tuple[float, float]:
    """A spent amount: a member's turn from the reserve first, the rest (and every task) from the task bucket."""
    if user:
        take = min(max(0.0, chat), actual)
        return chat - take, level - (actual - take)
    return chat, level - actual



def _num(v: Any, default: float | None = None) -> float | None:
    if isinstance(v, bool):
        return default
    try:
        f = float(v)
    except (TypeError, ValueError):
        return default
    return f if math.isfinite(f) else default


def _words():
    from . import words
    return words


def _t(key: str, lang: str | None = None, **kw: Any) -> str:
    try:
        return _words().t(WORDS, key, lang, **kw)
    except Exception:
        entry = WORDS.get(key) or {}
        text = entry.get("en", key) if isinstance(entry, dict) else str(entry)
        try:
            return text.format(**kw)
        except (KeyError, IndexError, ValueError):
            return text


def _when(ts: float | None, lang: str | None = None, now: float | None = None) -> str:
    try:
        return _words().when(ts, lang, now=now)
    except Exception:
        return time.strftime("%Y-%m-%d %H:%M UTC", time.gmtime(ts)) if ts else ""


def _setting(key: str, default: Any = None) -> Any:
    try:
        v = db.get_setting(key, None)
    except Exception:
        return default
    return default if v is None else v


def _fmt(v: float) -> str:
    return f"{v:.2f}".rstrip("0").rstrip(".") if v != int(v) else str(int(v))



def _tier_view() -> dict:
    try:
        from .. import tier
        v = tier.view()
        return v if isinstance(v, dict) else {}
    except Exception:
        return {}


def _edition() -> str:
    try:
        from .. import config
        return str(config.EDITION)
    except Exception:
        return "community"


def _limit_count(v: Any) -> int | None:
    f = _num(v)
    return int(f) if f is not None and f >= 0 else None


def _limit_amount(v: Any) -> float | None:
    f = _num(v)
    return f if f is not None and f >= 0 else None


def plan(*, remember: bool = False) -> dict:
    v = _tier_view()
    code = (v.get("plan") or (v.get("wallet") or {}).get("plan")) if v else None
    code = str(code).strip().lower()[:32] if isinstance(code, str) and code.strip() else None
    limits = dict(v.get("limits") or {}) if v else {}
    title = v.get("title") if v else None
    if code is None:
        last = _setting(PLAN_KEY)
        if _edition() != "cloud":
            code = "local"
        elif isinstance(last, dict) and isinstance(last.get("code"), str) and last["code"]:
            code, title = last["code"], last.get("title")
            limits = last.get("limits") if isinstance(last.get("limits"), dict) else {}
        else:
            code = "unknown"
    elif remember:
        _remember_plan(code, title, limits)
    row = PLAN_TABLE.get(code) or PLAN_TABLE["unknown"]
    requests = _limit_count(limits.get("bot_requests_per_week"))
    credits = _limit_amount(limits.get("bot_credits_per_week"))
    every = _limit_amount(limits.get("bot_min_every_s"))
    deep = limits.get("bot_deep") if isinstance(limits.get("bot_deep"), bool) else None
    requests = row["requests"] if requests is None else requests
    credits = float(row["credits"] if credits is None else credits)
    every = float(row["min_every_s"] if every is None else max(every, 1800.0))
    deep_plan = bool(row["deep"]) or deep is True
    if code in PLAN_TABLE or not (isinstance(title, str) and title.strip()):
        title = row["title"]
    return {"code": code, "title": title, "requests_week": int(requests), "credits_week": credits,
            "burst": round(capacity(credits), 6), "daily": round(CEILING * credits, 6),
            "reserve": round(RESERVE * credits, 6), "deep": bool(deep_plan and DEEP_AVAILABLE), "deep_plan": deep_plan,
            "min_every_s": every, "builder_direct": _builder_direct(code), "next": _next(code)}


def _builder_direct(code: str) -> bool:
    try:
        from .. import tier
        v = tier.capability("builder_direct")
        if isinstance(v, bool):
            return v
    except Exception:
        pass
    return code not in LADDER[:3]


def _next(code: str) -> dict | None:
    if code in LADDER:
        i = LADDER.index(code)
        if i + 1 >= len(LADDER):
            return None
        nxt = LADDER[i + 1]
    elif code in ("none", "invite"):
        nxt = LADDER[0]
    else:
        return None
    return {"code": nxt, "title": PLAN_TABLE[nxt]["title"], "price": PRICES[nxt],
            "url": f"{PLANS_URL}?plan={nxt}&from={code}"}


def _remember_plan(code: str, title: Any, limits: dict) -> None:
    keep = {k: limits.get(k) for k in ("bot_requests_per_week", "bot_credits_per_week", "bot_min_every_s", "bot_deep")
            if limits.get(k) is not None}
    rec = {"code": code, "title": title if isinstance(title, str) else None, "limits": keep}
    try:
        if _setting(PLAN_KEY) != rec:
            db.set_setting(PLAN_KEY, rec)
    except Exception as e:
        log.warning("bot plan not remembered: %s", e)



_lock = threading.RLock()
_cache: dict[str, Any] = {"at": None, "data": None}
_reservations: dict[int, dict] = {}
_waiting: dict[bool, tuple[float, float, float] | None] = {True: None, False: None}
_pending_member = {"credits": 0.0}
_tickets = itertools.count(1)


def forget() -> None:
    """Drop the in-memory state (tests; a restart does the same): the history cache, the reservations, the waiters."""
    with _lock:
        _cache.update(at=None, data=None)
        _reservations.clear()
        _waiting.update({True: None, False: None})
        _pending_member["credits"] = 0.0
        _codex_last.clear()
        _codex_metered.clear()


def _history(now: float, last_id: int) -> dict:
    c = _cache.get("data")
    at = _cache.get("at")
    if c is not None and at is not None and 0 <= now - at < CACHE_S and c["last_id"] == last_id:
        return c
    t0 = now - WEEK_S
    bins = [0.0] * BINS
    max_id, fresh = last_id, 0.0
    try:
        rows = db.q("SELECT CAST((ts - ?) / ? AS INTEGER) AS b, SUM(cost_usd) AS s, MAX(id) AS mx, "
                    "SUM(CASE WHEN id > ? THEN cost_usd ELSE 0 END) AS fresh "
                    "FROM usage WHERE ts > ? AND source LIKE 'bot.%' GROUP BY b", (t0, GRID_S, int(last_id), t0))
    except Exception as e:
        log.warning("bot usage not read: %s", e)
        rows = []
    for r in rows:
        b = min(max(int(r.get("b") or 0), 0), BINS - 1)
        s = _num(r.get("s"), 0.0) or 0.0
        bins[b] += max(0.0, s)
        max_id = max(max_id, int(r.get("mx") or 0))
        fresh += max(0.0, _num(r.get("fresh"), 0.0) or 0.0)
    data = {"bins": bins, "s7": sum(bins), "s24": sum(bins[BINS - DAY_BINS:]), "max_id": max_id, "fresh": fresh,
            "last_id": last_id}
    _cache.update(at=now, data=data)
    return data


def _plan_figures(p: dict) -> dict:
    B = max(0.0, float(p.get("credits_week") or 0.0))
    return {"B": B, "D": CEILING * B, "C": capacity(B), "RC": RESERVE * B}


def margin(B: float, share: float = MARGIN, least: float = MARGIN_MIN) -> float:
    """What both walls keep below their bound for in-flight overshoot: ``share``·B, at least ``least`` credits."""
    return max(share * B, least)


def _walls(f: dict, user: bool) -> tuple[float, float]:
    keep = margin(f["B"]) + (0.0 if user else FLOOR * f["B"])
    return f["B"] - keep, f["D"] - keep


def _rate(f: dict, h: dict) -> float:
    """The refill now, credits per second: the look-ahead over both windows toward the tasks' walls."""
    if f["B"] <= 0:
        return 0.0
    w7, w24 = _walls(f, False)
    steps7 = int(HORIZON_S // GRID_S)
    r7 = lookahead_rate(w7 - h["s7"], h["bins"][:steps7], GRID_S, steps7)
    r24 = lookahead_rate(w24 - h["s24"], h["bins"][BINS - DAY_BINS:], GRID_S, DAY_BINS)
    return min(r7, r24)


def _load_state(now: float, f: dict) -> dict:
    st = _setting(STATE_KEY)
    if isinstance(st, dict) and _num(st.get("at")) is not None:
        level, chat = _num(st.get("level"), 0.0), _num(st.get("chat"), f["RC"])
        last_id = st.get("last_id")
        return {"level": min(level, f["C"]), "chat": min(max(chat, -f["B"]), f["RC"]),
                "at": min(float(st["at"]), now), "last_id": int(last_id) if isinstance(last_id, int) else 0}
    try:
        m = db.q1("SELECT MAX(id) AS m FROM usage WHERE source LIKE 'bot.%'")
        last_id = int((m or {}).get("m") or 0)
    except Exception:
        last_id = 0
    return {"level": min(f["C"], START * f["B"]), "chat": f["RC"], "at": now, "last_id": last_id, "new": True}


def _advance(now: float, f: dict) -> tuple[dict, dict, float]:
    """(state advanced to ``now``, the history, the refill rate) — the refill since the state's time, then the bot spend of rows newer than its last id (member turns' share from the reserve)."""
    st = _load_state(now, f)
    h = _history(now, st["last_id"])
    r = _rate(f, h)
    dt = max(0.0, now - st["at"])
    chat, level = refill(st["chat"], st["level"], r * dt, f["RC"], f["C"])
    fresh = h["fresh"] if h["max_id"] > st["last_id"] else 0.0
    member = min(fresh, _pending_member["credits"])
    chat, level = debit(chat, level, member, True)
    chat, level = debit(chat, level, fresh - member, False)
    level = max(level, -f["C"])
    return ({"level": level, "chat": chat, "at": now, "last_id": h["max_id"], "member_debited": member},
            h, r)


def _save(st: dict) -> None:
    """Persist an advanced state (admit / settle only — GETs never write)."""
    _pending_member["credits"] = max(0.0, _pending_member["credits"] - float(st.get("member_debited") or 0.0))
    try:
        db.set_setting(STATE_KEY, {"level": round(st["level"], 9), "chat": round(st["chat"], 9),
                                   "at": st["at"], "last_id": int(st["last_id"])})
    except Exception as e:
        log.warning("bot pace state not saved: %s", e)
    c = _cache.get("data")
    if c is not None and c["last_id"] != st["last_id"]:
        _cache["data"] = {**c, "last_id": int(st["last_id"]), "fresh": 0.0}


def _bias() -> float:
    k = _num(_setting(BIAS_KEY, 1.0), 1.0)
    return min(K_MAX, max(K_MIN, k if k is not None else 1.0))


def _live_reservations(now: float) -> list[dict]:
    for t in [t for t, r in _reservations.items() if now - r["ts"] > RESERVATION_TTL_S]:
        _reservations.pop(t, None)
    return list(_reservations.values())


def _live_waiters(now: float) -> dict:
    for k, w in list(_waiting.items()):
        if w is not None and w[2] is not None and now > w[2] + WAITER_TTL_S:
            _waiting[k] = None
    return {k: (w[0], w[1]) if w is not None else None for k, w in _waiting.items()}


def _cum(exits: list[float]) -> list[float]:
    return list(itertools.accumulate(exits))


def _exit_wait(excess: float, exits: list[float]) -> float | None:
    """Seconds until ``excess`` credits have left the window (None: not within it)."""
    if excess <= 0:
        return 0.0
    for j, c in enumerate(_cum(exits)):
        if c >= excess - 1e-12:
            return (j + 1) * GRID_S
    return None


COVER_CAP_SHARE = 0.95


def _decide(user: bool, est: float, now: float, f: dict, st: dict, h: dict, r: float, k: float,
            reservations: list[dict], waiting: dict, whole: bool = False) -> dict:
    """The admission test of one call (pure): {ok, code, wait_s, from_chat, rest, need, exp}."""
    exp, need = est * k, est * max(1.0, k)
    f_chat = sum(x["chat"] for x in reservations)
    f_task = sum(x["task"] for x in reservations)
    f_need = sum(x["need"] for x in reservations)
    w7, w24 = _walls(f, user)
    out = {"exp": exp, "need": need, "from_chat": 0.0, "rest": exp}
    if need > min(w7, w24) + 1e-12:
        return {**out, "ok": False, "code": "too_big", "wait_s": MAX_WAIT_S}
    from_chat = min(max(0.0, st["chat"] - f_chat), exp) if user else 0.0
    rest = exp - from_chat
    out.update(from_chat=from_chat, rest=rest)
    waits: list[float] = []
    code = ""
    older = older_share(waiting, user, now)
    avail = st["level"] - f_task
    cover = min(rest, COVER_CAP_SHARE * f["C"]) if whole else None
    covered = cover is None or older is not None or avail >= cover - 1e-12
    if rest > 1e-15 and not (bucket_ok(avail, rest, user, LEND, older) and covered):
        if older is not None:
            target = older + rest
        elif user:
            target = 1e-9
        else:
            target = (1.0 - LEND) * rest
        if cover is not None and older is None:
            target = max(target, cover)
        if f_need > 0:
            r = _rate(f, {**h, "s7": h["s7"] + f_need, "s24": h["s24"] + f_need})
        to_task = r * ((1.0 - RESERVE_SHARE) if st["chat"] < f["RC"] else 1.0)
        waits.append((target - avail) / to_task if to_task > 0 else GRID_S)
        code = "paced"
    for s, wall, exits, name in ((h["s7"], w7, h["bins"], "week_used"),
                                 (h["s24"], w24, h["bins"][BINS - DAY_BINS:], "day_used")):
        excess = s + f_need + need - wall
        if excess > 1e-12:
            if f_need > 0 and s + need - wall <= 1e-12:
                waits.append(MIN_WAIT_S)
            else:
                w = _exit_wait(s + need - wall, exits)
                waits.append(w if w is not None else MAX_WAIT_S)
            code = code or name
    if not waits:
        return {**out, "ok": True, "code": "", "wait_s": 0.0}
    return {**out, "ok": False, "code": code, "wait_s": min(MAX_WAIT_S, max(MIN_WAIT_S, max(waits)))}


def _refusal_words(code: str, resume_at: float | None, lang: str | None, now: float, p: dict) -> str:
    if code == "no_plan":
        nxt = p.get("next") or {}
        return _t("no_plan", lang, url=nxt.get("url") or PLANS_URL)
    if code == "too_big":
        return _t("too_big", lang)
    if code == "requests_out":
        return _t("requests_out", lang, when=_when(resume_at, lang, now))
    if resume_at is None or resume_at - now < 15 * 60:
        return _t("paced_soon", lang)
    return _t("paced", lang, when=_when(resume_at, lang, now))


def _lang() -> str:
    try:
        return _words().current_lang()
    except Exception:
        return "en"



def admit(mode: str, est: float, *, user_turn: bool = False, now: float | None = None,
          biased: bool = True, whole: bool = False) -> Admit:
    """May the bot make one call of estimated cost ``est`` (credits, pace.estimate) now?"""
    now = clock() if now is None else float(now)
    user = bool(user_turn) and str(mode or "chat") == "chat"
    e = _num(est, None)
    est_f = max(0.0, e) if e is not None else TYPICAL_TASK
    lang = _lang()
    p = plan(remember=True)
    f = _plan_figures(p)
    if f["B"] <= 0:
        resume = now + 3600.0
        return Admit(False, 3600.0, resume, "no_plan", _refusal_words("no_plan", resume, lang, now, p), est=est_f)
    with _lock:
        st, h, r = _advance(now, f)
        k = _bias() if biased else 1.0
        d = _decide(user, est_f, now, f, st, h, r, k, _live_reservations(now), _live_waiters(now), whole=whole)
        _save(st)
        if d["ok"]:
            ticket = next(_tickets)
            _reservations[ticket] = {"chat": d["from_chat"], "task": d["rest"], "need": d["need"], "ts": now,
                                     "user": user, "est": est_f}
            _waiting[user] = None
            return Admit(True, 0.0, None, "", "", ticket, est_f)
        resume = now + d["wait_s"]
        w = _waiting.get(user)
        share = 0.0 if user else (1.0 - LEND) * d["exp"]
        _waiting[user] = (w[0] if w else now, share, resume)
    return Admit(False, d["wait_s"], resume, d["code"], _refusal_words(d["code"], resume, lang, now, p), est=est_f)


def settle(est: Any, actual: Any = None, *, ticket: int | None = None, learn: bool = True) -> None:
    try:
        if isinstance(est, Admit):
            if not est.ok:
                return
            ticket = ticket or est.ticket
            est = est.est
        e = _num(est, None)
        a = _num(actual, None)
        with _lock:
            res = _reservations.pop(int(ticket), None) if ticket else None
            if res is None and e is not None:
                same = sorted((r["ts"], t) for t, r in _reservations.items() if abs(r["est"] - e) <= 1e-12)
                if same:
                    res = _reservations.pop(same[0][1], None)
            if res is not None and res["user"] and a is not None and a > 0:
                _pending_member["credits"] += a
            if learn and e is not None and e > 0 and a is not None and a > 0:
                k = (1 - ALPHA) * _bias() + ALPHA * min(10.0, a / e)
                try:
                    db.set_setting(BIAS_KEY, round(min(K_MAX, max(K_MIN, k)), 6))
                except Exception as ex:
                    log.warning("bot pace bias not saved: %s", ex)
            _cache.update(at=None)
    except Exception as ex:
        log.warning("pace.settle failed: %s", ex)


def _text_len(v: Any) -> int:
    if v is None:
        return 0
    if isinstance(v, str):
        return len(v)
    try:
        return len(json.dumps(v, ensure_ascii=False, default=str))
    except (TypeError, ValueError):
        return len(str(v))


TOKEN_CHARS = 3.5
MESSAGE_TOKENS = 4
TOOLS_TOKENS = 600


def estimate(messages: Any, max_tokens: Any = 700, model: str | None = None) -> float:
    """The credits a call may cost at most, at the member's price (robot_models.price): every input token as an uncached one at the peak price, plus ``max_tokens`` of output."""
    n_chars, n_msgs = 0, 0
    for m in messages if isinstance(messages, (list, tuple)) else [messages]:
        n_msgs += 1
        if isinstance(m, dict):
            n_chars += _text_len(m.get("content")) + _text_len(m.get("tool_calls")) + _text_len(m.get("name"))
        else:
            n_chars += _text_len(m)
    tin = n_chars / TOKEN_CHARS + MESSAGE_TOKENS * n_msgs + TOOLS_TOKENS
    tout = max(0.0, _num(max_tokens, 700.0) or 0.0)
    try:
        from .. import robot_models
        pr = dict(robot_models.price(model))
        lc = pr.get("long_context") or None
        if isinstance(lc, dict) and tin > (_num(lc.get("above"), 0) or 0) > 0:
            pr.update({k: lc[k] for k in ("miss", "out") if k in lc})
        miss, out = _num(pr.get("miss"), None), _num(pr.get("out"), None)
        if miss is None or out is None:
            raise ValueError("no price")
    except Exception:
        from .. import llm
        miss = max(p["miss"] for p in llm.PRICES.values()) * llm.HUB_MARGIN
        out = max(p["out"] for p in llm.PRICES.values()) * llm.HUB_MARGIN
    return round(max(0.0, (tin * miss + tout * out) / 1e6), 8)


CODEX_CACHE_TRUST = 0.9
CODEX_OUT_TOKENS = 4096
CODEX_OUT_MAX = 32768
CODEX_LAST_KEEP = 64
_codex_last: dict[str, tuple[int, int, int]] = {}
CODEX_SOURCE = "bot.codex"
CODEX_METERED_KEEP = 1024
_codex_metered: dict[str, float] = {}
IMAGE_EST_TOKENS = 1024
_DATA_IMAGE_RE = re.compile(rb'"(?:image_url|url)"\s*:\s*"(data:image/[A-Za-z0-9.+-]{1,40};base64,[A-Za-z0-9+/=\\]*)"')


def note_codex_call(run_id: Any, tokens_in: Any, cached: Any = 0, tokens_out: Any = 0) -> None:
    try:
        tin, c, tout = int(tokens_in or 0), int(cached or 0), int(tokens_out or 0)
    except (TypeError, ValueError):
        return
    if not run_id or tin <= 0:
        return
    with _lock:
        _codex_last.pop(str(run_id), None)
        _codex_last[str(run_id)] = (tin, max(0, min(c, tin)), max(0, tout))
        while len(_codex_last) > CODEX_LAST_KEEP:
            _codex_last.pop(next(iter(_codex_last)))


def codex_last(run_id: Any) -> tuple[int, int, int] | None:
    """(tokens in, cached, out) of `run_id`'s last call: the proxy's note, else its newest bot usage row, else None."""
    if not run_id:
        return None
    with _lock:
        got = _codex_last.get(str(run_id))
    if got:
        return got
    try:
        r = db.q1("SELECT tokens_in, tokens_cached, tokens_out FROM usage WHERE run_id=? AND source LIKE 'bot.%' "
                  "ORDER BY id DESC LIMIT 1", (str(run_id),))
    except Exception:
        return None
    if not r or not int(r.get("tokens_in") or 0):
        return None
    return int(r["tokens_in"]), int(r.get("tokens_cached") or 0), int(r.get("tokens_out") or 0)


def forget_codex(run_id: Any) -> None:
    with _lock:
        _codex_last.pop(str(run_id or ""), None)


def codex_metering(run_id: Any) -> None:
    """The LLM proxy took a call of `run_id`: from now on its calls are the proxy's to meter (codex_metered)."""
    if not run_id:
        return
    with _lock:
        _codex_metered.setdefault(str(run_id), clock())
        while len(_codex_metered) > CODEX_METERED_KEEP:
            _codex_metered.pop(next(iter(_codex_metered)))


def codex_metered(run_id: Any) -> bool:
    """Whether the LLM proxy meters `run_id`'s calls (its rows are written there: a rollout's count is no row)."""
    with _lock:
        return bool(run_id) and str(run_id) in _codex_metered


def codex_body_chars(body: Any) -> float:
    if isinstance(body, str):
        body = body.encode("utf-8", "replace")
    if not isinstance(body, (bytes, bytearray)):
        return float(_text_len(body))
    n = float(len(body))
    if b"data:image/" not in body:
        return n
    pad = IMAGE_EST_TOKENS * TOKEN_CHARS
    for m in _DATA_IMAGE_RE.finditer(body):
        n += pad - len(m.group(1))
    return max(0.0, n)


def meter_codex(adm: Any, run_id: Any, model: str | None, usage: Any = None, *, fallback: Any = None,
                charge: Any = None) -> float:
    actual = 0.0
    with _lock:
        try:
            from .. import llm
            rid = str(run_id) if run_id else None
            ch = _num(charge, None)
            ch = ch if ch is not None and ch >= 0 else None
            tin = cached = tout = 0
            if usage:
                try:
                    tin, cached, tout = (max(0, int(x or 0)) for x in tuple(usage)[:3])
                except (TypeError, ValueError):
                    tin = cached = tout = 0
            if tin > 0:
                note_codex_call(rid, tin, cached, tout)
                actual = float(llm.record_usage(CODEX_SOURCE, model or "", tin, min(cached, tin), tout, None, rid,
                                                charge=ch) or 0.0)
            else:
                f = ch if ch is not None else _num(fallback, None)
                if f is not None and f > 0:
                    actual = float(llm.record_usage(CODEX_SOURCE, model or "", 0, 0, 0, None, rid, charge=f) or 0.0)
        except Exception as e:
            log.warning("bot codex call not metered: %s", e)
        settle(adm, actual if actual > 0 else None, learn=False)
    return actual


def estimate_codex(body_chars: Any, max_tokens: Any = None, model: str | None = None, *,
                   last: tuple[int, int, int] | None = None) -> float:
    """The credits one Codex call of ``body_chars`` request characters may cost, cache-aware (see above): ``last`` = (tokens in, cached, out) of the run's previous call (codex_last)."""
    tin = max(0.0, _num(body_chars, 0.0) or 0.0) / TOKEN_CHARS + TOOLS_TOKENS
    try:
        tout = float(max_tokens) if max_tokens not in (None, "") else float(CODEX_OUT_TOKENS)
    except (TypeError, ValueError):
        tout = float(CODEX_OUT_TOKENS)
    tout = min(max(tout, 0.0), float(CODEX_OUT_MAX))
    cached = 0.0
    if last:
        cached = min(tin, max(0.0, float(last[0] or 0)) * CODEX_CACHE_TRUST)
    try:
        from .. import robot_models
        pr = dict(robot_models.price(model))
        lc = pr.get("long_context") or None
        if isinstance(lc, dict) and tin > (_num(lc.get("above"), 0) or 0) > 0:
            pr.update({k: lc[k] for k in ("hit", "miss", "out") if k in lc})
        hit, miss, out = _num(pr.get("hit"), None), _num(pr.get("miss"), None), _num(pr.get("out"), None)
        if miss is None or out is None:
            raise ValueError("no price")
        if hit is None:
            hit = miss
    except Exception:
        from .. import llm
        hit = max(p["hit"] for p in llm.PRICES.values()) * llm.HUB_MARGIN
        miss = max(p["miss"] for p in llm.PRICES.values()) * llm.HUB_MARGIN
        out = max(p["out"] for p in llm.PRICES.values()) * llm.HUB_MARGIN
    return round(max(0.0, (cached * hit + (tin - cached) * miss + tout * out) / 1e6), 8)


def spent(window_s: float, now: float | None = None) -> float:
    """The bot's spend (usage rows with source ``bot.*``) over the trailing ``window_s`` seconds."""
    now = clock() if now is None else float(now)
    w = max(0.0, _num(window_s, 0.0) or 0.0)
    try:
        r = db.q1("SELECT SUM(cost_usd) AS s FROM usage WHERE ts > ? AND ts <= ? AND source LIKE 'bot.%'",
                  (now - w, now))
    except Exception:
        return 0.0
    return max(0.0, _num((r or {}).get("s"), 0.0) or 0.0)



def _request_figures(quota: int) -> tuple[float, float]:
    """(bucket capacity, refill per second) of a weekly quota."""
    return float(max(2, math.ceil(quota / 2))), quota / WEEK_S


def _request_level(now: float, quota: int) -> tuple[float, list[float]]:
    """(the request bucket's level now, the timestamps of the last 7 days' requests) — replayed from the ledger over REQUEST_REPLAY_S, starting full."""
    cap, rate = _request_figures(quota)
    rows = db.q("SELECT ts FROM bot_requests WHERE ts > ? AND ts <= ? ORDER BY ts", (now - REQUEST_REPLAY_S, now))
    level, prev = cap, None
    for r in rows:
        ts = float(r["ts"])
        if prev is not None:
            level = min(cap, level + rate * (ts - prev))
        level -= 1.0
        prev = ts
    if prev is not None:
        level = min(cap, level + rate * (now - prev))
    week = [float(r["ts"]) for r in rows if float(r["ts"]) > now - WEEK_S]
    return level, week


def _requests_view(now: float, quota: int) -> dict:
    if quota <= 0:
        return {"used": 0, "quota": 0, "left": 0, "now": 0, "next_at": None}
    level, week = _request_level(now, quota)
    _cap, rate = _request_figures(quota)
    left = max(0, quota - len(week))
    can = max(0, min(left, int(math.floor(level + 1e-9))))
    next_at = None
    if can <= 0:
        t_bucket = now + max(0.0, (1.0 - level) / rate) if rate > 0 else None
        t_week = (week[len(week) - quota] + WEEK_S) if len(week) >= quota else now
        cands = [t for t in (t_bucket, t_week) if t is not None]
        next_at = max(cands) if cands else None
    return {"used": len(week), "quota": quota, "left": left, "now": can, "next_at": next_at}


def take_request(request_id: Any, *, kind: str = "task", task_id: str | None = None,
                 now: float | None = None) -> Admit:
    now = clock() if now is None else float(now)
    lang = _lang()
    rid = str(request_id or "").strip()[:200]
    if not rid:
        return Admit(False, 0.0, None, "bad_request", _t("bad_request", lang))
    kind = str(kind or "task").strip()[:32] or "task"
    tid = task_id if task_id is not None else (rid if kind == "task" else None)
    p = plan(remember=True)
    quota = int(p.get("requests_week") or 0)
    with _lock:
        try:
            if db.q1("SELECT 1 AS x FROM bot_requests WHERE id=?", (rid,)):
                return Admit(True, code="already")
            if quota <= 0:
                resume = now + 3600.0
                return Admit(False, 3600.0, resume, "no_plan", _refusal_words("no_plan", resume, lang, now, p))
            v = _requests_view(now, quota)
            if v["now"] >= 1:
                db.x("INSERT OR IGNORE INTO bot_requests(id, ts, task_id, kind) VALUES (?,?,?,?)",
                     (rid, now, str(tid)[:200] if tid else None, kind))
                return Admit(True)
        except Exception as e:
            log.warning("bot request ledger failed: %s", e)
            raise
    resume = v["next_at"] or now + 3600.0
    return Admit(False, max(0.0, resume - now), resume, "requests_out",
                 _refusal_words("requests_out", resume, lang, now, p))



def status(now: float | None = None, lang: str | None = None) -> dict:
    now = clock() if now is None else float(now)
    lang = lang or _lang()
    p = plan()
    f = _plan_figures(p)
    with _lock:
        if f["B"] > 0:
            st, h, r = _advance(now, f)
            k = _bias()
            res, waiters = _live_reservations(now), _live_waiters(now)
            task = _decide(False, TYPICAL_TASK, now, f, st, h, r, k, res, waiters)
            turn = _decide(True, TYPICAL_TURN, now, f, st, h, r, k, res, waiters)
        else:
            st, h, r = {"level": 0.0, "chat": 0.0}, {"s7": spent(WEEK_S, now), "s24": spent(DAY_S, now)}, 0.0
            task = turn = {"ok": False, "wait_s": 0.0}
    try:
        req = _requests_view(now, int(p.get("requests_week") or 0))
    except Exception as e:
        log.warning("bot requests not read: %s", e)
        req = {"used": 0, "quota": int(p.get("requests_week") or 0), "left": 0, "now": 0, "next_at": None}
    nominal = _walls(f, False)[0] / WEEK_S if f["B"] > 0 else 0.0
    resume = None
    if f["B"] <= 0:
        state, words = "no_plan", _t("state_no_plan", lang)
    elif not task["ok"]:
        state, resume = "paused", now + task["wait_s"]
        key = "state_paused" if turn["ok"] else "state_paused_all"
        words = _t(key, lang, when=_when(resume, lang, now))
    elif req["quota"] > 0 and req["now"] <= 0:
        state, resume = "requests_out", req["next_at"]
        words = _t("state_requests_out", lang, when=_when(resume, lang, now))
    elif nominal > 0 and r < SLOW * nominal:
        state, words = "slowed", _t("state_slowed", lang)
    else:
        state, words = "ok", _t("state_ok", lang)
    try:
        from . import store
        searches = int(_num(store.setting("bot.searches_week", 0), 0) or 0)
    except Exception:
        searches = int(_num(_setting("bot.searches_week", 0), 0) or 0)
    B = f["B"]
    return {"state": state, "plan": {"code": p["code"], "title": p["title"]},
            "week": {"spent": round(h["s7"], 6), "budget": B, "pct": int(round(100 * h["s7"] / B)) if B > 0 else 0},
            "day": {"spent": round(h["s24"], 6), "cap": f["D"]},
            "bucket": {"level": round(st["level"], 6), "cap": round(f["C"], 6), "rate_h": round(r * 3600, 6),
                       "reserve": round(st["chat"], 6), "reserve_cap": round(f["RC"], 6)},
            "requests": req, "resume_at": resume, "searches_week": searches, "chat_ok": bool(turn["ok"]),
            "words": words}


def telemetry_block(lang: str | None = None) -> str:
    """Three short lines for the system prompt in the member's language: the plan, the week, the pace."""
    lang = lang or _lang()
    try:
        st = status(lang=lang)
        p = plan()
    except Exception as e:
        log.warning("bot telemetry failed: %s", e)
        return ""
    if st["state"] == "no_plan":
        return "\n".join([_t("tel_no_plan", lang), _t("tel_no_budget", lang), _t("tel_no_work", lang)])
    req = st["requests"]
    lines = [_t("tel_plan", lang, title=p["title"], quota=req["quota"], budget=_fmt(st["week"]["budget"])),
             _t("tel_week", lang, pct=st["week"]["pct"], left=req["left"], quota=req["quota"])]
    when = _when(st.get("resume_at"), lang)
    if st["state"] == "paused":
        lines.append(_t("tel_paused" if st["chat_ok"] else "tel_paused_all", lang, when=when))
    elif st["state"] == "requests_out":
        lines.append(_t("tel_requests_out", lang, when=when))
    elif st["state"] == "slowed":
        lines.append(_t("tel_slowed", lang))
    else:
        lines.append(_t("tel_ok", lang))
    return "\n".join(lines)


def recommend(chat_id: Any = None, now: float | None = None) -> dict | None:
    now = clock() if now is None else float(now)
    lang = _lang()
    p = plan()
    nxt = p.get("next")
    if not nxt:
        return None
    st = status(now, lang)
    req = st["requests"]
    low = req["quota"] > 0 and req["left"] <= REQUEST_LOW * req["quota"]
    if st["state"] not in ("slowed", "paused", "requests_out") and not low:
        return None
    with _lock:
        last = _num(_setting("bot.last_upsell_at", 0), 0.0) or 0.0
        if 0 <= now - last < UPSELL_EVERY_S:
            return None
        try:
            db.set_setting("bot.last_upsell_at", now)
        except Exception as e:
            log.warning("bot upsell not remembered: %s", e)
            return None
    price = f"${nxt['price']}"
    if st["state"] == "requests_out" or low:
        quota = PLAN_TABLE.get(nxt["code"], {}).get("requests", "")
        text = _t("upsell_requests", lang, title=nxt["title"], quota=quota, price=price)
    elif st["state"] == "paused":
        text = _t("upsell_paused", lang, title=nxt["title"], price=price)
    else:
        text = _t("upsell_slowed", lang, title=nxt["title"], price=price)
    log.info("bot upgrade offered in %s: %s → %s", chat_id, p["code"], nxt["code"])
    return {"words": text, "url": nxt["url"], "plan": nxt["code"], "title": nxt["title"], "price": nxt["price"],
            "next": dict(nxt), "reason": st["state"] if st["state"] != "ok" else "requests_low"}
