"""The page's calls for Models (community/DESIGN.md, section 7).

Plain functions: FastAPI runs each in a worker thread, and one that calls a provider runs its own event loop there.
Only the member changes anything here: a provider's key is theirs to give, as every credential in the app."""
from __future__ import annotations

import asyncio
import logging
import sqlite3
import threading
import time
from typing import Any, Awaitable

from fastapi import APIRouter, Body, HTTPException, Request
from fastapi.responses import JSONResponse

from . import discover, ledger, netguard, presets, probe, registry, troubles
from .registry import Invalid

log = logging.getLogger("hcb_community.models")
router = APIRouter(prefix="/api/community/models")

ASK_AGAIN_S = 5
EMBED = "Your own embedding model cannot be used. The app keeps the vectors it bought under one fixed model's name and " \
        "compares old ones with new ones; vectors of another model cannot be compared with them. HyperC's embeddings " \
        "are used while you are signed in."


def _wait(work: Awaitable) -> Any:
    async def go() -> Any:
        try:
            return await work
        finally:
            await netguard.close()
    return asyncio.run(go())


def _said(e: Invalid) -> HTTPException:
    return HTTPException(e.status, str(e))


def _member(request: Request) -> None:
    from bizbuilder import caller
    if caller.of(request)["agent"]:
        raise HTTPException(403, "Only you can change your models and their keys: open Models in the app.")


def _tell_app() -> None:
    """The app keeps the list of models for ten minutes: it reads it again now."""
    from bizbuilder import robot_models
    try:
        robot_models.forget()
        robot_models.catalog(force=True)
    except Exception:  # noqa: BLE001 - the change is saved; the app reads the list by itself later
        log.exception("the app did not read the list of models again")


def _wake(pid: str) -> None:
    """The robots that wait for this provider try again now."""
    try:
        from .. import outage
        outage.wake(pid)
    except Exception:  # noqa: BLE001 - the change is saved; they try again by themselves later
        log.exception("the robots that wait for %s were not told", pid)


def _model_here() -> None:
    """The businesses that stopped for want of a model go on, once there is one that can run robots."""
    if not _signed_in() and registry.default("robot") is None:
        return
    try:
        from .. import outage
        outage.model_here()
    except Exception:  # noqa: BLE001 - the change is saved; the businesses still ask
        log.exception("the businesses that wait for a model were not told")


def _left_hyperc() -> bool:
    from .. import seeds
    return bool(seeds.state().get("left_hyperc"))


def _settle(request: Request | None, just: str) -> None:
    """Somebody who never had an account of HyperC's gets the own model they just added or tested as their choice for each
    role it fits, written down as such: another one tested later, or a sign-in, does not move the robots. When a choice
    stops fitting, only the member moves to a model that costs money."""
    if _signed_in() or _left_hyperc():
        return
    from bizbuilder import db, robot_models
    patch = {}
    for role, key in (("robot", "exec_model"), ("small", "flash_model")):
        t, new = registry.find(str(db.get_setting(key, "") or "")), registry.find(just)
        mine = just if new and registry.fits(new.model, role) else None
        if mine and not (t and registry.fits(t.model, role)) and robot_models.settings_refusal(key, mine) is None:
            patch[key] = mine
    if patch:
        _set(patch, request)


def plan_here(pid: str, model: str) -> None:
    """The member connected their ChatGPT plan: it is a provider with one model, the one asked for where the plan has it. As
    with any provider the member adds, it becomes their choice only without an account of HyperC's (_settle)."""
    p = registry.plan_provider()
    troubles.over(p["id"])
    if not p["models"]:
        try:
            found = _wait(discover.models(p))
        except Invalid:
            found = []                                # (not to be read now: the model's name is known)
        facts = next((m for m in found if m["model"] == model), found[0] if found else {"model": model})
        p = registry.add_model(p["id"], {"model": facts["model"]}, facts)
    _tell_app()
    for m in p["models"]:
        _settle(None, m["id"])
    _model_here()
    _wake(p["id"])


def _today() -> dict[str, float]:
    """(A ledger that cannot be read costs the page its figures, not itself.)"""
    try:
        return ledger.today()
    except (sqlite3.Error, OSError):
        log.exception("what was spent today could not be read")
        return {}


def _spend() -> dict:
    try:
        return ledger.spend()
    except (sqlite3.Error, OSError):
        log.exception("what was spent could not be read")
        return {"today_usd": 0.0, "week_usd": 0.0, "by_business": {}}


def _view(p: dict) -> dict:
    return registry.view(p, round(_today().get(p["id"], 0.0), 6))


def _signed_in() -> bool:
    from .router import _hub_key
    return bool(_hub_key())


def _roles() -> dict:
    """The model each role uses now. After a sign-out the robots keep HyperC's (they wait), and an own model does the
    in-app work (router._stand_in)."""
    from bizbuilder import db, robot_models
    signed = _signed_in()
    out: dict[str, Any] = {"embed": None}
    for role, key, first in (("robot", "exec_model", robot_models.DEFAULT_MAIN),
                             ("small", "flash_model", robot_models.DEFAULT_SMALL)):
        v = str(db.get_setting(key, first) or first)
        hyperc = signed or role == "robot" and _left_hyperc()
        out[role] = v if hyperc or v.startswith("own/") else registry.default(role) if role == "robot" else \
            registry.stand_in()
    return out


