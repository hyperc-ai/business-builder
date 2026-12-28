from __future__ import annotations

import re
import threading
import time
from typing import Any
from urllib.parse import quote

from fastapi import APIRouter, Body, HTTPException, Request

from . import caller, events, hub_store

router = APIRouter()

ID = re.compile(r"[A-Za-z0-9_-]{6,64}")
TEXT_MAX = 64_000
NAME_MAX = 80
OUTCOMES = ("used", "dismissed")
PENDING_TTL_S = 120
STATES = ("used", "dismissed", "replaced", "expired")

WORDS = {
    "from_store": "From your idea on the HyperC Market Store. You can edit it before starting.",
    "gone": {"used": "That idea from the HyperC Market Store was already used — describe the market here.",
             "dismissed": "That idea from the HyperC Market Store was put aside — describe the market here.",
             "replaced": "A newer idea from the HyperC Market Store replaced that one — describe the market here.",
             "expired": "That idea from the HyperC Market Store expired — describe the market here."},
    "gone_other": "That idea from the HyperC Market Store is no longer there — describe the market here.",
    "unknown": "HyperC's Market Store doesn't know that idea for this account — describe the market here.",
    "old_hub": "HyperC's Market Store can't hand ideas to Business Builder yet — describe the market here.",
    "down": "HyperC's Market Store can't be reached right now — describe the market here, or open its link again in "
            "a few minutes.",
    "no_key": "Ideas from the HyperC Market Store need a registered HyperC account — log in with your P34 key.",
    "agent": "An idea typed on the HyperC Market Store is the member's own — only they open it in Business Builder.",
    "guest": "Ideas from the HyperC Market Store are this app's owner's.",
    "bad_id": "That is not an idea's link from the HyperC Market Store.",
    "bad_outcome": "outcome: used or dismissed",
    "used_event": "the member's idea from the HyperC Market Store became the market “{name}”",
}

_cache: dict[str, Any] = {"at": 0.0, "key": None}
_lock = threading.Lock()


def available() -> bool:
    """The hub hands ideas to the app: a registered key and `/health.features.drafts`."""
    return bool(hub_store.key()) and hub_store.has("drafts")


def _member_only(request: Any) -> None:
    from . import app_access
    if caller.of(request)["agent"]:
        raise HTTPException(403, WORDS["agent"])
    if app_access.viewer(request)["guest"]:
        raise HTTPException(403, WORDS["guest"])


def _line(v: Any, n: int) -> str:
    return " ".join(v.split())[:n] if isinstance(v, str) else ""


def view(d: Any) -> dict | None:
    """A hub draft as the BYOM dialog reads it: {id, name, description, words} — None when it is not one (a bad id, no text, another kind)."""
    if not isinstance(d, dict) or not isinstance(d.get("id"), str) or not ID.fullmatch(d["id"]):
        return None
    if d.get("kind") not in (None, "byom") or not isinstance(d.get("text"), str) or not d["text"].strip():
        return None
    text = d["text"].strip()[:TEXT_MAX]
    name = _line(d.get("name_hint"), NAME_MAX) or _line(text.splitlines()[0], NAME_MAX)
    out = {"id": d["id"], "name": name.rstrip(" .,:;!?"), "description": text,
           "words": {"from_store": WORDS["from_store"]}}
    if isinstance(d.get("scout_run"), str) and re.fullmatch(r"[a-f0-9]{32}", d["scout_run"]):
        out["scout_run"] = d["scout_run"]
    return out


def forget() -> None:
    with _lock:
        _cache.update(at=0.0, key=None)


def pending() -> dict | None:
    """The account's pending idea (the hub's newest claimed, unconsumed, unexpired draft) as view() — None when there is none, the hub has not got drafts or cannot be reached."""
    if not available():
        return None
    k = hub_store.key()
    with _lock:
        if _cache["key"] == k and time.time() - _cache["at"] < PENDING_TTL_S:
            return None
    try:
        data = hub_store.json_of(hub_store.call("GET", "/v1/drafts/pending", timeout=10))
    except (hub_store.HubDown, hub_store.HubError):
        return None
    v = view(data.get("draft"))
    if v is None:
        with _lock:
            _cache.update(at=time.time(), key=k)
    return v


def _refused(e: Exception) -> HTTPException:
    """The dialog's words for a draft the hub would not give."""
    if isinstance(e, hub_store.HubError):
        if e.status == 401:
            return HTTPException(409, {"errors": [WORDS["no_key"]], "code": "sign_in"})
        if e.code == "draft_gone" or e.status == 410:
            d = e.data.get("detail") if isinstance(e.data, dict) else None
            st = d.get("state") if isinstance(d, dict) else None
            return HTTPException(410, {"errors": [WORDS["gone"].get(st, WORDS["gone_other"])], "code": "draft_gone",
                                       "state": st if st in STATES else None})
        if e.status == 404 or e.code == "unknown_draft":
            return HTTPException(404, {"errors": [WORDS["unknown"]], "code": "unknown_draft"})
        if e.status == 405 or e.code == "drafts_off":
            return HTTPException(503, {"errors": [WORDS["old_hub"]], "code": "hub_old"})
        return HTTPException(502, {"errors": [WORDS["down"]], "code": e.code or "refused"})
    if getattr(e, "missing", False):
        return HTTPException(503, {"errors": [WORDS["old_hub"]], "code": "hub_old"})
    return HTTPException(503, {"errors": [WORDS["down"]], "code": "unreachable"})


