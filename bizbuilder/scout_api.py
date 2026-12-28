from __future__ import annotations

import json
import re
import time
import uuid
from typing import Any

from fastapi import APIRouter, Body, HTTPException, Request
from fastapi.responses import JSONResponse

from . import app_access, caller, hub_store

router = APIRouter()

HUB = "/v1/scout"
RID = re.compile(r"^[A-Za-z0-9_-]{6,80}$")
KEY = re.compile(r"^[A-Za-z0-9_.:-]{8,100}$")
IDEAS = range(0, 5)
OPS = ("pin", "branch", "cancel", "save", "save-all")
WAIT_DEFAULT_S, WAIT_MAX_S = 10.0, 25.0
EVENTS_MAX = 300
NAME_MAX = 80
OLD_HUB = "Open Scout on the Hub"
KEPT = ("code", "message", "errors", "allowance", "upgrade_url", "price_usd", "per")

WORDS = {
    "guest": "Opportunity Scout searches are the owner's — ask them to run one.",
    "no_key": "Opportunity Scout needs a registered HyperC account — log in with your P34 key.",
    "old_hub": "HyperC's hub does not take Opportunity Scout searches from Business Builder yet — open Scout on the "
               "HyperC Hub, or try again after its update.",
    "down": "HyperC's hub can't be reached right now — try again in a few minutes.",
    "maybe_started": "HyperC's hub did not answer in time — the search may have started. Send the same request again "
                     "with this request_key: the hub answers with that search, never a second one.",
    "bad_rid": "That is not a Scout search id.",
    "bad_idea": "Choose one of the search's ideas: its `index`, 0 to 4.",
    "idea_twice": "Send the idea once: ?idea=N or {\"idea\": N}, not two different ones.",
    "idea_needed": "Which idea? Send {\"idea\": N} — the `index` of one of GET /api/scout/runs/<id>'s ideas.",
    "no_idea": "That search has no such idea yet — wait for its result (GET /api/scout/runs/{rid}).",
    "rejected": "Scout's research REJECTED this idea (see its open questions). Tell the member why first; to build it "
                "anyway on their go-ahead, send \"rejected_ok\": true.",
    "bad_body": "Search options go inside \"options\": {\"options\": {…}, \"request_key\": \"…\"} — nothing else.",
    "member_only": "Forgetting what Scout explored is the member's to do, on the HyperC Hub or here.",
    "how": ("Start a search with POST /api/scout/runs {\"options\": {…}}: options are region (US | Any | Custom + "
            "region_text), location (Any | Local + location_text), category (Any | Selected + category_id from "
            "`options.categories`), access (Public | Negotiable | All), expertise (free text: what the member knows, "
            "or what to look for — e.g. alternatives to a business), effort (Low | High), scale (Business | Micro), "
            "work (Any | Agent | Digital | Physical), unrestricted (true: an open \"Lucky\" search). Then read GET "
            "/api/scout/runs/{id} and …/events until its state is completed; an idea (its `index`) can become a "
            "business with POST /api/scout/runs/{id}/business {\"idea\": N}."),
}


def _caller(request: Request) -> dict:
    v = app_access.viewer(request)
    if v.get("guest"):
        raise HTTPException(403, WORDS["guest"])
    return caller.of(request)


def _key() -> str:
    k = hub_store.key()
    if not k:
        raise HTTPException(401, WORDS["no_key"])
    return k


def _refusal(e: hub_store.HubError) -> HTTPException:
    if e.status == 403 and OLD_HUB in (e.message or ""):
        return HTTPException(503, WORDS["old_hub"])
    d = e.data.get("detail") if isinstance(e.data, dict) else None
    if isinstance(d, dict):
        keep = {k: d[k] for k in KEPT if k in d}
        return HTTPException(e.status, keep or {"message": e.message})
    return HTTPException(e.status, e.message or f"HyperC's hub answered {e.status}")


def _hub(method: str, path: str, *, timeout: float = 30, **kw: Any) -> Any:
    try:
        r = hub_store.call(method, HUB + path, key=_key(), timeout=timeout, **kw)
    except hub_store.HubError as e:
        raise _refusal(e) from None
    except hub_store.HubDown as e:
        raise HTTPException(503, WORDS["old_hub"] if getattr(e, "missing", False) else WORDS["down"]) from None
    try:
        return r.json()
    except ValueError:
        raise HTTPException(502, WORDS["down"]) from None