def _waits() -> dict:
    """{role: why} for a role whose chosen own model cannot be used now. Nothing takes its place (seams._resolve)."""
    out = {}
    for role in registry.NEEDS:
        mine = registry.choice(role)
        why = registry.why_not(mine, role) if mine else ""
        if why:
            out[role] = why
    return out


def _steps() -> dict:
    """The steps HyperC wrote for its own model: {ask: the page offers the choice, hyperc: what was chosen}."""
    from .. import seams, seeds
    return {"ask": bool(_signed_in() and registry.models()), "hyperc": bool(seeds.state().get(seams.STEPS))}


def _choices() -> list[dict]:
    from bizbuilder import robot_models
    hub = [{"id": e["id"], "label": e["label"], "own": False, "main_worker": e["main_worker"], "small": e["small"]}
           for e in robot_models.catalog(wait=False) if e["usable"] and not e["id"].startswith("own/")] \
        if _signed_in() else []
    return hub + [{"id": e["id"], "label": e["label"], "own": True, "main_worker": e["main_worker"], "small": e["small"]}
                  for e in registry.entries()]


def _hub() -> dict:
    """Whether HyperC's models can be used now. While they cannot, opening the page asks again, and waits a little."""
    from bizbuilder import robot_models

    from .router import hub
    now = hub()
    if now["state"] in ("saved", "unreachable") and time.time() - now["at"] > ASK_AGAIN_S:
        t = threading.Thread(target=robot_models.catalog, kwargs={"force": True}, daemon=True)
        t.start()
        t.join(3)
        now = hub()
    return {k: now[k] for k in ("state", "words")}


@router.get("")
def overview() -> dict:
    today, state = _today(), _hub()
    return {"providers": [registry.view(p, round(today.get(p["id"], 0.0), 6)) for p in registry.providers()],
            "presets": presets.listing(), "roles": _roles(), "waits": _waits(), "steps": _steps(),
            "choices": _choices(), "spend": _spend(), "hub": state}


@router.post("/providers")
def add_provider(request: Request, body: dict = Body(...)) -> dict:
    _member(request)
    try:
        p = registry.add_provider(body.get("kind"), body.get("label"), body.get("base_url"), body.get("key"))
        better = _wait(discover.find_version(p))
        if better:
            p = registry.edit_provider(p["id"], {"base_url": better})
    except Invalid as e:
        raise _said(e) from None
    return _view(p)


@router.patch("/providers/{pid}")
def edit_provider(pid: str, request: Request, body: dict = Body(...)) -> dict:
    _member(request)
    try:
        had = registry.provider(pid).get("daily_usd_limit")
        p = registry.edit_provider(pid, body)
    except Invalid as e:
        raise _said(e) from None
    if "label" in body or "base_url" in body:
        _tell_app()
    now, changed = p.get("daily_usd_limit"), "key" in body or "base_url" in body
    if changed:
        troubles.over(pid)
    if changed or had is not None and (now is None or now > had):
        _wake(pid)
    return _view(p)


@router.post("/providers/{pid}/discover")
def discover_models(pid: str, request: Request, body: dict | None = Body(None)) -> Any:
    _member(request)
    try:
        found = _wait(discover.models(registry.trial(pid, (body or {}).get("key"))))
    except Invalid as e:
        return JSONResponse({"detail": str(e), "code": e.code}, e.status)
    return {"models": [{k: m.get(k) for k in ("model", "label", "context_window")} for m in found]}


@router.post("/providers/{pid}/models")
def add_model(pid: str, request: Request, body: dict = Body(...)) -> Any:
    _member(request)
    try:
        facts = _wait(discover.one(registry.provider(pid), str(body.get("model") or "").strip()))
        p = registry.add_model(pid, body, facts)
    except Invalid as e:
        return JSONResponse({"detail": str(e), "code": e.code}, e.status)
    _tell_app()
    _settle(request, next(m["id"] for m in p["models"] if m["model"] == str(body.get("model") or "").strip()))
    _model_here()
    return _view(p)


# ---- taking away

def _users(ids: set[str]) -> list[str]:
    """Who uses one of these models, as the member knows them."""
    from bizbuilder import db
    words = {"exec_model": "the robots", "flash_model": "the supervisor",
             "search_model": "the web search"}
    out = [w for k, w in words.items() if str(db.get_setting(k, "") or "") in ids]
    out += [f"the business “{b.get('title') or b.get('name') or b['id']}”" for b in db.businesses()
            if str(b["meta"].get("robot_model") or "") in ids]
    if any(r["model"] in ids for r in db.q("SELECT DISTINCT model FROM runs WHERE status='running'")):
        out.append("a robot that is working now")
    return out


