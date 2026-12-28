"""Demo mode: a safe, repeatable showcase on the Playground market."""
from __future__ import annotations

import threading

from . import appstore, browser, businesses, db, events, orchestrator, safety

MARKET = "t5market"
NAME = "Demo — T5 Games Market"
SETTINGS = {
    "exec_model": "deepseek-flash",
    "flash_model": "deepseek-flash",
    "daily_llm_usd_per_business": 1.5,
    "daily_llm_usd_total": 3.0,
    "daily_fits_per_business": 1,
    "robots_enabled": True,
}
STEER = ("This is a LIVE DEMO in front of an audience. Go for the fastest first menu: the market's public API, "
         "the smallest data that is enough, short steps, `hcb progress` after each one. Never pay for anything and "
         "never commit a trade: stop at a trade proposal with the market's checkout link (autopilot is locked off).")


_lock = threading.Lock()

WORDS = {
    "buy_first": "The demo runs on the Playground market (“{name}”), which has a price in HyperC's Market Store now: "
                 "{price} ({credits} credits). Buy it there first — once — then press Start demo again; the demo "
                 "itself never buys or pays for anything.",
    "sign_in": "The demo runs on the Playground market (“{name}”), which has a price in HyperC's Market Store now "
               "({price}): log in with a registered P34 account to buy it, then press Start demo again.",
    "open": "Open it in the Market Store ↗",
    "open_tip": "The Playground market's page in HyperC's Market Store (a new tab): buy it there, then come back and "
                "press Start demo",
    "title": "Buy the Playground market first",
    "close": "Close",
}


def _credits(price: dict | None) -> str:
    cents = int((price or {}).get("cents") or 0)
    return f"{cents / 100:.2f}".rstrip("0").rstrip(".") if cents % 100 else f"{cents // 100:,}"


def buy_refusal(e: "appstore.NotEntitled") -> dict:
    m = e.market
    if e.code in ("buy_first", "sign_in"):
        words = WORDS[e.code].format(name=m.get("name") or MARKET, price=appstore.price_words(m.get("price")),
                                     credits=_credits(m.get("price")))
    else:
        words = e.words()
    url = appstore.buy_page(m.get("id") or MARKET)
    buy = {"title": WORDS["title"], "label": WORDS["open"], "tip": WORDS["open_tip"], "url": url,
           "close": WORDS["close"]} if e.code == "buy_first" and url else None
    return {"errors": [words], "code": e.code, "market_id": m.get("id") or MARKET, "buy": buy}


def _current(k: str):
    return db.get_setting(k, safety.DEFAULTS.get(k))


def on() -> bool:
    return bool(db.get_setting("demo_mode", False))


def demo_businesses() -> list[dict]:
    return [b for b in db.businesses() if (b.get("meta") or {}).get("demo")]


def state() -> dict:
    bs = demo_businesses()
    return {"on": on(), "market_id": MARKET, "settings": SETTINGS,
            "business_id": bs[0]["id"] if bs else None}


def start(steer: str | None = None) -> dict:
    with _lock:
        return _start(steer)


def _start(steer: str | None) -> dict:
    if not demo_businesses():
        appstore.check_claim(MARKET)
    if not on():
        db.set_setting("demo_saved_settings", {k: _current(k) for k in SETTINGS})
    for k, v in SETTINGS.items():
        safety.set_setting(k, v)
    db.set_setting("demo_mode", True)
    bs = demo_businesses()
    if bs:
        b = bs[0]
    else:
        b = businesses.create(MARKET, name=NAME)
    db.merge_meta(b["id"], demo=True, demo_steer=steer or STEER)
    db.update_business(b["id"], autopilot=0, run_on=1, auto_cadence=1)
    businesses.write_agents_md(db.business(b["id"]))
    events.emit("supervisor", f"demo mode ON — fast robots, spend capped at {safety.fmt_cost(SETTINGS['daily_llm_usd_total'])} "
                "a day, one P34 fit a day, no payments, autopilot locked off", business_id=b["id"])
    b = db.business(b["id"])
    if b["status"] == "paused":
        orchestrator.resume(b["id"], steer or STEER)
    elif not b.get("started"):
        orchestrator.start_robot(b["id"], steer or STEER)
    events.state(None, "businesses")
    return db.business(b["id"])


def stop() -> None:
    with _lock:
        if not on():
            return
        for b in demo_businesses():
            if b["status"] not in ("paused", "archived"):
                orchestrator.pause(b["id"])
        for k, v in (db.get_setting("demo_saved_settings", {}) or {}).items():
            if v is not None and _current(k) == SETTINGS.get(k):
                safety.set_setting(k, v)
        db.set_setting("demo_saved_settings", {})
        db.set_setting("demo_mode", False)
        events.state(None, "businesses")


def reset(steer: str | None = None) -> dict:
    with _lock:
        appstore.check_claim(MARKET)
        for b in demo_businesses():
            orchestrator.codex_runner.stop_business(b["id"], "demo reset")
            browser.forget(b["id"])
            businesses.delete(b["id"])
        return _start(steer)
