"""The workflow map: one server-made lane per object (market, data, schedule, menus, fits, portfolios, positions) for the Overview and the state review."""
from __future__ import annotations

import time

from fastapi import APIRouter, HTTPException

from . import db
from . import workflow_schema

router = APIRouter()

LANES = (("market", "Market", "market"), ("data", "Data", "data"), ("schedule", "Schedule", "schedule"),
         ("menus", "Menu", "menus"), ("fits", "Fit attempts", "menus"), ("portfolios", "Portfolios", "portfolios"),
         ("positions", "Positions", "positions"))
PER_MENU = ("menus", "fits", "portfolios", "positions")
OFF_LABEL = "starts after setup"
INSTRUMENT_LANES = ("market", "data", "schedule", "menus", "portfolios")
INSTRUMENT_STATES = {"running": "working", "waiting": "waiting"}
KEEP_ATTENTION = ("portfolios", "data", "schedule")
TERMS_SPARED = ("schedule",)
INSTRUMENT_WORDS = {
    "running": "Rebuilding for the new instrument",
    "waiting": "Waits to rebuild for the new instrument",
    "text": "Built for “{old}” — the robots rebuild it for “{new}” (business change #{seq}).",
    "text_terms": "Built with the previous terms of “{new}” — the robots rebuild it for the new terms (business "
                  "change #{seq}).",
    "text_first": "Built before the instrument was recorded — the robots rebuild it for “{new}” (business change "
                  "#{seq}).",
    "text_fix": "Built for “{old}” — the robot chooses a supported instrument and rebuilds it (business change "
                "#{seq}).",
    "text_conform": "Not built as “{new}” says — the robots rebuild it to follow the instrument (business change "
                    "#{seq}).",
    "running_conform": "Rebuilding to follow the instrument",
    "waiting_conform": "Waits to rebuild to follow the instrument",
    "tip": "The instrument changed to “{new}” (was “{old}”). Until business change #{seq} ends ({status}), what this "
           "shows was built for the previous instrument — the Instrument tab says what changed.",
}


def _change_kind(ch: dict) -> str:
    new = ch.get("new") if ch.get("new") not in (None, "", "—") else ""
    if ch.get("conform"):
        return "conform"
    if ch.get("terms"):
        return "terms"
    if new and ch.get("old"):
        return "route"
    return "first" if new else "fix"


def register_agent_commands() -> None:
    """No robot commands of its own (each feature module registers its own)."""


def _modules() -> dict:
    from . import attempts, contract, datastream, ledger, menus, portfolio, schedule
    return {"market": contract, "data": datastream, "schedule": schedule, "menus": menus, "fits": attempts,
            "portfolios": portfolio, "positions": ledger}


def _day(ts: float) -> str:
    t = time.localtime(float(ts))
    return f"{t.tm_mday} {time.strftime('%b', t)}"


def operating_since(b: dict) -> float | None:
    from . import menus, test_trades
    meta = b.get("meta") or {}
    if meta.get("operating_since"):
        return float(meta["operating_since"])
    for step in meta.get("stage_history") or []:
        if isinstance(step, dict) and step.get("to") == "monitor" and step.get("at"):
            return float(step["at"])
    marks = ",".join("?" for _ in menus.PLACED)
    r = db.q1(f"SELECT MIN(COALESCE(committed_at, created_at)) t FROM trades WHERE business_id=? "
              f"AND status IN ({marks}) AND {test_trades.not_test_sql()}", (b["id"], *menus.PLACED))
    return float(r["t"]) if r and r["t"] else None


def _something_to_show(lane: dict) -> bool:
    return lane.get("state") == "attention" or bool(lane.get("numbers"))


def instrument_change(b: dict) -> dict | None:
    """The instrument change on its way (instrument.change_line), or None — never raises: the map answers without the overlay then."""
    try:
        from . import instrument
        return instrument.change_line(b)
    except Exception:
        return None


def instrument_overlay(lane: dict, ch: dict | None) -> dict:
    stale = (ch or {}).get("stale_tabs") or INSTRUMENT_LANES
    if not ch or lane.get("id") not in stale or lane.get("state") == "off":
        return lane
    kind = _change_kind(ch)
    if (kind == "terms" or (kind == "conform" and ch.get("terms"))) and lane.get("id") in TERMS_SPARED:
        return lane
    W = INSTRUMENT_WORDS
    status = ch.get("status") if ch.get("status") in INSTRUMENT_STATES else "waiting"
    words = {"old": ch.get("old") or "", "new": ch.get("new") or "", "seq": ch.get("seq"),
             "status": str(ch.get("status") or "")}
    text = W["text" if kind == "route" else f"text_{kind}"].format(**words)
    tip = " ".join(x for x in (ch.get("text"), ch.get("wait")) if x) or W["tip"].format(**words)
    info = {"seq": ch.get("seq"), "status": ch.get("status"), "new": ch.get("new"), "old": ch.get("old"),
            "terms": bool(ch.get("terms")), "kind": kind, "url": ch.get("url"),
            "under": {"state": lane.get("state"), "label": lane.get("label")}}
    if lane.get("state") == "attention" and (lane.get("id") in KEEP_ATTENTION or status == "waiting"):
        own = str(lane.get("text") or "")
        return {**lane, "text": f"{own} · {text}" if own else text, "tip": tip, "instrument": info}
    return {**lane, "state": INSTRUMENT_STATES[status], "label": W[f"{status}_conform" if kind == "conform" else status],
            "text": text, "tip": tip, "instrument": info}


def lanes(b: dict) -> dict:
    from . import flags, menus
    try:
        op = menus.operating(b)
    except Exception:
        op = False
    mods = _modules()
    ch = instrument_change(b)
    out = []
    for lid, title, tab in LANES:
        base = {"id": lid, "title": title, "tab": tab}
        try:
            lane = {**base, "state": "idle", "label": "", "text": "", "numbers": [], **mods[lid].lane(b)}
        except Exception:
            lane = {**base, "state": "off", "label": "unavailable", "text": "", "numbers": []}
        if not op and lid in PER_MENU and lane["state"] != "off" and not _something_to_show(lane):
            lane = {**lane, "state": "off", "label": OFF_LABEL}
        out.append(instrument_overlay(lane, ch))
    since = operating_since(b) if op else None
    between = None
    if op and b.get("stage") == "monitor" and flags.stopped(b) is None:
        try:
            between = menus.between_now(b)
        except Exception:
            between = None
    label, state = menus.operate_words(b, between, _day(since) if since else "", selling=flags.exit_sells(b)) \
        if op else ("", "")
    from . import deep_step
    return {"lanes": out, "operating": op, "operating_label": label, "operating_state": state,
            "deep": deep_step.milestone(b)}


@router.get("/api/businesses/{bid}/workflow")
def get_workflow(bid: str):
    b = db.business(bid)
    if not b:
        raise HTTPException(404, "unknown business")
    return lanes(b)