def _free(ids: set[str], request: Request, force: bool) -> None:
    """Refuse while something uses these models; with `force`, everything that uses them goes to the default."""
    from bizbuilder import caller, db, robot_models
    users = _users(ids)
    if not users:
        return
    if not force:
        raise HTTPException(409, f"Still used by {', '.join(users[:6])}. Choose another model there first, or remove it "
                                 "anyway: they then use " + ("HyperC's default model, charged to your account."
                                                             if _signed_in() else "another model of yours."))
    left = {e["id"]: e for e in registry.entries() if e["id"] not in ids}
    patch = {}
    for key, role, flag, first in (("exec_model", "robot", "main_worker", robot_models.DEFAULT_MAIN),
                                   ("flash_model", "small", "small", robot_models.DEFAULT_SMALL)):
        if str(db.get_setting(key, "") or "") in ids:
            patch[key] = first if _signed_in() else next((i for i, e in left.items() if e[flag]), None) or first
    _set(patch, request)
    if str(db.get_setting("search_model", "") or "") in ids:
        db.set_setting("search_model", robot_models.DEFAULT_MAIN)
    for b in db.businesses():
        if str(b["meta"].get("robot_model") or "") in ids:
            robot_models.set_business_model(b, "", caller.MEMBER)


def _set(patch: dict, request: Request | None) -> None:
    """Through the app's own settings route, so that everything that follows a change of model follows this one. A
    default the app does not offer now (signed out, no model left) is only written: there is nothing to check it by."""
    from bizbuilder import app as host
    from bizbuilder import db, robot_models
    known = {k: v for k, v in patch.items() if robot_models.settings_refusal(k, v) is None}
    if known:
        host.post_settings(known, request)
    for k, v in patch.items():
        if k not in known:
            db.set_setting(k, v)


@router.delete("/providers/{pid}")
def remove_provider(pid: str, request: Request, force: int = 0) -> dict:
    _member(request)
    try:
        p = registry.provider(pid)
        _free({m["id"] for m in p["models"]}, request, bool(force))
        if presets.KINDS[p["kind"]].plan:
            from .. import chatgpt
            chatgpt.signout()
        registry.remove_provider(pid)
    except Invalid as e:
        raise _said(e) from None
    _tell_app()
    return {}


@router.delete("/providers/{pid}/models")
def remove_model(pid: str, model: str, request: Request, force: int = 0) -> dict:
    _member(request)
    try:
        _free({m["id"] for m in registry.provider(pid)["models"] if model in (m["model"], m["id"])}, request, bool(force))
        p = registry.remove_model(pid, model)
    except Invalid as e:
        raise _said(e) from None
    _tell_app()
    return _view(p)


# ---- using

@router.post("/test")
def test_model(request: Request, body: dict = Body(...)) -> dict:
    _member(request)
    mid = str(body.get("id") or "")
    if registry.find(mid) is None:
        raise HTTPException(404, "This model is not in your list any more. Reload the page.")
    try:
        result = _wait(probe.test(mid))
    except Invalid as e:
        raise _said(e) from None
    _tell_app()
    _settle(request, mid)
    _model_here()
    t = registry.find(mid)
    if t and result["ok"] and troubles.of(t) is None:
        _wake(t.pid)
    return result


@router.get("/local")
def local_servers() -> dict:
    """Ollama and LM Studio on this computer, when they answer now and are not in the list yet. Only this computer's own
    address is asked, and only when the member opens the page."""
    have = {p["base_url"] for p in registry.providers()}
    return {"found": _wait(discover.local([k for k in presets.KINDS.values()
                                           if k.kind in ("ollama", "lmstudio") and k.base_url not in have]))}


@router.post("/steps")
def set_steps(request: Request, body: dict = Body(...)) -> dict:
    """Whether the steps HyperC wrote for its own model may use it, charged, while the robots use an own model."""
    _member(request)
    if not isinstance(body.get("hyperc"), bool):
        raise HTTPException(422, "Say yes or no.")
    from .. import seams, seeds
    seeds.remember(**{seams.STEPS: body["hyperc"]})
    return {"steps": _steps()}


@router.post("/roles")
def set_roles(request: Request, body: dict = Body(...)) -> dict:
    """robot and small are the app's own settings exec_model and flash_model."""
    _member(request)
    unknown = set(body) - {"robot", "small", "embed"}
    if unknown:
        raise HTTPException(422, f"There is no role named {', '.join(sorted(unknown))}.")
    if body.get("embed"):
        raise HTTPException(422, EMBED)
    patch = {}
    for role, key in (("robot", "exec_model"), ("small", "flash_model")):
        v = body.get(role)
        if v is None:
            continue
        t = registry.find(str(v))
        if str(v).startswith("own/") and t is None:
            raise HTTPException(422, "This model is not in your list any more. Reload the page.")
        if t and not registry.fits(t.model, role):
            raise HTTPException(409, registry.why_not(str(v), role))
        patch[key] = str(v)
    if patch:
        from bizbuilder import app as host
        from bizbuilder import robot_models
        if any(robot_models.entry(v) is None for v in patch.values()):
            _tell_app()
        host.post_settings(patch, request)
        _model_here()
    return {"roles": _roles()}
