"""Which P34 works out what is worth doing: the one on this computer or HyperC's (DESIGN.md section 11).

The address and the key always come from the same answer of `in_force`, and a submission keeps that answer from its first check to its last
byte (`at`). So the member may switch in the middle of one, and neither key is ever sent to the other's address (`guard`)."""
from __future__ import annotations

import contextlib
import contextvars

from fastapi import APIRouter, Body, HTTPException

from . import env, gateway, seeds, shared
from .p34_local import service, sessions

router = APIRouter()
HERE, HYPERC, NONE = "local", "hyperc", ""            # NONE: signed out, and no model here (a source checkout): as it was before
_at: contextvars.ContextVar[str | None] = contextvars.ContextVar("engine", default=None)
OWN_KEY = "local"                                     # (the app shows the first part of a key: there is none here)
NOTE = "Fits run on this computer with Kintsugi 7, a new model that was tested on simulated markets only. A fit sends no table to anyone."
FREE_NOTE = "Free key: robots need your own DeepSeek key."
WORDS = {
    "signed_out": "HyperC's engine needs a HyperC account. Sign in first.",
    "missing": "The model's files are not in this copy of the app, so HyperC's engine stays in use.",
    "wrong": "Choose the engine on this computer or HyperC's.",
}


def account_key() -> str:
    """The key of a member with a HyperC account. A free key has no account behind it: HyperC takes no fits for it that count."""
    from bizbuilder import account
    key = account.p34_key()
    return key if key and not account.is_free_key(key) else ""


def in_force() -> str:
    pinned = _at.get()
    if pinned is not None:
        return pinned
    choice = seeds.state().get("engine")
    if choice == HYPERC and account_key():
        return HYPERC
    if choice == HERE or service.missing() is None or env.runtime_root():
        return HERE
    from bizbuilder import account
    return HYPERC if account.p34_key() else NONE


def here() -> bool:
    return in_force() == HERE


def of(fit_id: str) -> str:
    """The engine that took a fit: it is asked there until it has ended, whatever is chosen meanwhile."""
    return HERE if str(fit_id).startswith(sessions.PREFIX) else HYPERC


@contextlib.contextmanager
def at(which: str):
    """Everything inside talks to `which`."""
    t = _at.set(which)
    try:
        yield
    finally:
        _at.reset(t)


def address() -> str:
    return gateway.address("p34/v1")


def guard(url: str, headers: dict | None) -> None:
    """The last look before a request leaves: the key of the P34 here goes nowhere else, and HyperC's key never there."""
    from . import signedout
    said = next((v for k, v in (headers or {}).items() if k.lower() == "authorization"), "")
    if str(url).startswith(gateway.address("p34/")) != (shared.gateway_secrets()["p34"] in said):
        raise signedout.p34_refusal()


def choose(which: str) -> None:
    if which not in (HERE, HYPERC):
        raise HTTPException(422, WORDS["wrong"])
    if which == HYPERC and not account_key():
        raise HTTPException(409, WORDS["signed_out"])
    if which == HERE and service.missing():
        raise HTTPException(409, WORDS["missing"])
    seeds.remember(engine=which)
    _forget()
    _tell_robots()


def _forget() -> None:
    """What the app remembers about the P34 it asked last: what that one offers, and what it did not."""
    from bizbuilder import attempts, db, goods_check, p34, p34_columns
    p34._v3_cache.clear()
    p34._v2_models.update(at=0.0, models=[p34.V2_MODEL])
    attempts._models_cache.update(at=0.0, models=[], ttl=0.0)
    goods_check._off["until"] = p34_columns._off["until"] = 0.0
    for k in ("p34_v3_absent_until", "p34_v2_absent_until"):
        db.set_setting(k, 0)


def _tell_robots() -> None:
    """Each business's AGENTS.md says which engine there is."""
    from bizbuilder import businesses, db
    for b in db.q("SELECT id FROM businesses WHERE status<>'archived'"):
        businesses.refresh_agent_files(db.business(b["id"]))


def state() -> dict:
    """{choice, in_force, hyperc_available, local: {state, words, waiting, model}} for the page. `choice`: null until the member chose."""
    choice = seeds.state().get("engine")
    return {"choice": choice if choice in (HERE, HYPERC) else None, "in_force": in_force(), "hyperc_available": bool(account_key()),
            "local": {**service.state(), "model": service.NAME}}


def caps(caps: dict) -> dict:
    """account.capabilities() with what the engine in force changes in it."""
    if not here():
        return caps
    notes = [FREE_NOTE if n.startswith("Free key:") else n for n in caps.get("notes") or [] if "naive" not in n]
    caps.update(p34=True, local_model=False, engine=HERE, notes=[*notes, NOTE])
    if not account_key():
        caps["key_type"] = OWN_KEY
    return caps


def _whole() -> dict:
    from . import routes
    return routes.state()


@router.post("/api/community/engine")
def post_engine(body: dict = Body(...)):
    choose(body.get("choice"))
    return _whole()


@router.post("/api/community/engine/retry")
def post_retry():
    service.retry()
    return _whole()