def _rid(rid: str) -> str:
    if not RID.fullmatch(rid or ""):
        raise HTTPException(422, WORDS["bad_rid"])
    return rid


def _idea(idea: Any) -> int:
    if isinstance(idea, bool):
        raise HTTPException(422, WORDS["bad_idea"])
    try:
        n = int(idea)
    except (TypeError, ValueError):
        raise HTTPException(422, WORDS["bad_idea"]) from None
    if n not in IDEAS:
        raise HTTPException(422, WORDS["bad_idea"])
    return n


def _pick(query: Any, body: Any, *, needed: bool = False) -> int:
    if query is not None and body is not None and _idea(query) != _idea(body):
        raise HTTPException(422, WORDS["idea_twice"])
    got = body if body is not None else query
    if got is None:
        if needed:
            raise HTTPException(422, WORDS["idea_needed"])
        return 0
    return _idea(got)


def _no_store(data: Any) -> JSONResponse:
    return JSONResponse(data, headers={"Cache-Control": "no-store"})


def _allowance(raw: Any) -> dict | None:
    a = raw.get("allowance") if isinstance(raw, dict) and isinstance(raw.get("allowance"), dict) else None
    if a is None:
        return None
    out = {k: a.get(k) for k in ("limited", "limit", "remaining", "resets_at")}
    if a.get("limited") and not a.get("remaining"):
        out.update({k: raw[k] for k in ("message", "upgrade_url") if k in raw})
    return out


@router.get("/api/scout")
def scout_overview(request: Request):
    _caller(request)
    opts = _hub("GET", "/options")
    allowance, why = None, None
    try:
        allowance = _allowance(_hub("GET", "/allowance"))
    except HTTPException as e:
        if e.status_code in (401, 403) or e.detail == WORDS["old_hub"]:
            why = e.detail if isinstance(e.detail, str) else (e.detail or {}).get("message") or WORDS["old_hub"]
    out = {"available": bool((opts or {}).get("enabled")) and why is None, "options": opts, "allowance": allowance,
           "words": {"how": WORDS["how"]}}
    if why:
        out["why"] = why
    return _no_store(out)


@router.post("/api/scout/runs")
def scout_start(request: Request, body: dict = Body(default={})):
    _caller(request)
    body = body if isinstance(body, dict) else {}
    if set(body) - {"options", "request_key"} or ("options" in body and not isinstance(body["options"], dict)):
        raise HTTPException(422, WORDS["bad_body"] + " " + WORDS["how"])
    key = body.get("request_key")
    if not isinstance(key, str) or not KEY.fullmatch(key):
        key = "bb-" + uuid.uuid4().hex
    try:
        r = hub_store.call("POST", f"{HUB}/runs", key=_key(), timeout=30,
                           json={"options": body.get("options") or {}, "request_key": key})
    except hub_store.HubError as e:
        raise _refusal(e) from None
    except hub_store.HubDown as e:
        if getattr(e, "missing", False):
            raise HTTPException(503, WORDS["old_hub"]) from None
        if getattr(e, "maybe_received", False):
            raise HTTPException(503, {"message": WORDS["maybe_started"], "request_key": key}) from None
        raise HTTPException(503, WORDS["down"]) from None
    try:
        out = r.json()
    except ValueError:
        raise HTTPException(503, {"message": WORDS["maybe_started"], "request_key": key}) from None
    return _no_store({**(out if isinstance(out, dict) else {}), "request_key": key})


@router.get("/api/scout/runs/{rid}")
def scout_run(rid: str, request: Request):
    _caller(request)
    return _no_store(_hub("GET", f"/runs/{_rid(rid)}"))


