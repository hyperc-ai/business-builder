from __future__ import annotations

import datetime
import re
import threading
import time
from typing import Any

from fastapi import APIRouter, HTTPException, Request

from . import appstore, caller, db, hub_store

router = APIRouter()

TTL_S = 300
DOWN_TTL_S = 60
SHOWN = 3
OPENED_KEY = "ideas_opened"
OPENED_MAX = 200
ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,159}")

WORDS = {
    "title": "Ideas of the day",
    "tip": "HyperC's Opportunity Scout keeps up to 3 business ideas here as private drafts in the Market Store. "
           "On the daily schedule, only opened or empty slots receive new ideas. Three unread ideas stay here "
           "and pause new searches. Open one to read its research — Run business on its card adds it to Business Builder.",
    "new": "New",
    "new_tip": "Not opened yet",
    "item_tip": "{title}\n\n{short}Opens its private draft card in the HyperC Market Store (a new tab) — Run business "
                "there adds it to Business Builder.",
    "searching": "Researching today's ideas…",
    "searching_tip": "The Opportunity Scout is searching for today's business ideas in the background. They appear "
                     "here when it finishes, usually within half an hour.",
    "agent": "Ideas of the day are the member's — only they open them.",
    "guest": "Ideas of the day are this app's owner's.",
    "bad_id": "That is not one of your ideas of the day.",
}

_cache: dict[str, Any] = {"at": 0.0, "key": None, "data": None, "ok": False}
_lock = threading.Lock()


def available() -> bool:
    """A registered key and a hub that has them (its cached /health: no network here)."""
    return bool(hub_store.key()) and hub_store.has("daily_ideas")


def forget() -> None:
    with _lock:
        _cache.update(at=0.0, key=None, data=None, ok=False)


def _member(request: Request) -> bool:
    from . import app_access
    if caller.of(request)["agent"]:
        raise HTTPException(403, WORDS["agent"])
    return not app_access.viewer(request)["guest"]


def _hub() -> dict | None:
    """The hub's answer, kept TTL_S per key — None when it never answered (an older hub, an outage)."""
    k = hub_store.key()
    now = time.time()
    with _lock:
        if _cache["key"] == k and now - _cache["at"] < (TTL_S if _cache["ok"] else DOWN_TTL_S):
            return _cache["data"]
    try:
        _sync_opened(k)
        data = hub_store.json_of(hub_store.call("GET", "/v1/scout/daily-ideas", timeout=20, key=k))
        ok = isinstance(data, dict)
    except (hub_store.HubDown, hub_store.HubError):
        data, ok = None, False
    with _lock:
        if not ok and _cache["key"] == k and _cache["data"] is not None:
            data = _cache["data"]
        _cache.update(at=now, key=k, data=data if isinstance(data, dict) else None, ok=ok)
        return _cache["data"]


def _opened() -> list[str]:
    v = db.get_setting(OPENED_KEY, [])
    if not isinstance(v, list):
        return []
    return list(dict.fromkeys(x for x in v if isinstance(x, str) and ID.fullmatch(x)))[-OPENED_MAX:]


def _sync_opened(key: str) -> None:
    """Migrate and retry the local opened ids before a hub read can admit a search."""
    if not key or not hub_store.has("daily_ideas_slots"):
        return
    opened = _opened()
    if opened:
        hub_store.json_of(hub_store.call("POST", "/v1/scout/daily-ideas/opened",
                                        json={"market_ids": opened}, timeout=20, key=key))


def _when(day: Any, today: datetime.date) -> str:
    try:
        d = datetime.date.fromisoformat(str(day))
    except ValueError:
        return ""
    n = (today - d).days
    return "today" if n <= 0 else "yesterday" if n == 1 else f"{d.day} {d.strftime('%b')}"


def _line(v: Any, n: int) -> str:
    return " ".join(v.split())[:n] if isinstance(v, str) else ""


def view(data: dict | None, opened: list[str] | None = None, now: float | None = None) -> dict:
    """The sidebar's section from the hub's answer: at most SHOWN ideas with their links (built here from the card id — never an address the hub sent), whether they are new to the member, and the words."""
    words = {k: WORDS[k] for k in ("title", "tip", "new", "new_tip", "searching", "searching_tip")}
    if not isinstance(data, dict) or not data.get("enabled") or not data.get("eligible"):
        return {"on": False, "ideas": [], "searching": False, "words": words}
    seen = set(_opened() if opened is None else opened)
    today = datetime.datetime.fromtimestamp(time.time() if now is None else now, datetime.timezone.utc).date()
    out = []
    for i in data.get("ideas") or []:
        mid = i.get("market_id") if isinstance(i, dict) else None
        url = appstore.buy_page(mid) if isinstance(mid, str) and ID.fullmatch(mid) else None
        title = _line(i.get("title"), 120) if url else ""
        if not title:
            continue
        short = _line(i.get("short"), 300)
        out.append({"id": mid, "title": title, "short": short, "url": url, "when": _when(i.get("day"), today),
                    "fresh": mid not in seen and not bool(i.get("opened")),
                    "tip": WORDS["item_tip"].format(title=title, short=f"{short}\n\n" if short and short != title else "")})
        if len(out) >= SHOWN:
            break
    return {"on": True, "ideas": out, "searching": bool(data.get("searching")), "words": words}


@router.get("/api/ideas")
def get_ideas(request: Request):
    if not _member(request) or not available():
        return view(None)
    return view(_hub())


@router.post("/api/ideas/{market_id}/opened")
def post_opened(market_id: str, request: Request):
    """The member opened the idea (its card, in a new tab): it no longer blinks."""
    if not _member(request):
        raise HTTPException(403, WORDS["guest"])
    if not ID.fullmatch(market_id or ""):
        raise HTTPException(404, WORDS["bad_id"])
    with _lock:
        opened = _opened()
        if market_id not in opened:
            db.set_setting(OPENED_KEY, (opened + [market_id])[-OPENED_MAX:])
    try:
        _sync_opened(hub_store.key())
    except (hub_store.HubDown, hub_store.HubError):
        pass
    return {"ok": True, "id": market_id}