def get(draft_id: str) -> dict:
    if not ID.fullmatch(draft_id or ""):
        raise HTTPException(404, {"errors": [WORDS["bad_id"]], "code": "unknown_draft"})
    if not hub_store.key():
        raise HTTPException(409, {"errors": [WORDS["no_key"]], "code": "sign_in"})
    if not hub_store.has("drafts"):
        raise HTTPException(503, {"errors": [WORDS["old_hub"]], "code": "hub_old"})
    try:
        data = hub_store.json_of(hub_store.call("GET", f"/v1/drafts/{quote(draft_id, safe='')}", timeout=10))
    except (hub_store.HubDown, hub_store.HubError) as e:
        raise _refused(e) from None
    v = view(data.get("draft"))
    if v is None or v["id"] != draft_id:
        raise HTTPException(404, {"errors": [WORDS["unknown"]], "code": "unknown_draft"})
    return v


def consume(draft_id: str, outcome: str) -> dict:
    """POST /v1/drafts/{id}/consume — {ok, state}; HTTPException with the words when refused."""
    if outcome not in OUTCOMES:
        raise HTTPException(422, {"errors": [WORDS["bad_outcome"]]})
    if not ID.fullmatch(draft_id or ""):
        raise HTTPException(404, {"errors": [WORDS["bad_id"]], "code": "unknown_draft"})
    if not hub_store.key():
        raise HTTPException(409, {"errors": [WORDS["no_key"]], "code": "sign_in"})
    try:
        data = hub_store.json_of(hub_store.call("POST", f"/v1/drafts/{quote(draft_id, safe='')}/consume",
                                                json={"outcome": outcome}, timeout=10))
    except (hub_store.HubDown, hub_store.HubError) as e:
        raise _refused(e) from None
    forget()
    st = data.get("state")
    return {"ok": True, "state": st if st in STATES else outcome}


def used(draft_id: Any, name: str) -> None:
    """The idea became a market (POST /api/byom): consumed `used` at the hub — best-effort (an event when it could not be, never a failed market)."""
    if not isinstance(draft_id, str) or not ID.fullmatch(draft_id):
        return
    try:
        consume(draft_id, "used")
        events.emit("user", WORDS["used_event"].format(name=_line(name, 80)))
    except HTTPException as e:
        d = e.detail if isinstance(e.detail, dict) else {}
        events.emit("system", f"the idea from the Market Store could not be marked used at HyperC's hub "
                              f"({d.get('code') or e.status_code}) — it stays pending there")



def register_agent_commands() -> None:
    """No robot commands (an idea is the member's)."""


@router.get("/api/byom/drafts/pending")
def get_pending(request: Request):
    """Home's first-open check: the member's pending idea from the Market Store, or none."""
    _member_only(request)
    return {"draft": pending()}


@router.get("/api/byom/drafts/{draft_id}")
def get_draft(draft_id: str, request: Request):
    _member_only(request)
    return {"draft": get(draft_id)}


@router.post("/api/byom/drafts/{draft_id}/consume")
def post_consume(draft_id: str, request: Request, body: dict = Body(default={})):
    """The member put the idea aside (Cancel): `dismissed` — a later open no longer offers it."""
    _member_only(request)
    body = body if isinstance(body, dict) else {}
    return consume(draft_id, str(body.get("outcome") or ""))


_scout_lock = threading.RLock()


@router.post('/api/byom/drafts/{draft_id}/scout-start')
def scout_start(draft_id: str, request: Request):
    """A Hub-verified Scout Run click starts setup once; a plain draft cannot auto-start."""
    import hashlib
    from . import account, businesses, db, markets, ops, orchestrator
    _member_only(request)
    if not account.logged_in():
        raise HTTPException(401, 'Sign in before building.')
    if not ID.fullmatch(draft_id):
        raise HTTPException(404, 'Unknown draft.')
    bid = 'biz_' + hashlib.sha256(('scout:' + draft_id).encode()).hexdigest()[:20]
    with _scout_lock:
        b = db.business(bid)
        if not b:
            d = get(draft_id)
            if not d.get('scout_run'):
                raise HTTPException(409, 'Open this idea in Bring your own market first.')
            refusal = ops.capacity_refusal()
            if refusal:
                raise HTTPException(409, refusal)
            market = markets.add_byom(d['name'], d['description'][:200], d['description'])
            b = businesses.create(market['id'], name=d['name'], description=d['description'], bid=bid)
            db.merge_meta(bid, scout_run=d['scout_run'])
        if not b.get('started'):
            orchestrator.start_robot(bid, 'Build and validate this research definition. Resolve its open questions '
                'and access prerequisites before operating.', who=caller.label(request))
        used(draft_id, b['name'])
        return {'business_id':bid}