@router.get("/api/scout/runs/{rid}/events")
def scout_events(rid: str, request: Request, after: int = 0, wait: float = WAIT_DEFAULT_S):
    _caller(request)
    wait = max(0.0, min(float(wait), WAIT_MAX_S))
    try:
        r = hub_store.call("GET", f"{HUB}/runs/{_rid(rid)}/events", key=_key(), params={"after": max(0, int(after))},
                           timeout=wait + 10, stream=True)
    except hub_store.HubError as e:
        raise _refusal(e) from None
    except hub_store.HubDown:
        raise HTTPException(503, WORDS["down"]) from None
    events: list[dict] = []
    cursor, done = max(0, int(after)), False
    end = time.monotonic() + wait
    frame: dict[str, str] = {}
    try:
        for line in r.iter_lines():
            if line == "":
                if frame.get("event") == "done":
                    done = True
                    break
                if frame.get("data") and frame.get("event") == "progress":
                    try:
                        item = json.loads(frame["data"])
                    except ValueError:
                        item = None
                    if isinstance(item, dict):
                        if frame.get("id", "").isdigit():
                            cursor = int(frame["id"])
                            item["seq"] = cursor
                        events.append(item)
                frame = {}
                if len(events) >= EVENTS_MAX:
                    break
                continue
            if line.startswith(":"):
                if time.monotonic() >= end:
                    break
                continue
            name, _, value = line.partition(":")
            value = value[1:] if value.startswith(" ") else value
            frame[name] = (frame["data"] + "\n" + value) if name == "data" and "data" in frame else value
    except Exception:
        pass
    finally:
        r.close()
    return _no_store({"events": events, "next": cursor, "done": done})


@router.post("/api/scout/runs/{rid}/{op}")
def scout_op(rid: str, op: str, request: Request, idea: int | None = None, body: dict = Body(default={})):
    """pin {direction_id} · branch · cancel · save (idea) {description?} · save-all — the Hub page's own buttons; and business (scout_business)."""
    body = body if isinstance(body, dict) else {}
    if op == "business":
        return scout_business(rid, request, body, idea)
    _caller(request)
    if op not in OPS:
        raise HTTPException(404, f"unknown Scout action {op}; known: {', '.join(OPS + ('business',))}")
    params = {"idea": _pick(idea, body.get("idea"))} if op == "save" else None
    payload: Any = None
    if op == "pin":
        payload = {"direction_id": body.get("direction_id")}
    elif op == "save" and "description" in body:
        payload = {"description": body.get("description")}
    return _no_store(_hub("POST", f"/runs/{_rid(rid)}/{op}", params=params, json=payload))


def scout_business(rid: str, request: Request, body: dict, query_idea: Any = None) -> Any:
    _caller(request)
    n = _pick(query_idea, body.get("idea"), needed=True)
    run = _hub("GET", f"/runs/{_rid(rid)}")
    entry = next((i for i in (run or {}).get("ideas") or [] if isinstance(i, dict) and i.get("index") == n), None)
    result = (entry or {}).get("result") if isinstance((entry or {}).get("result"), dict) else None
    title = " ".join(str((result or {}).get("title") or "").split())
    desc = str((result or {}).get("description") or "").strip()
    if not title or not desc or (result or {}).get("preview"):
        raise HTTPException(409, WORDS["no_idea"].format(rid=rid))
    rejected = bool((entry or {}).get("rejected") or (result or {}).get("rejected"))
    if rejected and body.get("rejected_ok") is not True:
        raise HTTPException(409, WORDS["rejected"])
    name = " ".join(str(body.get("name") or title).split())[:NAME_MAX].rstrip(" .") or title[:NAME_MAX]
    from . import app as app_module
    market = app_module.byom({"name": name, "description": desc, "short": title[:200]})
    create = {"market_id": market["id"], "name": name}
    for k in ("start", "intro", "steer"):
        if k in body:
            create[k] = body[k]
    business = app_module.create_business(create, request)
    return _no_store({"market": market, "business": business,
                      "idea": {"run": rid, "index": n, "title": title, "rejected": rejected}})


@router.get("/api/scout/world")
def scout_world(request: Request):
    _caller(request)
    return _no_store(_hub("GET", "/world"))


@router.post("/api/scout/world/reset")
def scout_world_reset(request: Request):
    if not caller.is_member(_caller(request)["label"]):
        raise HTTPException(403, WORDS["member_only"])
    return _no_store(_hub("POST", "/world/reset"))
