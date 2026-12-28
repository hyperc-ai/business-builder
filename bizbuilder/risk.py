from __future__ import annotations

import copy
import hashlib
import json
import logging
import math
import os
import pathlib
import re
import sys
import threading
import time
from typing import Any

from fastapi import APIRouter, Body, HTTPException, Request

from . import caller, db, events, p34, unsettled

CALIBRATION: dict[str, Any] = {
    "cc_own": None,
    "confidence_step": 0.05,
    "notch_match": 0.1,
    "notch_max": 3,
    "ladder_gain": 0.10,
    "ladder_menus_between": 3,
    "ladder_trial_menus": 3,
    "plentiful_rows": 1000,
    "plentiful_menus": 50,
    "own_compared_min": 20,
    "depth_k": 0.5,
    "size_steps": (("min_lot", None), ("times", 2), ("times", 4), ("p34", None)),
    "size_up_settled": 20,
    "paths_min": 3,
    "paths_sample_rows_min": 30,
    "no_score_warn": 0.2,
    "no_score_refuse": 0.5,
    "exact_cache_s": 900,
    "check_timeout_s": 900,
    "propose_wait_s": 180,
    "ref_features": {"likely": 0.7, "partial": 0.4},
    "ref_neighbours": {"likely": 0.6, "partial": 0.3},
    "ref_cosine": 0.75,
    "ref_trades_min": 200,
    "ref_sample_items": 300,
    "ref_sample_docs": 3000,
    "ref_dimensions": 512,
    "backfill_per_day": 3,
    "backfill_quiet_s": 1800,
    "backfill_runs_max": 8,
    "backfill_run_credits": 3.0,
    "backfill_flight_max_s": 43200,
}


def _load_calibration() -> list[str]:
    """The `risk` part of <HCB_HOME>/risk_calibration.json over the values above, in place (recon.apply_override: an unknown key or a value of another shape is ignored with a log line)."""
    try:
        from . import recon
        return recon.apply_override(CALIBRATION, "risk")
    except Exception:
        return []


_load_calibration()

MODES = ("low", "ask", "auto")
SIZE_RULES = ("min_lot", "times", "p34")
SIZE_OFFERED = ("min_lot", "p34")
BY_KINDS = ("default", "member", "agent", "robot", "app", "copied")
DEFAULT: dict[str, Any] = {
    "v": 1, "mode": "ask",
    "confidence": None,
    "recon": {"on": True, "signals": ["comps", "record", "vanished"], "withdrawn": []},
    "match": {"min": 0.0},
    "refs": {},
    "size": {"rule": "p34", "n": None, "one_lot": False},
    "limits": None,
    "set": {},
}
LEVER_KEYS = ("v", "mode", "confidence", "recon", "match", "refs", "size", "limits", "set")
RECON_KEYS = ("on", "signals", "withdrawn", "blank")
REMOVED_RECON = ("min", "bands_off")
REMOVED_LEVERS = ("recon.min", "recon.bands_off")
REMOVED_LIMITS = ("recon_min",)
SIZE_KEYS = ("rule", "n", "one_lot")
LIMIT_KEYS = ("confidence", "match_min", "refs", "size_rule", "size_n", "budget", "version", "at", "by")
REF_ID = re.compile(r"^[a-z0-9][a-z0-9-]{0,79}@v\d{1,5}$")
REF_PREFIX = re.compile(r"^ref:[a-z0-9][a-z0-9-]{0,79}@v\d{1,5}:$")
FAMILIES = ("record", "events", "vanished", "comps", "custom")
REFS_MAX = 50
SET_MAX = 200
NEEDS_SCORE = ("match_min", "fam_off")
PART_KEYS = (*NEEDS_SCORE, "refs_off", "scored")
PART_REMOVED = ("recon_min", "bands_off", "fallback")
FLOORS = ("rows_one_qty", "menus", "menus_with_outcomes", "deals_2q")
GRID_V = 2
TIERS = ("realised", "measured", "assumed", "reference")
CHECK_STATUS = ("checking", "done", "failed")
CHECKS_KEPT = 8
CHECK_OPTIONS_MAX = 12
CHECK_RETRIES = 2
EXACT_KEPT = 64
PAGE_PURPOSES = ("preview",)

WORDS: dict[str, str] = {
    "said": "P34 would be sent {rows} outcome{s} on {menus} menu{ms}",
    "said_off": "P34 would be sent {rows} outcome{s} on {menus} menu{ms} — none of them reconstructed",
    "would_refuse": "P34 would be sent {n} outcome{s} and will likely refuse",
    "none_yet": "Not counted yet — the outcomes are counted with the next data profile",
    "none_setting": "Not counted for this combination yet — it is counted exactly before it is applied",
    "none_error": "The reconstruction scores could not be read ({why}) — nothing is counted from them",
    "closed": ("The reconstruction scores (data/label_scores) are missing: until they are written again, these "
               "settings leave every reconstructed outcome out"),
    "none_closed": ("Not counted — the reconstruction scores (data/label_scores) are missing, so these settings "
                    "leave every reconstructed outcome out; it is counted exactly before it is applied"),
    "stale": "the data changed since this was counted",
    "window_note": "Counted on the whole history — this business sends {window}; an exact count applies that",
    "unscored_note": ("{n} of {of} reconstructed outcome{s} {have} no score — an item match minimum reads the "
                      "default match for each"),
    "floor.rows_one_qty": "{have} outcome{s}{apart} share the best quantity — P34 needs at least {need}",
    "floor.menus": "{have} menu{s} in the history{apart} — P34 needs at least {need}",
    "floor.menus_with_outcomes": "{have} menu{s} with an outcome{apart} — P34's deeper analysis wants about {need}",
    "floor.deals_2q": "{have} deal{s} with outcomes at two quantities or more{apart}",
    "floor.deals_2q.lost": ("no deal{apart} keeps outcomes at two quantities — P34 may refuse, because it cannot tell "
                            "how quantity matters"),
    "floor.deals_2q.unknown": "deals with outcomes at two quantities are counted by the exact count only",
    "floor.unknown": "not counted yet",
    "said_unsettled": "and {rows} more outcome{s} on {menus} unsettled menu{ms}, sent and left out by P34{until}",
    "unsettled_note": ("The bar and the floors count what P34 learns from: {menus} unsettled menu{ms} ({rows} "
                       "outcome{s}) {are} sent too, and P34 leaves {them} out{until}"),
    "unsettled_note_learned": ("{menus} unsettled menu{ms} ({rows} outcome{s}) {are} counted too: P34 learns {them} as "
                               "open outcomes; {the_oldest} stays unsettled {until}"),
    "unsettled_until": unsettled.WORDS["until_none"],
    "none_split": ("Not counted yet — the next data profile counts the settled menus P34 learns from apart from the "
                   "unsettled ones it leaves out"),
    "none_split_exact": ("Not counted — this count did not tell the settled menus P34 learns from apart from the "
                         "unsettled ones it leaves out; the next count does"),
    "window_note_settled": ("Counted on the settled menus of the whole history — this business sends {window}; an "
                            "exact count applies that"),
    "said_projected": ("P34 would be sent about {rows} outcome{s} on about {menus} menu{ms} once the sampled "
                       "outcomes are built — projected from {n} sample row{ns}"),
    "closed_unreadable": ("The reconstruction scores (data/label_scores) cannot be read: until they are written "
                          "again, these settings leave every reconstructed outcome out"),
    "not_counted": "What P34 would be sent could not be counted — it is not known whether P34 would refuse it",
    "check.checking": "Counting exactly what P34 would be sent — the whole history is read, this can take a minute",
    "check.queued": "Waiting for another count to finish — then this one is counted exactly",
    "check.done": "Counted exactly",
    "check.failed": "The exact count failed: {why}",
    "check.unknown": "no such count — the app was restarted, or newer counts took its place",
    "check.superseded": "newer counts took its place before it started",
    "check.memory": "it could not get the memory it needs ({why})",
    "check.killed": "it ran out of memory",
    "check.timeout": "it took over {minutes} minutes",
    "check.changed": "the tables kept changing while they were counted",
    "check.exit": "the counting process ended without an answer ({why})",
    "check.start": "it could not start ({why})",
}
WORDS_UI: dict[str, str] = {}
HELP: dict[str, dict] = {}


class Invalid(Exception):
    """A record that cannot be stored: every error at once."""

    def __init__(self, errors: list[str] | str):
        self.errors = [errors] if isinstance(errors, str) else list(errors)
        super().__init__("; ".join(self.errors))


class Conflict(Exception):
    """The record changed meanwhile (a stale `base`)."""


class Forbidden(Exception):
    """A change this caller may not make — `words` say why."""

    def __init__(self, words: str):
        self.words = words
        super().__init__(words)


def enabled() -> bool:
    """The switch (R8): environment HCB_RISK other than `off`."""
    return os.environ.get("HCB_RISK", "").strip().lower() != "off"


def cc_own() -> float:
    v = CALIBRATION.get("cc_own")
    if isinstance(v, (int, float)) and not isinstance(v, bool):
        return float(v)
    from . import p34_context
    return float(p34_context.CC_DEFAULT)



def _number(v: Any) -> float | None:
    """A finite number (never a bool, never text), else None — an integer beyond a float's range too (JSON may carry one: never an OverflowError)."""
    if isinstance(v, bool) or not isinstance(v, (int, float)):
        return None
    try:
        f = float(v)
    except OverflowError:
        return None
    return f if f == f and f not in (float("inf"), float("-inf")) else None


def _loose(v: Any) -> float | None:
    """A finite number as a STORED setting is read (the request's own reader, risk_cut._num): numeric text too, never a bool; else None."""
    if v is None or isinstance(v, bool):
        return None
    try:
        f = float(v)
    except (TypeError, ValueError, OverflowError):
        return None
    return f if f == f and f not in (float("inf"), float("-inf")) else None


def _listed(v: Any) -> list | None:
    return list(v) if isinstance(v, (list, tuple, set, frozenset)) else None


def _snap(x: float, step: float) -> float:
    step = float(step) if step and step > 0 else 0.01
    return round(round(x / step) * step, 2) + 0.0


def _match_step() -> float:
    """The match minimum's step — the grid's (recon.CALIBRATION): every value the lever can hold is a cell of the grid, so a preview is arithmetic."""
    from . import recon
    return float(recon.CALIBRATION["grid_match_step"])


def _words(v: Any, allowed: tuple | None, name: str, errs: list[str]) -> list[str] | None:
    """A list of distinct words (sorted) — each of `allowed`; a bad entry is dropped and reported, the rest kept."""
    if not isinstance(v, (list, tuple)):
        errs.append(f"{name}: a list" + (f" of {', '.join(allowed)}" if allowed else ""))
        return None
    out = set()
    for x in v:
        w = x.strip().lower() if isinstance(x, str) else None
        if not w or (allowed is not None and w not in allowed):
            errs.append(f"{name}: `{str(x)[:40]}` is not one of {', '.join(allowed or ())}")
            continue
        out.add(w)
    return sorted(out)


def _set_of(v: Any, errs: list[str]) -> dict:
    """A stored record's `set` — {lever id: {by, by_kind, at, seq}}; a bad entry is dropped and reported."""
    if not isinstance(v, dict):
        errs.append("set: an object")
        return {}
    out: dict[str, dict] = {}
    for k, e in list(v.items())[:SET_MAX]:
        if k in REMOVED_LEVERS:
            continue
        at, seq = (_number(e.get("at")), _number(e.get("seq"))) if isinstance(e, dict) else (None, None)
        if not isinstance(k, str) or not k or len(k) > 120 or not isinstance(e, dict) \
                or e.get("by_kind") not in BY_KINDS or at is None or seq is None:
            errs.append(f"set: `{str(k)[:40]}` is no {{by, by_kind, at, seq}} entry")
            continue
        out[k] = {"by": str(e.get("by") or "")[:120], "by_kind": e["by_kind"], "at": at, "seq": int(seq)}
        if e.get("via") == "data":
            out[k]["via"] = "data"
    return out


def _limits_of(v: Any, errs: list[str]) -> dict | None:
    """`limits` — what the app may do by itself under mode auto: the SHAPE only (the consent, who may set it and what it must hold belong to the store and the consent dialog)."""
    if not isinstance(v, dict):
        errs.append("limits: an object, or null")
        return None
    out: dict[str, Any] = {}
    n0 = len(errs)
    for k, x in v.items():
        if k in REMOVED_LIMITS:
            continue
        if k not in LIMIT_KEYS:
            errs.append(f"limits.{str(k)[:40]}: not a limit ({', '.join(LIMIT_KEYS)})")
            continue
        f = _number(x)
        if k == "confidence":
            if f is None or not -1 <= f <= 1:
                errs.append("limits.confidence: a number -1..1")
                continue
            out[k] = _snap(f, CALIBRATION["confidence_step"])
        elif k == "match_min":
            if f is None or not 0 <= f <= 1:
                errs.append(f"limits.{k}: a number 0..1")
                continue
            out[k] = _snap(f, _match_step())
        elif k == "refs":
            if not isinstance(x, bool):
                errs.append("limits.refs: true or false")
                continue
            out[k] = x
        elif k == "size_rule":
            if x not in SIZE_RULES:
                errs.append(f"limits.size_rule: one of {', '.join(SIZE_RULES)}")
                continue
            out[k] = x
        elif k == "size_n":
            if x is not None and (f is None or f <= 1):
                errs.append("limits.size_n: a number above 1, or null")
                continue
            out[k] = None if x is None else round(f, 2)
        elif k == "budget":
            if x is not None and (f is None or f < 0):
                errs.append("limits.budget: a number 0 or above, or null")
                continue
            out[k] = None if x is None else round(f, 2)
        elif k == "version":
            if f is None or f != int(f) or f < 1:
                errs.append("limits.version: a whole number 1 or above")
                continue
            out[k] = int(f)
        elif k == "at":
            if f is None or f < 0:
                errs.append("limits.at: a time")
                continue
            out[k] = f
        elif k == "by":
            if not isinstance(x, str):
                errs.append("limits.by: text")
                continue
            out[k] = x[:120]
    return out if len(errs) == n0 else None


def norm_levers(v: Any, base: dict | None = None) -> tuple[dict, list[str]]:
    """A (partial) record merged on `base` (None: DEFAULT) → (the whole record in its normal form, every error)."""
    errs: list[str] = []
    stored = base is None
    out = copy.deepcopy(DEFAULT) if stored else norm_levers(base)[0]
    if v is None:
        v = {}
    if not isinstance(v, dict):
        return out, ["levers: an object"]
    for k in v:
        if k not in LEVER_KEYS:
            errs.append(f"{str(k)[:40]}: not a lever ({', '.join(x for x in LEVER_KEYS if x not in ('v', 'set'))})")
    if "v" in v and v["v"] != 1:
        errs.append("v: 1")
    if "mode" in v:
        if v["mode"] in MODES:
            out["mode"] = v["mode"]
        else:
            errs.append(f"mode: one of {', '.join(MODES)}")
    if "confidence" in v:
        f = _number(v["confidence"])
        if v["confidence"] is None:
            out["confidence"] = None
        elif f is None or not -1 <= f <= 1:
            errs.append("confidence: a number -1..1, or null for P34's own")
        else:
            out["confidence"] = _snap(f, CALIBRATION["confidence_step"])
    if "recon" in v:
        rc = v["recon"]
        if not isinstance(rc, dict):
            errs.append("recon: an object")
            rc = {}
        for k in rc:
            if k in REMOVED_RECON:
                if not stored:
                    errs.append(f"recon.{k}: {WORDS['removed_lever']}")
            elif k not in RECON_KEYS:
                errs.append(f"recon.{str(k)[:40]}: not a lever ({', '.join(RECON_KEYS[:-1])})")
        cur = out["recon"]
        before = set(cur["signals"])
        if "on" in rc:
            if isinstance(rc["on"], bool):
                cur["on"] = rc["on"]
            else:
                errs.append("recon.on: true or false")
        if "signals" in rc:
            got = _words(rc["signals"], FAMILIES, "recon.signals", errs)
            if got is not None:
                cur["signals"] = got
        gone = set(cur["withdrawn"])
        if "withdrawn" in rc and stored:
            got = _words(rc["withdrawn"], FAMILIES, "recon.withdrawn", errs)
            if got is not None:
                gone = set(got)
        elif "withdrawn" in rc:
            quiet: list[str] = []
            got = _words(rc["withdrawn"], FAMILIES, "recon.withdrawn", quiet)
            if got is None or quiet or set(got) != gone:
                errs.append("recon.withdrawn: kept by the app — a family is withdrawn by taking it out of "
                            "recon.signals and admitted again by putting it back")
        cur["withdrawn"] = sorted((gone | (before - set(cur["signals"]))) - set(cur["signals"]))
        if "blank" in rc:
            want = p34.norm_blank(rc["blank"]) if isinstance(rc["blank"], (list, tuple)) else None
            if stored and want is not None:
                cur["blank"] = want
            elif want is None or want != cur.get("blank"):
                errs.append("recon.blank: the outcome methods left blank are changed on the Data tab, not here")
    if "match" in v:
        mt = v["match"]
        if not isinstance(mt, dict):
            errs.append("match: an object")
            mt = {}
        for k in mt:
            if k != "min":
                errs.append(f"match.{str(k)[:40]}: not a lever (min)")
        if "min" in mt:
            f = _number(mt["min"])
            if f is None or not 0 <= f <= 1:
                errs.append("match.min: a number 0..1")
            else:
                out["match"]["min"] = _snap(f, _match_step())
    if "refs" in v:
        if not isinstance(v["refs"], dict):
            errs.append("refs: an object {\"<set>@v<N>\": true or false}")
        else:
            for k, on in v["refs"].items():
                if not isinstance(k, str) or not REF_ID.match(k):
                    errs.append(f"refs: `{str(k)[:40]}` is no reference set (\"<set>@v<N>\")")
                elif on is None:
                    out["refs"].pop(k, None)
                elif not isinstance(on, bool):
                    errs.append(f"refs.{k}: true or false")
                elif k not in out["refs"] and len(out["refs"]) >= REFS_MAX:
                    errs.append(f"refs: at most {REFS_MAX} reference sets")
                    break
                else:
                    out["refs"][k] = on
            out["refs"] = {k: out["refs"][k] for k in sorted(out["refs"])}
    if "size" in v:
        sz = v["size"]
        if not isinstance(sz, dict):
            errs.append("size: an object")
            sz = {}
        for k in sz:
            if k not in SIZE_KEYS:
                errs.append(f"size.{str(k)[:40]}: not a lever ({', '.join(SIZE_KEYS)})")
        cur = out["size"]
        rule = cur["rule"]
        if "rule" in sz:
            if sz["rule"] in SIZE_RULES:
                rule = sz["rule"]
            else:
                errs.append(f"size.rule: one of {', '.join(SIZE_RULES)}")
        n = cur["n"] if rule == "times" else None
        said = len(errs)
        if sz.get("n") is not None:
            f = _number(sz["n"])
            if rule != "times":
                errs.append("size.n: only with the rule `times`")
            elif f is None or f <= 1:
                errs.append("size.n: a number above 1")
            else:
                n = int(f) if f == int(f) else round(f, 2)
        if rule == "times" and (n is None or len(errs) > said):
            if len(errs) == said:
                errs.append("size.n: the rule `times` needs a number above 1")
        else:
            cur["rule"], cur["n"] = rule, n
        if "one_lot" in sz:
            if isinstance(sz["one_lot"], bool):
                cur["one_lot"] = sz["one_lot"]
            else:
                errs.append("size.one_lot: true or false")
    if "limits" in v:
        if v["limits"] is None:
            out["limits"] = None
        else:
            got = _limits_of(v["limits"], errs)
            if got is not None:
                out["limits"] = got
    if stored and "set" in v:
        out["set"] = _set_of(v["set"], errs)
    out["v"] = 1
    return out, errs


def _norm_part(v: Any, errors: list | None = None) -> dict:
    errs: list[str] = []
    if isinstance(v, (bytes, bytearray)):
        v = bytes(v).decode("utf-8", "replace")
    if isinstance(v, str):
        try:
            v = json.loads(v) if v.strip() else None
        except (ValueError, RecursionError):
            errs.append("not JSON")
            v = None
    out: dict[str, Any] = {}
    if isinstance(v, dict):
        for k in v:
            if k not in PART_KEYS and k not in PART_REMOVED:
                errs.append(f"{str(k)[:40]}: not a key of the risk setting")
        if v.get("match_min") is not None:
            f = _loose(v["match_min"])
            if f is None or f < 0:
                errs.append("match_min: a number 0..1")
            else:
                if f > 1:
                    errs.append("match_min: at most 1 (read as 1)")
                    f = 1.0
                f = round(f, 2)
                if f > 0:
                    out["match_min"] = f
        if v.get("fam_off") is not None:
            got = _listed(v["fam_off"])
            if got is None:
                errs.append("fam_off: a list of signal families")
            else:
                fams = _words(got, FAMILIES, "fam_off", errs)
                if fams:
                    out["fam_off"] = fams
        if v.get("refs_off") is not None:
            got = _listed(v["refs_off"])
            if got is None:
                errs.append("refs_off: a list of reference sets' prefixes (\"ref:<set>@v<N>:\")")
            else:
                refs = set()
                for x in got:
                    w = x.strip() if isinstance(x, str) else ""
                    if REF_PREFIX.match(w):
                        refs.add(w)
                    else:
                        errs.append(f"refs_off: `{str(x)[:40]}` is no reference set prefix (\"ref:<set>@v<N>:\")")
                if len(refs) > REFS_MAX:
                    errs.append(f"refs_off: at most {REFS_MAX} sets")
                if refs:
                    out["refs_off"] = sorted(refs)[:REFS_MAX]
        if needs_score(out):
            if v.get("scored") is True:
                out["scored"] = True
            elif v.get("scored") not in (None, False):
                errs.append("scored: true or absent")
    elif v is not None:
        errs.append("an object")
    if errors is not None:
        errors.extend(errs)
    return out


def needs_score(part: dict | None) -> bool:
    """The request part reads the score table (a match minimum or a withdrawn family)."""
    return any((part or {}).get(k) for k in NEEDS_SCORE)


def request_part(levers: dict, b: dict | None = None) -> dict:
    lv = levers if isinstance(levers, dict) else {}
    rc = lv.get("recon") if isinstance(lv.get("recon"), dict) else {}
    mt = lv.get("match") if isinstance(lv.get("match"), dict) else {}
    refs = lv.get("refs") if isinstance(lv.get("refs"), dict) else {}
    out = _norm_part({"match_min": mt.get("min"), "fam_off": rc.get("withdrawn"),
                      "refs_off": [f"ref:{k}:" for k, on in refs.items() if on is False and isinstance(k, str)
                                   and REF_ID.match(k)]})
    if b is not None and needs_score(out):
        had = _norm_part(b.get("label_risk")).get("scored")
        try:
            from . import recon
            table = bool(b.get("folder")) and recon.scores_path(b["folder"]) is not None
        except Exception:
            table = False
        if had or table:
            out["scored"] = True
    return out


def _size_rank(sz: Any) -> tuple:
    sz = sz if isinstance(sz, dict) else {}
    rule = sz.get("rule") if sz.get("rule") in SIZE_RULES else "p34"
    return (SIZE_RULES.index(rule), float(sz.get("n") or 0) if rule == "times" else 0.0)


def _sets(old: Any, new: Any) -> str:
    old, new = frozenset(old or ()), frozenset(new or ())
    return "" if old == new else "looser" if new - old else "tighter"


def compare(old: dict, new: dict) -> dict:
    old = old if isinstance(old, dict) else {}
    new = new if isinstance(new, dict) else {}
    out: dict[str, Any] = {"looser": [], "tighter": [], "other": []}

    def put(lever: str, way: str) -> None:
        if way:
            out[way].append(lever)

    def part(d: dict, k: str) -> dict:
        return d.get(k) if isinstance(d.get(k), dict) else {}
    for k in ("mode", "limits"):
        if old.get(k, DEFAULT[k]) != new.get(k, DEFAULT[k]):
            put(k, "other")
    co, cn = (cc_own() if d.get("confidence") is None else float(d["confidence"]) for d in (old, new))
    if old.get("confidence") != new.get("confidence"):
        put("confidence", "looser" if cn < co else "tighter" if cn > co else "other")
    ro, rn = ({**DEFAULT["recon"], **part(d, "recon")} for d in (old, new))
    if bool(ro["on"]) != bool(rn["on"]):
        put("recon.on", "looser" if rn["on"] else "tighter")
    ways = {_sets(ro["signals"], rn["signals"]), _sets(rn["withdrawn"], ro["withdrawn"])} - {""}
    put("recon.signals", "looser" if "looser" in ways else "tighter" if ways else "")
    if "blank" in ro and "blank" in rn:
        lo, ln = frozenset(ro["blank"] or ()), frozenset(rn["blank"] or ())
        if lo != ln:
            put("recon.blank", "tighter" if ln > lo else "looser")
    mo, mn = (float(({**DEFAULT["match"], **part(d, "match")})["min"] or 0) for d in (old, new))
    if mo != mn:
        put("match.min", "looser" if mn < mo else "tighter")
    fo, fn = part(old, "refs"), part(new, "refs")
    for k in sorted(set(fo) | set(fn)):
        a, c = fo.get(k), fn.get(k)
        if a == c:
            continue
        put(f"refs.{k}", "tighter" if c is False else "looser" if a is False or c is True else "other")
    so, sn = ({**DEFAULT["size"], **part(d, "size")} for d in (old, new))
    a, c = _size_rank(so), _size_rank(sn)
    lot = "" if bool(so["one_lot"]) == bool(sn["one_lot"]) else "looser" if sn["one_lot"] else "tighter"
    if a != c or lot:
        ways = {("looser" if c > a else "tighter") if a != c else "", lot} - {""}
        put("size.rule", "looser" if "looser" in ways else "tighter")
    out["same"] = not (out["looser"] or out["tighter"] or out["other"])
    return out


def admitted_families(b: dict) -> tuple:
    """The signal families this business's reconstruction may use — `recon.signals` of the record in force; before any record the standard ones (the default record's)."""
    from . import recon
    try:
        signals = set(_levers(b)["recon"]["signals"])
    except Exception:
        return tuple(recon.STANDARD)
    order = (*recon.STANDARD, *(f for f in recon.FAMILIES if f not in recon.STANDARD))
    return tuple(f for f in order if f in signals)


def _in_force(b: dict) -> dict:
    b = b if isinstance(b, dict) else {}
    part = _norm_part(b.get("label_risk"))
    lv = copy.deepcopy(DEFAULT)
    rc = lv["recon"]
    rc["on"] = p34.policy_of(b) == "all"
    rc["withdrawn"] = list(part.get("fam_off") or [])
    rc["signals"] = [f for f in rc["signals"] if f not in rc["withdrawn"]]
    rc["blank"] = p34.blank_of(b)
    lv["match"]["min"] = float(part.get("match_min") or 0.0)
    lv["refs"] = {x[len("ref:"):-1]: False for x in part.get("refs_off") or []}
    return lv



def measured_methods(b: dict) -> list[str]:
    try:
        from . import labels
        fn = getattr(labels, "measured_methods", None)
        bid = (b or {}).get("id")
        if fn is None or not bid:
            return []
        doc = (labels.latest(bid) or {}).get("doc") or {}
        got = fn(doc) if isinstance(doc, dict) else None
        out = sorted({str(m).strip() for m in (got or ()) if isinstance(m, str) and str(m).strip()})
        return out[:labels.METHODS_MAX * 4]
    except Exception:
        return []


def _job(b: dict) -> dict:
    from . import recon
    part = _norm_part(b.get("label_risk"))
    cal = recon.CALIBRATION

    def unit(v: Any) -> float:
        f = _loose(v)
        return 0.0 if f is None else min(1.0, max(0.0, f))
    return {"measured": measured_methods(b),
            "cal": {"match": {k: unit(v) for k, v in (cal.get("fallback_match") or {}).items()},
                    "step": cal["grid_match_step"], "qty_top": cal["qty_top"], "rows_max": cal["scores_rows_max"]},
            "setting": {"fam_off": list(part.get("fam_off") or []), "refs_off": list(part.get("refs_off") or []),
                        "blank": p34.blank_of(b)}}


def profile_job(b: dict) -> dict | None:
    """The `scores` part of the data profile's child job (profile._scores_job) — or None: the grid is not computed, and the pass, its job and profile.due are exactly what they were."""
    from . import profile, recon
    b = b if isinstance(b, dict) else {}
    bid, folder = b.get("id"), b.get("folder")
    if not bid or not folder:
        return None
    if not (recon.scores_path(folder) is not None or _record_counts(b) or profile.scores_requested(bid)):
        return None
    return _job(b)


def _record_counts(b: dict) -> bool:
    try:
        if str(b.get("label_risk") or "").strip():
            return True
        br = brief(b)
        return bool(br and not br.get("quiet"))
    except Exception:
        return False


def grid(b: dict) -> dict | None:
    from . import profile
    g = profile.scores((b or {}).get("id") or "")
    return g if isinstance(g, dict) and g.get("v") else None


def _plural(n: Any) -> str:
    return "" if n == 1 else "s"


def floors(sent: dict, now: dict | None = None) -> list[dict]:
    from . import fit_window
    sent = sent if isinstance(sent, dict) else {}
    part = sent.get("unsettled") if isinstance(sent.get("unsettled"), dict) else None
    if part is not None and part.get("counted"):
        part = None

    def have(k: str) -> int | None:
        v = sent.get(k)
        return int(v) if isinstance(v, (int, float)) and not isinstance(v, bool) else None
    out = []
    for fid, key, need, hard in (("rows_one_qty", "best_qty_rows", fit_window.LABELLED_ONE_QTY_MIN, True),
                                 ("menus", "menus", fit_window.MENUS_MIN, True),
                                 ("menus_with_outcomes", "menus_with_outcomes", p34.DEEP_MENUS, False),
                                 ("deals_2q", "deals_2q", 1, False)):
        h = have(key)
        u = _int(part.get(key)) if part is not None and part.get(key) is not None else None
        if h is None:
            words = WORDS["floor.deals_2q.unknown" if fid == "deals_2q" and sent.get("rows") is not None
                          else "floor.unknown"]
        elif fid == "deals_2q" and h == 0 and int((now or {}).get("deals_2q") or 0) > 0:
            words = WORDS["floor.deals_2q.lost"].format(apart=unsettled.apart(u))
        else:
            words = WORDS[f"floor.{fid}"].format(have=f"{h:,}", need=f"{int(need):,}", s=_plural(h),
                                                 apart=unsettled.apart(u))
        out.append({"id": fid, "need": int(need), "have": h, "ok": None if h is None else h >= need, "hard": hard,
                    "words": words, **({"unsettled": u if h is not None else None} if "unsettled" in sent else {})})
    return out


def _empty_sent() -> dict:
    return {"rows": None, "by_tier": {t: None for t in TIERS}, "menus": None, "menus_with_outcomes": None,
            "best_qty_rows": None, "gains": None, "deals_2q": None, "sales_rows": None, "blanked": {}}


def _none(said: str, *, at: Any = 0, stale: bool = False, warning: str = "", blk: dict | None = None) -> dict:
    sent = _empty_sent()
    hz = bool((blk or {}).get("horizon"))
    if hz:
        sent["unsettled"] = None
    return {"source": "none", "at": at or 0, "stale": bool(stale), "window_note": "", "unscored_note": "",
            "sent": sent, "floors": floors(sent), "ok": None, "said": said, "warning": warning,
            **({"unsettled": blk} if hz else {})}



SPLIT = ("rows", "menus", "menus_with_outcomes", "best_qty_rows", "gains", "deals_2q")


def _block(b: dict, anchor: Any = None) -> dict:
    """unsettled.info(b, anchor) — {horizon, t_hours, anchor, learned, words}; never raises (unreadable: no horizon, nothing is split — as before the horizon)."""
    try:
        return unsettled.info(b, anchor)
    except Exception:
        return {"horizon": None, "t_hours": None, "anchor": None, "learned": False, "words": {}}


def _grid_block(b: dict) -> dict:
    """The block of a preview the stored grid answers: the profile's (profile.block — anchored where the profile read the history)."""
    try:
        from . import profile
        return profile.block(str(b.get("id") or ""), b)
    except Exception:
        return _block(b)


def _late_part(whole: dict, settled: dict, blk: dict, oldest: dict | None = None) -> dict:
    def n(v: Any) -> int | None:
        return int(v) if isinstance(v, (int, float)) and not isinstance(v, bool) else None
    out: dict[str, Any] = {}
    for k in SPLIT:
        a, s = n(whole.get(k)), n(settled.get(k))
        out[k] = max(0, a - s) if a is not None and s is not None else None
    wt, st = whole.get("by_tier"), settled.get("by_tier")
    out["by_tier"] = ({t: max(0, int(wt.get(t) or 0) - int(st.get(t) or 0)) for t in TIERS}
                      if isinstance(wt, dict) and isinstance(st, dict) else None)
    out.update(_until_of(oldest))
    out["counted"] = bool((blk or {}).get("learned"))
    return out


def _oldest_mark(t: Any, blk: dict) -> dict:
    """unsettled.mark of the oldest unsettled menu's T (`t`; None: not known) — {} when it cannot be read."""
    try:
        return unsettled.mark(t, blk) if t is not None else {}
    except Exception:
        return {}


def _until_of(mk: dict | None) -> dict:
    mk = mk if isinstance(mk, dict) else {}
    return {"until": mk.get("until") or WORDS["unsettled_until"], "past": bool(mk.get("until") and mk.get("past"))}


_WHOLE = ("menus", "menus_with_outcomes")


def _with_part(sent: dict, part: dict) -> dict:
    out = dict(sent)
    for k in SPLIT:
        if isinstance(out.get(k), int) and isinstance(part.get(k), int):
            whole = part.get(f"{k}_all")
            out[k] = whole if k in _WHOLE and isinstance(whole, int) else out[k] + part[k]
    if isinstance(out.get("by_tier"), dict) and isinstance(part.get("by_tier"), dict):
        out["by_tier"] = {t: int(out["by_tier"].get(t) or 0) + int(part["by_tier"].get(t) or 0) for t in TIERS}
    return out


def _said_part(part: dict | None) -> str:
    if not isinstance(part, dict) or part.get("counted") or not _int(part.get("rows")):
        return ""
    rows, menus = _int(part.get("rows")), _int(part.get("menus_with_outcomes"))
    from .fit_window import oldest
    return " — " + WORDS["said_unsettled"].format(rows=f"{rows:,}", s=_plural(rows), menus=f"{menus:,}",
                                                  ms=_plural(menus), until=oldest(part.get("until"), menus))


def unsettled_note(pv: dict) -> str:
    s = pv.get("sent") if isinstance(pv, dict) and isinstance(pv.get("sent"), dict) else {}
    part = s.get("unsettled") if isinstance(s.get("unsettled"), dict) else None
    if part is None:
        return ""
    menus, rows = _int(part.get("menus")), _int(part.get("rows"))
    if not menus and not rows:
        return ""
    counted, until = bool(part.get("counted")), part.get("until") or ""
    from .fit_window import _dated, oldest, they
    return WORDS["unsettled_note_learned" if counted else "unsettled_note"].format(
        menus=f"{menus:,}", ms=_plural(menus), rows=f"{rows:,}", s=_plural(rows), are="is" if menus == 1 else "are",
        **they(menus), until=(_dated(until) or unsettled.WORDS["until_one"]) if counted else oldest(until, menus))


def _at(axis: Any, value: float) -> int | None:
    """The index of `value` on a grid axis, None when it is not one of its minimums."""
    for i, x in enumerate(axis if isinstance(axis, list) else []):
        if abs(float(x) - float(value)) < 1e-6:
            return i
    return None


def _stale(b: dict, g: dict) -> bool:
    """The grid is not of the tables, the score table or the job of now (it is counted again at the next pass)."""
    try:
        from . import recon
        from .profile_child import file_sigs, scores_key
        folder = b.get("folder")
        if not folder:
            return True
        return bool(g.get("files") != file_sigs(folder) or g.get("sig") != recon.scores_sig(folder)
                    or g.get("key") != scores_key(_job(b)))
    except Exception:
        return True


def _closed(b: dict, part: dict) -> bool:
    if not needs_score(part) or not _norm_part((b or {}).get("label_risk")).get("scored"):
        return False
    try:
        from . import recon
        return not (b.get("folder") and recon.scores_path(b["folder"]) is not None)
    except Exception:
        return True


def _cached_exact(b: dict, levers: dict) -> dict | None:
    """A fresh EXACT count of exactly this candidate, as a preview — the count job's cache (`checked`: stats and one small query, never a table)."""
    try:
        return checked(b, levers)
    except Exception:
        return None


def preview(b: dict, levers: dict | None = None) -> dict:
    b = b if isinstance(b, dict) else {}
    lv = norm_levers(levers)[0] if levers is not None else _levers(b)
    exact = _cached_exact(b, lv)
    if isinstance(exact, dict):
        return exact
    blk = _grid_block(b)
    g = grid(b)
    if g is None or (not g.get("error") and g.get("v") != GRID_V):
        return _none(WORDS["none_yet"], blk=blk)
    stale = _stale(b, g)
    if g.get("error") or not isinstance(g.get("cum"), dict):
        return _none(WORDS["none_error"].format(why=str(g.get("error") or "no counts")[:200]), at=g.get("at"),
                     stale=stale, warning=WORDS["none_error"].format(why=str(g.get("error") or "no counts")[:200]),
                     blk=blk)
    part, gs = request_part(lv), g.get("setting") if isinstance(g.get("setting"), dict) else {}
    on = bool(lv["recon"]["on"])
    closed = on and _closed(b, part)
    if closed and not part.get("match_min"):
        return _none(WORDS["none_closed"], at=g.get("at"), stale=stale, warning=WORDS["closed"], blk=blk)
    cells = on and not closed
    same = (list(gs.get("refs_off") or []) == list(part.get("refs_off") or [])
            and list(gs.get("blank") or []) == p34.blank_of(b)
            and (not cells or list(gs.get("fam_off") or []) == list(part.get("fam_off") or [])))
    j = _at(g.get("M"), lv["match"]["min"])
    if not same or (cells and j is None):
        return _none(WORDS["none_setting"], at=g.get("at"), stale=stale, warning=WORDS["closed"] if closed else "",
                     blk=blk)
    whole = _grid_sent(g, j, cells, closed)
    sent, late, cnt = whole, None, g
    if blk.get("horizon"):
        try:
            from . import profile
            sg = profile.counted_view(g, {**blk, "learned": False})
        except Exception:
            sg = None
        if (not isinstance(sg, dict) or not isinstance(sg.get("cum"), dict)) and blk.get("learned"):
            late = _unknown_part()
        elif not isinstance(sg, dict) or not isinstance(sg.get("cum"), dict):
            return _none(WORDS["none_split"], at=g.get("at"), stale=stale, blk=blk)
        else:
            settled = _grid_sent(sg, j, cells, closed)
            try:
                from . import profile
                first = profile.first_unsettled_T(str(b.get("id") or ""), blk.get("horizon"))
            except Exception:
                first = None
            late = _late_part(whole, settled, blk, _oldest_mark(first, blk))
            sent, cnt = (whole, g) if late["counted"] else (settled, sg)
        sent["unsettled"] = late
    rows = sent["rows"]
    fl = floors(sent)
    ok = all(f["ok"] is True for f in fl if f["hard"])
    window_note = ""
    try:
        from . import fit_window
        win = fit_window.of(b)
        if win:
            split = isinstance(late, dict) and not late["counted"] and (late.get("rows") or late.get("menus"))
            window_note = WORDS["window_note_settled" if split else "window_note"].format(
                window=fit_window.short(win))
    except Exception:
        window_note = ""
    no_score, spec_all = int(cnt.get("no_score") or 0), int(cnt.get("spec_labelled") or 0)
    unscored = (WORDS["unscored_note"].format(n=f"{no_score:,}", of=f"{spec_all:,}", s=_plural(spec_all),
                                              have="has" if no_score == 1 else "have")
                if cells and no_score and part.get("match_min") else "")
    mwo = sent["menus_with_outcomes"]
    said = WORDS["said" if cells else "said_off"].format(rows=f"{rows:,}", s=_plural(rows), menus=f"{mwo:,}",
                                                         ms=_plural(mwo)) + _said_part(late)
    warning = [] if ok else [WORDS["would_refuse"].format(n=f"{rows:,}", s=_plural(rows))]
    if closed:
        warning.append(WORDS["closed"])
    return {"source": "grid", "at": g.get("at") or 0, "stale": stale, "window_note": window_note,
            "unscored_note": unscored, "sent": sent, "floors": fl, "ok": ok, "said": said,
            "warning": ". ".join(warning), **({"unsettled": blk} if blk.get("horizon") else {})}


def _grid_sent(g: dict, j: int | None, cells: bool, closed: bool) -> dict:
    cum, base, off = g["cum"], g.get("base") or {}, g.get("off") or {}
    labelled = int(g.get("labelled") or 0)
    if cells:
        def cell(k: str) -> int:
            col = cum.get(k)
            return int(col[j]) if isinstance(col, list) and j is not None and j < len(col) else 0
        rows, spec, unst, ref = cell("rows"), cell("spec"), cell("unstated"), cell("reference")
        meas = min(spec, cell("measured"))
        return {"rows": rows,
                "by_tier": {"realised": rows - spec - unst - ref, "measured": meas, "assumed": spec - meas + unst,
                            "reference": ref},
                "menus": int(base.get("menus") or 0), "menus_with_outcomes": cell("menus_with_outcomes"),
                "best_qty_rows": cell("best_qty_rows"), "gains": cell("gains"), "deals_2q": None,
                "sales_rows": None, "blanked": {"risk": max(0, labelled - rows)} if labelled > rows else {}}
    rows, ref = int(off.get("rows") or 0), int(off.get("reference") or 0)
    return {"rows": rows, "by_tier": {"realised": rows - ref, "measured": 0, "assumed": 0, "reference": ref},
            "menus": int(base.get("menus") or 0), "menus_with_outcomes": int(off.get("menus_with_outcomes") or 0),
            "best_qty_rows": int(off.get("best_qty_rows") or 0), "gains": int(off.get("gains") or 0),
            "deals_2q": None, "sales_rows": None,
            "blanked": {"risk" if closed else "policy": max(0, labelled - rows)} if labelled > rows else {}}



_check_lock = threading.Lock()
_checks_guard = threading.Lock()
_checks: dict[str, dict[str, dict]] = {}
_queue: list[dict] = []
_work = {"alive": False}
_exact: dict[str, dict[str, dict]] = {}


def _sha(v: Any) -> str:
    return hashlib.sha1(json.dumps(v, sort_keys=True, default=str, separators=(",", ":")).encode()).hexdigest()


def _file_sig(p: Any) -> list | None:
    """[file name, mtime_ns, size] of a table file (a stat) — None without one."""
    try:
        st = p.stat()
        return [p.name, st.st_mtime_ns, st.st_size]
    except (OSError, AttributeError):
        return None


def _table_sigs(folder: Any) -> dict:
    from . import recon
    out = {name: _file_sig(p34.table_path(folder, name)) for name in p34.REQUEST_TABLES}
    out["scores"] = _file_sig(recon.scores_path(folder))
    return out


def _candidate(b: dict, lv: dict, ms: list) -> dict:
    part = request_part(lv)
    stored = _norm_part((b or {}).get("label_risk"))
    if part and part == {k: v for k, v in stored.items() if k != "scored"}:
        if stored.get("scored"):
            part = {**part, "scored": True}
    else:
        part = request_part(lv, b)
    setting = p34.risk_of({"label_risk": json.dumps(part)}) if part else {}
    policy = "all" if lv["recon"]["on"] else "observed"
    blk = _block(b)
    ident = {"v": 3, "policy": policy, "blank": p34.blank_of(b), "window": p34.window_of(b), "setting": setting,
             "measured": list(ms or []), "horizon": blk.get("horizon")}
    return {"levers": lv, "policy": policy, "setting": setting, "cand": _sha(ident), "blk": blk}


def _candidates(b: dict, options: Any, ms: list) -> list[dict]:
    """`check_start`'s options as candidates, one per option, in their order."""
    if isinstance(options, dict):
        options = [options]
    if not isinstance(options, (list, tuple)) or not options:
        raise Invalid("options: a list of candidates ({\"levers\": a whole lever record})")
    if len(options) > CHECK_OPTIONS_MAX:
        raise Invalid(f"options: at most {CHECK_OPTIONS_MAX} candidates in one count")
    out, errs = [], []
    for i, o in enumerate(options):
        if not isinstance(o, dict):
            errs.append(f"options[{i}]: an object")
            continue
        option = "levers" in o or not set(o) & set(LEVER_KEYS)
        lv = o.get("levers") if option else o
        if lv is None:
            rec = _levers(b)
        elif isinstance(lv, dict):
            rec, bad = norm_levers(lv)
            errs.extend(f"options[{i}]: {e}" for e in bad)
        else:
            errs.append(f"options[{i}].levers: a lever record")
            continue
        out.append(_candidate(b, rec, ms))
    if errs:
        raise Invalid(errs)
    return out


def _sample_of(b: dict, sample: Any) -> dict | None:
    if sample is None:
        return None
    if not isinstance(sample, dict) or not isinstance(sample.get("file"), str) or not sample["file"].strip() \
            or sample.get("drawn") not in (None, "all", "random"):
        raise Invalid("sample: {\"file\": a path inside the business folder, \"drawn\": \"random\" or \"all\"}")
    rel = sample["file"].strip()
    return {"file": rel, "drawn": sample.get("drawn") or "random",
            "sig": _file_sig(pathlib.Path(str(b.get("folder") or "")) / rel)}


def _key(cand: str, sigs: dict, sample: dict | None = None) -> str:
    """A count's key: the candidate, the files it is counted on and — a projection — its sample."""
    return _sha({"cand": cand, "tables": sigs, "sample": sample})


def _cache_get(bid: str, key: str, now: float | None = None) -> dict | None:
    now = now or time.time()
    ttl = float(CALIBRATION["exact_cache_s"])
    with _checks_guard:
        kept = _exact.get(bid)
        if not kept:
            return None
        for k in [k for k, e in kept.items() if now - float(e.get("at") or 0) > ttl]:
            del kept[k]
        if not kept:
            _exact.pop(bid, None)
            return None
        return kept.get(key)


def _cache_put(bid: str, key: str, entry: dict) -> None:
    now, ttl = time.time(), float(CALIBRATION["exact_cache_s"])
    with _checks_guard:
        for other in list(_exact):
            for k in [k for k, e in _exact[other].items() if now - float(e.get("at") or 0) > ttl]:
                del _exact[other][k]
            if not _exact[other]:
                del _exact[other]
        kept = _exact.setdefault(bid, {})
        kept.pop(key, None)
        kept[key] = entry
        while len(kept) > EXACT_KEPT:
            del kept[next(iter(kept))]


def _int(v: Any) -> int:
    """A count out of a child's answer — 0 for anything that is no finite number."""
    return int(v) if isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v) else 0


def _exact_preview(c: dict, entry: dict, now: dict | None = None) -> dict:
    res = entry.get("count") if isinstance(entry.get("count"), dict) else {}
    s = res.get("sent") if isinstance(res.get("sent"), dict) else {}
    st = res.get("stats") if isinstance(res.get("stats"), dict) else {}
    rk = st.get("risk") if isinstance(st.get("risk"), dict) else {}
    lab = st.get("labels") if isinstance(st.get("labels"), dict) else {}
    bl = s.get("blanked") if isinstance(s.get("blanked"), dict) else {}
    tiers = s.get("by_tier") if isinstance(s.get("by_tier"), dict) else None
    left = {"policy": _int(bl.get("speculated")) + _int(bl.get("unstated")),
            "methods": sum(_int(v) for v in bl["methods"].values()) if isinstance(bl.get("methods"), dict) else 0,
            "risk": _int(bl.get("risk"))}
    sent: dict[str, Any] = {
        "rows": _int(s.get("rows")),
        "by_tier": {t: _int(tiers.get(t)) for t in TIERS} if tiers is not None else {t: None for t in TIERS},
        "menus": _int(s.get("menus")),
        "menus_with_outcomes": _int(s.get("menus_with_outcomes")), "best_qty_rows": _int(s.get("best_qty_rows")),
        "gains": _int(s.get("gains")), "deals_2q": _int(s.get("deals_2q")), "sales_rows": _int(s.get("sales_rows")),
        "blanked": {k: v for k, v in left.items() if v}}
    blk = _count_block(c, entry)
    late = None
    pr = res.get("projection") if isinstance(res.get("projection"), dict) else None
    if blk.get("horizon"):
        un = s.get("unsettled") if isinstance(s.get("unsettled"), dict) else None
        if un is None and blk.get("learned"):
            late = _unknown_part()
        elif un is None:
            return _none(WORDS["none_split_exact"], at=entry.get("at") or 0, blk=blk)
        else:
            late = _count_part(un, blk)
        if late["counted"] and un is not None:
            late["of_menus"] = _int(sent.get("menus")) + _int(late.get("menus"))
            sent = _with_part(sent, late)
            pu = pr.get("unsettled") if isinstance(pr, dict) and isinstance(pr.get("unsettled"), dict) else None
            if pu is not None:
                pr = {**pr, **{k: _int(pr.get(k)) + _int(pu.get(k)) for k in pu if k in pr}}
        late = {k: v for k, v in late.items() if not k.endswith("_all")}
        sent["unsettled"] = late
    projection = None
    if pr is not None:
        scale = _loose(pr.get("scale")) or 0.0
        more = max(0, int(math.floor(_int(pr.get("kept")) * scale)))
        if "projected" in pr:
            more = max(0, _int(pr.get("projected")))
        projection = {**copy.deepcopy(pr),
                      "built": {k: sent[k] for k in ("rows", "best_qty_rows", "menus_with_outcomes")},
                      "rows": sent["rows"] + more}
        sent = {**sent, "rows": sent["rows"] + more, "projected": more,
                "best_qty_rows": max(sent["best_qty_rows"], _int(pr.get("rows_one_qty"))),
                "menus_with_outcomes": max(sent["menus_with_outcomes"], _int(pr.get("menus_with_outcomes")))}
        if late is not None and not late["counted"]:
            late = _projected_part(late, pr)
            sent["unsettled"] = late
    fl = floors(sent, now)
    ok = all(f["ok"] is True for f in fl if f["hard"])
    on = c.get("policy") != "observed"
    rows, mwo = sent["rows"], sent["menus_with_outcomes"]
    if pr is not None:
        n = _int(pr.get("sample_rows"))
        said = WORDS["said_projected"].format(rows=f"{rows:,}", s=_plural(rows), menus=f"{mwo:,}", ms=_plural(mwo),
                                              n=f"{n:,}", ns=_plural(n))
    else:
        said = WORDS["said" if on else "said_off"].format(rows=f"{rows:,}", s=_plural(rows), menus=f"{mwo:,}",
                                                          ms=_plural(mwo))
    said += _said_part(late)
    warning = [] if ok else [WORDS["would_refuse"].format(n=f"{rows:,}", s=_plural(rows))]
    if on and rk.get("scores") in ("missing", "unreadable"):
        warning.append(WORDS["closed" if rk["scores"] == "missing" else "closed_unreadable"])
    note = ""
    setting = c.get("setting") if isinstance(c.get("setting"), dict) else {}
    if on and _int(rk.get("unscored")) and setting.get("match_min"):
        unst = _int(lab.get(p34.UNSTATED)) + _int(rk.get("unstated"))
        miss = max(0, _int(rk.get("unscored")) - unst)
        of = _int(lab.get("speculated")) + max(0, _int(bl.get("risk")) - _int(rk.get("unstated")))
        if miss and of:
            note = WORDS["unscored_note"].format(n=f"{miss:,}", of=f"{of:,}", s=_plural(of),
                                                 have="has" if miss == 1 else "have")
    out = {"source": "projected" if pr is not None else "exact", "at": entry.get("at") or 0, "stale": False,
           "window_note": "", "unscored_note": note, "sent": sent, "floors": fl, "ok": ok, "said": said,
           "warning": ". ".join(warning), **({"unsettled": blk} if blk.get("horizon") else {})}
    if projection is not None:
        out["projection"] = projection
    return out


def _count_block(c: dict, entry: dict) -> dict:
    blk = dict(c["blk"]) if isinstance(c.get("blk"), dict) else _block({})
    if blk.get("horizon") and blk.get("anchor") is None:
        tables = entry.get("tables") if isinstance(entry.get("tables"), dict) else {}
        for name in ("menus", "current_menu"):
            t = tables.get(name)
            if isinstance(t, list) and len(t) >= 2 and isinstance(t[1], (int, float)) and not isinstance(t[1], bool):
                blk["anchor"] = float(t[1]) / 1e9
                break
    return blk


def _projected_part(late: dict, pr: dict) -> dict:
    pu = pr.get("unsettled") if isinstance(pr, dict) and isinstance(pr.get("unsettled"), dict) else None
    if pu is None:
        return late
    more = max(0, _int(pu.get("projected")))
    built = {k: late.get(k) for k in ("rows", "best_qty_rows", "menus_with_outcomes")}
    return {**late, "rows": _int(late.get("rows")) + more, "projected": more,
            "best_qty_rows": max(0, _int(pu.get("rows_one_qty"))),
            "menus_with_outcomes": max(0, _int(pu.get("menus_with_outcomes")), _int(built.get("menus_with_outcomes"))),
            "built": built}


def _unknown_part() -> dict:
    out: dict[str, Any] = {k: None for k in SPLIT}
    out.update(by_tier=None, until=WORDS["unsettled_until"], past=False, counted=True)
    return out


def _count_part(un: dict, blk: dict) -> dict:
    out: dict[str, Any] = {k: _int(un.get(k)) for k in SPLIT}
    for k in _WHOLE:
        if isinstance(un.get(f"{k}_all"), int):
            out[f"{k}_all"] = un[f"{k}_all"]
    bt = un.get("by_tier")
    out["by_tier"] = {t: _int(bt.get(t)) for t in TIERS} if isinstance(bt, dict) else None
    out.update(_until_of(_oldest_mark(un.get("oldest_T"), blk)))
    out["counted"] = bool(blk.get("learned"))
    return out


def _count_child(b: dict, job: dict, deadline: float) -> dict:
    from . import profile, ram
    bid = str(b.get("id") or "")
    owner = None if b.get("status") in ("paused", "archived") else bid
    name = "risk-count" + ("" if owner else f"-{bid[-6:]}")
    kw: dict = {"urgent": True}
    if ram.estimate(ram.op_key(owner, "profile", name))["need"] is None:
        size = sum(int(x[2]) for x in _table_sigs(b["folder"]).values() if x)
        kw["min_need"] = max(ram.MIN_SIZE * 4, profile.MIN_PER_BYTE * size)
        kw["size"] = size
    minutes = max(1, int(float(CALIBRATION["check_timeout_s"]) // 60))
    if time.time() >= deadline:
        return {"error": "timeout", "message": WORDS["check.timeout"].format(minutes=minutes)}
    killed_at = 0
    res: dict = {}
    end: dict = {}
    for n in range(1, profile.RUNS + 1):
        try:
            op = ram.wait_for(business_id=owner, kind="profile", name=name, command="risk count",
                              max_wait=max(0.0, deadline - time.time()) + 60, deadline=deadline, **kw)
        except (ram.Stopped, ram.PastDeadline, ram.HostRefused) as e:
            if killed_at and not isinstance(e, ram.Stopped):
                return {"error": "memory", "message": WORDS["check.killed"]}
            return {"error": "stopped" if isinstance(e, ram.Stopped) else "memory",
                    "message": WORDS["check.memory"].format(why=str(e)[:300] or type(e).__name__)}
        res, stopped = {}, ""
        try:
            res = ram.run_process(op, [sys.executable, "-m", "bizbuilder.p34_child"], input_text=json.dumps(job),
                                  timeout=max(5.0, deadline - time.time()),
                                  cwd=str(pathlib.Path(__file__).resolve().parent.parent), stderr_apart=True,
                                  keep=None)
        except ram.Stopped as e:
            stopped = str(e) or "stopped"
        finally:
            end = ram.finish(op, res.get("code"), maxrss=res.get("maxrss", 0),
                             outcome="timeout" if res.get("timed_out") else None if res else "failed",
                             reason="" if res else "the count could not start")
        if stopped:
            return {"error": "stopped", "message": WORDS["check.memory"].format(why=stopped[:300])}
        more = profile._more(op, res, end) if n < profile.RUNS else None
        if not more:
            break
        killed_at, kw = int(op.cap), {"expect": more, "urgent": True}
    if res.get("timed_out"):
        return {"error": "timeout", "message": WORDS["check.timeout"].format(minutes=minutes)}
    if end.get("outcome") == "yielded":
        return {"error": "stopped", "message": WORDS["check.memory"].format(why=str(end.get("reason") or "")[:300])}
    lines = [ln for ln in (res.get("out") or "").splitlines() if ln.strip()]
    try:
        out = json.loads(lines[-1]) if lines else None
    except ValueError:
        out = None
    if isinstance(out, dict):
        return out
    if res.get("code") in (-9, 137):
        return {"error": "memory", "message": WORDS["check.killed"]}
    why = str(end.get("reason") or "") if end.get("outcome") in ram.STOPPED else \
        f"exit {res.get('code')}: {(res.get('err') or '').strip()[-200:]}".strip(": ")
    return {"error": "exit", "message": WORDS["check.exit"].format(why=why or "no answer")}


def _why(out: Any) -> str:
    """Why a child's run gave no count, in words (the child's own message; its kind for an error it did not expect)."""
    if not isinstance(out, dict):
        return WORDS["check.exit"].format(why="no answer")
    text = str(out.get("message") or out.get("error") or "no answer").strip()
    if out.get("error") == "other" and out.get("kind"):
        text = f"{out['kind']}: {text}"
    return text[:400]


def _on_menus(out: dict, sigs: dict) -> bool:
    tables = out.get("tables")
    return isinstance(tables, dict) and tables.get("menus") == sigs.get("menus")


def _check_count(job: dict) -> tuple[list | None, list | None, str]:
    from . import p34_build
    b, bid = job["b"], job["bid"]
    folder = str(b["folder"])
    cands, smp, ms = job["cands"], job["sample"], job["measured"]
    deadline = time.time() + float(CALIBRATION["check_timeout_s"])
    blank = p34.blank_of(b)
    per = max(1, int(p34_build.COUNT_SETTINGS_MAX))
    base = {"op": "count", "folder": folder, "measured": list(ms or []), "qty_top": sys.maxsize,
            **({"label_blank": blank} if blank else {})}
    try:
        mt = p34.request_market_type(b)
    except Exception:
        mt = {}
    if mt:
        base["market_type"] = mt
    sample = {"sample": {"file": smp["file"], "drawn": smp["drawn"]}} if smp else {}
    got: dict[str, dict] = {}
    sigs: dict = {}
    for _attempt in range(CHECK_RETRIES + 1):
        got, changed = {}, False
        sigs = _table_sigs(folder)
        base["window"] = p34.resolve_window(folder, p34.window_of(b), p34.horizon_of(b))
        todo: dict[str, dict] = {}
        for c in cands:
            if c["cand"] in got or c["cand"] in todo:
                continue
            hit = _cache_get(bid, _key(c["cand"], sigs, smp))
            if hit is not None:
                got[c["cand"]] = hit
            else:
                todo[c["cand"]] = c
        for policy in ("all", "observed"):
            group = [c for c in todo.values() if c["policy"] == policy]
            for k in range(0, len(group), per):
                chunk = group[k:k + per]
                out = _count_child(b, {**base, **sample, "label_policy": policy,
                                       "settings": [c["setting"] for c in chunk]}, deadline)
                if isinstance(out, dict) and out.get("error") == "deferred":
                    changed = True
                    break
                results = out.get("results") if isinstance(out, dict) and out.get("ok") else None
                if not isinstance(results, list) or len(results) != len(chunk):
                    return None, None, _why(out)
                if not _on_menus(out, sigs):
                    changed = True
                    break
                at = time.time()
                tables = out["tables"]
                for c, res in zip(chunk, results):
                    entry = {"at": at, "cand": c["cand"], "tables": tables, "count": res}
                    _cache_put(bid, _key(c["cand"], tables, smp), entry)
                    got[c["cand"]] = entry
            if changed:
                break
        if not changed:
            break
    if any(c["cand"] not in got for c in cands):
        return None, None, WORDS["check.changed"]
    now_c = _candidate(b, _levers(b), ms)
    now_e = got.get(now_c["cand"]) or _cache_get(bid, _key(now_c["cand"], sigs))
    if now_e is None and any(not _int(((e.get("count") or {}).get("sent") or {}).get("deals_2q"))
                             for e in got.values()):
        out = _count_child(b, {**base, "label_policy": now_c["policy"], "settings": [now_c["setting"]]}, deadline)
        if isinstance(out, dict) and out.get("ok") and isinstance(out.get("results"), list) and out["results"] \
                and _on_menus(out, sigs):
            tables = out["tables"]
            now_e = {"at": time.time(), "cand": now_c["cand"], "tables": tables, "count": out["results"][0]}
            _cache_put(bid, _key(now_c["cand"], tables), now_e)
    now = ((now_e or {}).get("count") or {}).get("sent")
    return ([_exact_preview(c, got[c["cand"]], now) for c in cands],
            [got[c["cand"]].get("tables") for c in cands], "")


def _check_mark(job: dict, previews: list | None, tables: list | None, error: str) -> bool:
    """`_check_end`'s part under `_checks_guard` (the caller holds it): the job's end written — False when it had ended already (it keeps its end)."""
    if job["status"] != "checking":
        return False
    if previews is not None:
        job.update(status="done", previews=previews, tables=tables or [], error="")
    else:
        said = WORDS["check.failed"].format(why=error or "no answer")
        job.update(status="failed", error=error or "no answer", tables=[],
                   previews=[_none(said, warning=WORDS["not_counted"]) for _ in job["cands"]])
    job["done_at"] = time.time()
    return True


def _check_end(job: dict, previews: list | None, tables: list | None, error: str) -> None:
    with _checks_guard:
        _check_mark(job, previews, tables, error)
    job["event"].set()


def _check_go(job: dict) -> None:
    try:
        with _check_lock:
            previews, tables, why = _check_count(job)
        _check_end(job, previews, tables, why)
    except Exception as e:
        _check_end(job, None, None, f"{type(e).__name__}: {e}"[:300])
    finally:
        job["event"].set()
        try:
            from . import events
            events.state(job["bid"], "risk")
        except Exception:
            pass


def _check_next() -> dict | None:
    with _checks_guard:
        while _queue:
            job = _queue.pop(0)
            if job["status"] == "checking":
                job["phase"] = "running"
                return job
        _work["alive"] = False
        return None


def _check_work() -> None:
    """THE counting thread: one job after another, oldest first, until none waits."""
    while True:
        job = _check_next()
        if job is None:
            return
        try:
            threading.current_thread().name = f"risk-check-{job['bid']}"
        except Exception:
            pass
        _check_go(job)


def _check_view(job: dict) -> dict:
    """A job as its callers read it (a copy)."""
    status = job["status"]
    words = (WORDS["check.done"] if status == "done" else
             WORDS["check.failed"].format(why=job["error"]) if status == "failed" else
             WORDS["check.queued" if job.get("phase") == "queued" else "check.checking"])
    return {"id": job["id"], "status": status, "key": job["key"], "purpose": job["purpose"], "at": job["at"],
            "done_at": job["done_at"], "words": words, "error": job["error"] if status == "failed" else "",
            "levers": [copy.deepcopy(c["levers"]) for c in job["cands"]],
            "previews": copy.deepcopy(job["previews"]) if status != "checking" else []}


def check_start(b: dict, options: list[dict], *, purpose: str, sample: dict | None = None) -> dict:
    b = b if isinstance(b, dict) else {}
    bid, folder = b.get("id"), b.get("folder")
    if not bid or not folder:
        raise Invalid("a business with a folder")
    b = {k: b.get(k) for k in ("id", "folder", "status", "fit_data", "label_policy", "label_blank", "label_risk",
                               "meta", "params")}
    ms = measured_methods(b)
    cands = _candidates(b, options, ms)
    smp = _sample_of(b, sample)
    sigs = _table_sigs(folder)
    keys = [_key(c["cand"], sigs, smp) for c in cands]
    jkey = _sha(keys)
    now = time.time()
    ttl = float(CALIBRATION["exact_cache_s"])
    hits = [_cache_get(bid, k, now) for k in keys]
    job = {"id": db.new_id("chk"), "bid": bid, "key": jkey, "purpose": str(purpose or "")[:40], "status": "checking",
           "phase": "queued", "at": now, "done_at": None, "error": "", "b": b, "cands": cands, "sample": smp,
           "measured": ms, "previews": [], "tables": [], "event": threading.Event()}
    done = all(h is not None for h in hits)
    dropped, start = [], False
    with _checks_guard:
        jobs = _checks.setdefault(bid, {})
        for j in reversed(list(jobs.values())):
            if j["key"] == jkey and (j["status"] == "checking" or (
                    j["status"] == "done" and now - float(j["done_at"] or 0) <= ttl)):
                return {"id": j["id"], "status": j["status"], "key": jkey}
        while len(jobs) >= CHECKS_KEPT:
            old = next((j for j in jobs.values() if j["status"] != "checking"), None) \
                or next((j for j in jobs.values() if j.get("phase") == "queued" and j["purpose"] in PAGE_PURPOSES),
                        None)
            if old is None:
                break
            del jobs[old["id"]]
            if _check_mark(old, None, None, WORDS["check.superseded"]):
                if old in _queue:
                    _queue.remove(old)
                dropped.append(old)
        jobs[job["id"]] = job
        if not done:
            _queue.append(job)
            start = not _work["alive"]
            _work["alive"] = True
    for old in dropped:
        old["event"].set()
    if done:
        now_c = _candidate(b, _levers(b), ms)
        now_e = _cache_get(bid, _key(now_c["cand"], sigs), now)
        _check_end(job, [_exact_preview(c, h, ((now_e or {}).get("count") or {}).get("sent"))
                         for c, h in zip(cands, hits)], [h.get("tables") for h in hits], "")
        return {"id": job["id"], "status": job["status"], "key": jkey}
    if start:
        try:
            threading.Thread(target=_check_work, daemon=True, name=f"risk-check-{bid}").start()
        except Exception as e:
            with _checks_guard:
                _work["alive"] = False
                stranded = list(_queue)
                _queue.clear()
            for j in stranded:
                _check_end(j, None, None, WORDS["check.start"].format(why=f"{type(e).__name__}: {e}"[:200]))
    return {"id": job["id"], "status": job["status"], "key": jkey}


def check_get(bid: str, check_id: str) -> dict | None:
    with _checks_guard:
        job = (_checks.get(str(bid)) or {}).get(str(check_id))
        return _check_view(job) if job is not None else None


def check_wait(bid: str, check_id: str, timeout_s: float) -> dict:
    with _checks_guard:
        job = (_checks.get(str(bid)) or {}).get(str(check_id))
    if job is None:
        return {"id": str(check_id), "status": "failed", "key": "", "purpose": "", "at": 0, "done_at": None,
                "words": WORDS["check.failed"].format(why=WORDS["check.unknown"]), "error": WORDS["check.unknown"],
                "levers": [], "previews": []}
    try:
        wait = max(0.0, float(timeout_s or 0))
    except (TypeError, ValueError):
        wait = 0.0
    job["event"].wait(wait)
    with _checks_guard:
        return _check_view(job)


def checked(b: dict, levers: dict | None, check: str | None = None) -> dict | None:
    """A DONE exact count of exactly this candidate, as a preview (`_exact_preview`) — else None."""
    try:
        return _checked(b, levers, check)
    except Exception:
        return None


def _checked(b: dict, levers: dict | None, check: str | None) -> dict | None:
    b = b if isinstance(b, dict) else {}
    bid, folder = b.get("id"), b.get("folder")
    if not bid or not folder:
        return None
    now = time.time()
    ttl = float(CALIBRATION["exact_cache_s"])
    with _checks_guard:
        job = (_checks.get(bid) or {}).get(str(check)) if check else None
        if job is not None and not (job["status"] == "done" and now - float(job["done_at"] or 0) <= ttl):
            job = None
        if job is None and not _exact.get(bid):
            return None
        held = list(zip(job["cands"], job["previews"], job["tables"])) if job is not None else []
    lv = norm_levers(levers)[0] if levers is not None else _levers(b)
    ms = measured_methods(b)
    c = _candidate(b, lv, ms)
    sigs = _table_sigs(folder)
    for jc, pv, tables in held:
        if jc["cand"] == c["cand"]:
            return {**copy.deepcopy(pv), "stale": tables != sigs}
    entry = _cache_get(bid, _key(c["cand"], sigs), now)
    if entry is None:
        return None
    now_c = c if levers is None else _candidate(b, _levers(b), ms)
    now_e = entry if now_c["cand"] == c["cand"] else _cache_get(bid, _key(now_c["cand"], sigs), now)
    pv = _exact_preview(c, entry, ((now_e or {}).get("count") or {}).get("sent"))
    return None if pv.get("source") == "none" else pv



db.ensure_column("businesses", "risk_brief", "TEXT NOT NULL DEFAULT ''")
db.register_schema("""
CREATE TABLE IF NOT EXISTS risk_versions (
  id INTEGER PRIMARY KEY AUTOINCREMENT, business_id TEXT NOT NULL, seq INTEGER NOT NULL,
  levers TEXT NOT NULL, assessed INTEGER NOT NULL DEFAULT 0,
  source TEXT NOT NULL,
  by TEXT NOT NULL DEFAULT '', why TEXT NOT NULL DEFAULT '', cause TEXT NOT NULL DEFAULT 'manual',
  run_id TEXT, change_id INTEGER, proposal_id INTEGER, created_at REAL NOT NULL);
CREATE INDEX IF NOT EXISTS risk_versions_business ON risk_versions(business_id, id);
CREATE TABLE IF NOT EXISTS risk_journal (
  id INTEGER PRIMARY KEY AUTOINCREMENT, business_id TEXT NOT NULL, at REAL NOT NULL,
  version_id INTEGER, prev_version_id INTEGER, who_kind TEXT NOT NULL, who TEXT NOT NULL DEFAULT '',
  lever TEXT NOT NULL, frm TEXT NOT NULL DEFAULT '', dst TEXT NOT NULL DEFAULT '',
  direction TEXT NOT NULL,
  cause TEXT NOT NULL,
  evidence TEXT NOT NULL DEFAULT '', cost TEXT NOT NULL DEFAULT 'none',
  preview TEXT NOT NULL DEFAULT '{}', validate TEXT NOT NULL DEFAULT '{}',
  followed TEXT NOT NULL DEFAULT '{}',
  verdict TEXT NOT NULL DEFAULT '', verdict_at REAL, undo_of INTEGER, hold_first INTEGER NOT NULL DEFAULT 0);
CREATE INDEX IF NOT EXISTS risk_journal_business ON risk_journal(business_id, id);
CREATE TABLE IF NOT EXISTS risk_proposals (
  id INTEGER PRIMARY KEY AUTOINCREMENT, business_id TEXT NOT NULL, run_id TEXT,
  kind TEXT NOT NULL DEFAULT 'setup',
  ref TEXT NOT NULL DEFAULT '', doc TEXT NOT NULL,
  checks TEXT NOT NULL DEFAULT '{}',
  status TEXT NOT NULL,
  task_id INTEGER, answer TEXT NOT NULL DEFAULT '', created_at REAL NOT NULL, decided_at REAL);
CREATE INDEX IF NOT EXISTS risk_proposals_task ON risk_proposals(task_id);
""")
TABLES = ("risk_versions", "risk_journal", "risk_proposals")


def _register_tables() -> None:
    """The record's tables go with their business (businesses.delete, an undone clone)."""
    from . import workflow_schema
    for t in TABLES:
        if t not in workflow_schema.BUSINESS_TABLES:
            workflow_schema.BUSINESS_TABLES = (*workflow_schema.BUSINESS_TABLES, t)


_register_tables()

CATEGORY = "risk"
SIGNAL = "risk"
SOURCES = ("member", "agent", "robot", "app")
PROPOSAL_KINDS = ("setup", "ladder", "undo", "transition", "buy")
ACTIONS = ("apply", "keep", "undo", "investigate", "buy", "regroup", "regroup_undo")
KIND_PART = {"setup": "risk_step", "ladder": "risk_ladder", "undo": "risk_ladder", "transition": "risk_transitions",
             "buy": "risk_reference"}
PART_NAMES = ("risk_step", "risk_size", "risk_ladder", "risk_transitions", "risk_reference", "risk_backfill")
RECOMMENDED = " (recommended)"
PROPOSAL_STUCK_S = 3600
TICK_EVERY_S = 60
ANSWER_TRIES = 2
_tl = threading.local()
_answers: dict[str, threading.Thread] = {}
_ticked: dict[str, float] = {}

WORDS.update({
    "archived": "This business is archived. Wake it before you change its risk strategy.",
    "conflict": "The risk strategy changed meanwhile. Look at it again, then make your change.",
    "base": "base: the number of the version your change was made on (`seq` of the view)",
    "body": "a JSON object {levers, base}",
    "agent_looser": ("An agent may only make the risk strategy more careful. Loosening it is the member's decision: "
                     "tell them what you would change and why."),
    "agent_mode": "Who decides, and the limits of what the app may do alone, are the member's. Tell them, never set it.",
    "auto_later": "mode: “the app decides” is not available yet. Choose “ask me” or “low risk”.",
    "robot_mode": "who decides, and the limits, are the member's alone: never changed by a robot or the app",
    "auto_needs": ("mode: “the app decides” needs your limits and your consent. Set them in its dialog on the Risk "
                   "tab."),
    "member_lever": "the member set {lever} themselves: a looser value needs their answer",
    "outside_limits": "a looser {lever} is outside what the member allows the app: it needs their answer",
    "sweep_ladder": ("{words}: this menu is fitted before any menu closes without a fit — `hcb menu ready`, "
                     "then `hcb done`. The lower model confidence is the risk strategy's next step "
                     "after that fit (the app takes it, or asks the member): never set it yourself. The labels' "
                     "average (share of gains, median, aggregate) is never a reason to skip a fit: P34 picks the few "
                     "deals that pay"),
    "ask_first": "a looser setting needs the member's answer first: it is offered to them as a question",
    "low_never": "the member chose low risk: a looser setting is never applied and never offered",
    "unchanged": "Nothing changed. The risk strategy already says so.",
    "stored": "Saved. {what}.",
    "stored_none": "Saved.",
    "stored_evidence": "It applies from the next fit on.",
    "refused_floor": "Not saved. {why}.",
    "refused_validate": "Not saved. P34 refused a test request built with this setting: {why}",
    "validate_notice": ("“{name}”: P34 refused a test request built with the risk settings you saved ({why}). The "
                        "settings stand. Loosen them on the Risk tab, or the next fit is refused the same way."),
    "agent_notice": "{Who} made the risk strategy of “{name}” more careful: {what}.",
    "app_notice": "“{name}”: {who} changed the risk strategy: {what}.",
    "measure_started": "Measuring. The outcomes are being counted.",
    "measure_later": "Not started now: another count is running. It is measured with the next data profile.",
    "not_yours": "this command is not for this run",
    "never_again": "Never propose a step that failed the same way.",
    "undo_gone": "journal_id: there is no such change to undo",
    "undo_moved": "This setting was changed again since. Undo the newest change instead.",
    "undo_blank": "The methods left blank are changed on the Data tab, not here.",
    "removed_lever": ("no longer a lever: the least evidence strength chose history rows by their outcome (P34 forbids "
                      "an outcome-selective cut). Every reconstructed outcome is sent whatever its verdict"),
    "undo_removed": "This setting was removed: it chose history rows by their outcome. There is nothing to undo.",
    "strength_removed": "The least evidence strength was removed: it chose history rows by their outcome.",
    "bands_removed": "The strength ranges left out were removed: they chose history rows by their outcome.",
    "answer_removed": ("“{name}”: nothing was changed. The least evidence strength was removed: it chose history rows "
                       "by their outcome."),
    "event_removed": "risk strategy version {seq}: {what} — removed by the app (it chose history rows by their outcome)",
    "review_removed": "the risk strategy still named a lever that chose history rows by their outcome",
    "limit_removed": "The limit you gave the app for it went with it.",
    "question_removed": ("Withdrawn by the app: the evidence strength is no longer a setting — it chose history rows "
                         "by their outcome, which P34 forbids. Nothing was changed."),
    "questions_notice": ("“{name}”: question {tids} about the risk strategy is withdrawn — the evidence strength is no "
                         "longer a setting: it chose history rows by their outcome. Nothing was changed."),
    "review_question_removed": "risk question #{tid} offered a lever that chose history rows by their outcome",
    "undone": "Undone. {what}.",
    "question_agent": ("“{name}”: the question about the risk strategy is yours to answer. {Who}'s answer was not "
                       "used, and the question is open again."),
    "question_unclear": ("“{name}”: your answer “{answer}” names none of the choices. Nothing was changed, and the "
                         "question is open again."),
    "question_no_proposal": "risk question #{tid} has no proposal on record: its answer “{answer}” was not acted on",
    "answer_applied": "“{name}”: {what}",
    "answer_kept": "“{name}”: kept as it is. Nothing was changed.",
    "answer_failed": "“{name}”: your answer could not be applied: {why}",
    "copied": "copied with the business",
    "event_stored": "risk strategy version {seq} — {what} (by {who}; {cause})",
    "event_refused": "a change of the risk strategy by {who} was not stored: {why}",
    "review_projection": "the stored risk setting did not match the newest version of the risk strategy",
    "review_orphan": "a stored risk setting has no version of the risk strategy behind it",
    "review_question": "risk question #{tid} was open although its proposal is decided or gone",
    "review_auto": "the mode “the app decides” was set without the member's limits",
    "review_closed": "the risk settings need the reconstruction scores, and the score table is missing",
    "review_unscored": "{share} of the reconstructed outcomes have no score while a minimum is in force",
    "review_leak": "evidence columns sit in a table P34 is sent: {cols}",
    "review_stuck": "a proposal about the risk strategy was still being counted after an hour",
    "closed_notice": ("“{name}”: the risk settings need the reconstruction scores, and the score table "
                      "(data/label_scores) is missing. Until it is written again, no reconstructed outcome is sent "
                      "to P34."),
    "auto_notice": ("“{name}”: “the app decides” was set without your limits, so the risk strategy is back to "
                    "“ask me”."),
    "note_closed": "Closed by the app: the change it offered is decided or no longer on record.",
    "put_away": "Put away without an answer: nothing was changed.",
    "ref_not_installed": "refs: “{set}” is not a reference set this business holds",
    "review_tighter": ("the stored risk setting is more careful than the newest version of the risk strategy says; "
                       "it was left as it is"),
    "review_brief": "the Risk tab counted a question about the strategy that is not the open one",
    "review_put_away": "the question of risk proposal {pid} was put away, and the proposal still waited for an answer",
    "review_unapplied": "the member's answer to risk question #{tid} was taken and never applied",
    "answer_gone": "the question or the choice it named is no longer on record",
})
WORDS_UI.update({"line.size_later": " (stored only: nothing sizes orders by it yet)"})

WORDS_UI.update({
    "title": "Risk",
    "not_assessed": ("Your robot has not assessed the risk strategy yet. These are the defaults: every outcome is "
                     "sent, and P34 decides the order sizes."),
    "strategy.title": "Who decides",
    "evidence.title": "What P34 learns from",
    "confidence.title": "How sure it must be",
    "size.title": "How much is bought",
    "next.title": "Next steps",
    "expected.title": "What the robot expects (the app decides each step when its time comes)",
    "journal.title": "What was tried",
    "mode.auto": "The app decides",
    "mode.auto.sub": "The app loosens and tightens by itself, inside the limits you set.",
    "mode.ask": "Ask me",
    "mode.ask.sub": "The app proposes each change and waits for your answer.",
    "mode.low": "Low risk",
    "mode.low.sub": "Nothing is ever loosened. The app only makes it more careful.",
    "mode.auto.why": "Not available yet.",
    "tier.realised": "Recorded sales",
    "tier.measured": "Reconstructed by a measured rule",
    "tier.assumed": "Reconstructed by an assumed rule",
    "tier.reference": "Reference history",
    "tier.text": "{rows} outcome{s}",
    "measure": "Measure",
    "measure.tip": "Count the outcomes again now, in the background.",
    "exact": "Count exactly",
    "exact.tip": "Read the whole history and count exactly what P34 would be sent. This can take a minute.",
    "undo": "Undo",
    "undo.tip": "Put this setting back to what it was before.",
    "undo.confirm.title": "Undo this change?",
    "undo.confirm.text": "{lever} goes back from {now} to {was}.",
    "undo.confirm.ok": "Undo",
    "set.default": "the default",
    "set.by": "set by {who} · {when}",
    "who.member": "you",
    "who.agent": "your agent",
    "who.robot": "your robot",
    "who.app": "the app",
    "who.copied": "the copy",
    "who.default": "nobody",
    "lever.mode": "who decides",
    "lever.assessment": "assessment",
    "lever.confidence": "model confidence",
    "lever.recon.on": "reconstructed outcomes",
    "lever.recon.signals": "evidence used",
    "lever.recon.min": "least evidence strength",
    "lever.recon.bands_off": "strength ranges left out",
    "lever.recon.blank": "methods left blank",
    "lever.match.min": "least item match",
    "lever.refs": "reference history {set}",
    "lever.size.rule": "order size",
    "lever.limits": "limits for the app",
    "value.none": "none",
    "value.on": "sent",
    "value.off": "not sent",
    "value.own": "P34's own",
    "value.used": "used",
    "value.unused": "not used",
    "value.size.p34": "P34's quantity",
    "value.size.min_lot": "the smallest lot",
    "value.size.times": "{n} × the smallest lot",
    "value.size.one_lot": " (one lot per line)",
    "value.limits.set": "set",
    "value.removed": "removed",
    "family.record": "Recorded sales",
    "family.events": "Sale signals",
    "family.vanished": "Listings that vanished",
    "family.comps": "Similar items' sales",
    "family.custom": "The robot's own method",
    "direction.looser": "looser",
    "direction.tighter": "more careful",
    "direction.other": "changed",
    "cost.none": "no new fit needed",
    "cost.reselect": "the next fit selects again, quickly",
    "cost.full_fit": "the next fit is a full one",
    "cost.rebuild": "the history is rebuilt first",
    "verdict.open": "being watched",
    "verdict.helped": "helped",
    "verdict.did_not_help": "did not help",
    "verdict.undone": "undone",
    "verdict.superseded": "changed again",
    "verdict.declined": "declined",
    "verdict.refused": "refused",
    "followed": "{menus} menu{ms} since, {empty} empty, {picks} pick{ps}",
    "followed.trades": "{settled} trade{ts} settled: {realised} made, {predicted} predicted",
    "journal_none": "Nothing was changed yet.",
    "blank.words": "left blank on the Data tab",
    "blank.none": "no method is left blank",
    "size.disabled": "Order sizes follow P34 for now. This control arrives with a later release.",
    "size.p34": "P34's quantity",
    "size.p34.sub": "Buy what P34 selects.",
    "size.min_lot": "The smallest lot",
    "size.min_lot.sub": "Buy one lot of each selected deal.",
    "size.times": "A few lots",
    "size.times.sub": "Buy a small multiple of the smallest lot.",
    "liquidity.unknown": "It is not known yet how fast this market buys what you sell.",
    "count_label": "question",
    "refs.on": "Use it",
    "refs.off": "Leave it out",
    "refs.on.tip": "Send P34 this reference history with your own.",
    "refs.off.tip": "Leave this reference history out of what P34 is sent.",
    "strategy.line": "Mode: {mode}. {levers}.",
    "line.confidence": "model confidence {v}",
    "line.recon_off": "no reconstructed outcome is sent",
    "line.match_min": "item match at least {v}",
    "line.signals": "evidence used: {v}",
    "line.blank": "methods left blank: {v}",
    "line.refs_off": "reference history left out: {v}",
    "line.size": "order size: {v}",
    "line.default": "every outcome is sent and P34 decides the order sizes",
    "may.ask": "You may propose a more careful setting (it is applied when P34 would still accept the history) or a "
               "looser one (the member is asked). The mode and the limits are the member's.",
    "may.low": "The member chose low risk: propose only more careful settings. A looser one is never applied and "
               "never offered.",
    "may.auto": "The app decides inside the member's limits: propose what the evidence supports; outside the limits "
                "the member is asked.",
    "cost.model": "A change here needs no new history: {cost}.",
    "cost.evidence": "A change here changes what P34 is sent: the next fit is a full one.",
    "question.open": "A question about the risk strategy waits for your answer.",
    "apply": "Apply it",
    "discard": "Put it back",
    "hold": "Your robot is rebuilding the outcomes for the new risk strategy. The next fit waits for it.",
    "proposal.open": "Open the question",
    "proposal.body": "What each answer changes",
    "section.error": "This part could not be shown. Try again in a moment.",
    "err.size_n": "“{rule}” needs how many: type a number above 1 in the box beside it.",
    "err.size_n_only": "How many lots is only for “{rule}”.",
    "err.fill": "Fill in: {labels}.",
    "err.limit.range": "{label}: type a number from {lo} to {hi}.",
    "err.limit.above": "{label}: type a number above 1, or leave it empty.",
    "err.limit.budget": "{label}: type a number 0 or above, or leave it empty.",
    "err.limit.times": "“{rule}” needs how many: fill in “{label}” with a number above 1.",
    "journal.more": "Show older changes",
    "confirm.title": "Store it anyway?",
    "moved": "Your change was not stored: the setting moved while it was counted. Look at it again.",
    "assess": "Assess now",
    "assess.tip": "Your robot looks at how this business learns what its deals earned, and proposes a risk strategy.",
    "busy.open": "Open the run",
})
WORDS["guest"] = "The risk strategy is its owner's to change. You can read it here."
WORDS_UI.update({
    "limits.change": "Change the limits",
    "liquidity.known": "How fast this market buys what you sell: {v}.",
    "depth.acts": ("No order holds more than {share} of what is expected to sell: about {n} unit{s} of one item "
                   "in this history."),
    "depth.waits": ("The history says about {n} unit{s} of one item sell. Orders are capped by it once you choose an "
                    "order size here."),
    "size.one_lot": ("One lot per line: P34's quantity is one lot, and “a few lots” buys that many lots of each "
                     "selected deal. The profit of the extra lots is an estimate."),
    "size.one_lot.later": ("One lot per line is stored. Orders above P34's quantity are not placed yet, so every "
                           "order stays at P34's quantity or below."),
})

WORDS_UI.update({
    "lever.grouping": "grouping of items",
    "value.rule": "rule id {id}",
    "value.rule.none": "no rule",
    "identity.none": "How the items are grouped into lines is not recorded yet.",
    "identity.single_unit": "Every item is its own line: one unit to buy",
    "identity.product_id": "Items are grouped by an exact product ID ({level})",
    "identity.features": "Items are grouped by similar features (the recorded formula, limit {limit})",
    "identity.embedding": ("Items are grouped by similar descriptions (a cosine distance of at most {limit} from the "
                           "line's first item)"),
    "identity.other": "Items are grouped by the rule on the Instrument tab",
    "identity.within": ", only within the same {cols}",
    "identity.spread.score": ("Items in one line differ by {mean} of the allowed difference on average; in 9 of 10 "
                              "lines by at most {p90}."),
    "identity.spread.distance": ("Items in one line lie at a cosine distance of {mean} from the line's first item on "
                                 "average; 9 of 10 items at most {p90} (the limit is {limit})."),
    "identity.spread.cost": "The dearest item of a line costs up to {x}× the cheapest in 9 of 10 lines.",
    "identity.single": "{share} of lines can only be bought as one unit",
    "identity.sample": "{rows} outcome rows come from {events} separate sales",
    "identity.gap.unassigned_sales": "{n} sale{s} ({share}) matched no line and count for nothing",
    "identity.gap.ungroupable": "{n} item{s} ({share}) have no id or fit no line: each is its own line",
    "identity.gap.venues.some_venues": "Not every venue can tell which item a line is: {note}",
    "identity.gap.venues.no": "The venues cannot tell which item a line is: {note}",
    "identity.gap.own_unplaced": "{n} of your own outcomes ({share}) have no placed line on record",
    "identity.gap.own_unconfirmed": ("{n} of your placed lines ({share}) name the items the app planned, not "
                                     "confirmed by the venue"),
    "identity.gap.cost_spread": ("In one line the dearest item costs up to {x} times the cheapest: the cheap options "
                                 "of such a line are judged by the dear items' sales"),
    "identity.own_some": "Your own orders are kept; {n} of {total} placed lines are confirmed item by item.",
    "identity.low_due": ("The grouping is due to be relaxed, and nothing is done about it in this mode: it is "
                         "proposed in your robot's investigation, where you decide."),
    "identity.gap.not_applied": ("The {table} table was built with another grouping rule than the one on the "
                                 "Instrument tab"),
    "identity.gap.options_capped": "A line offers at most {n} options: larger orders are left out",
    "identity.gap.saturated": "{share} of the lines that sold and offer several units sold out their largest option",
    "identity.gap.new_lines": "{n} line{s} of the current menu ({share}) have no history",
    "identity.relaxed": "The grouping was changed {n} time{s} on this history",
    "identity.match_note": "Raising “{name}” above {x} leaves out the outcomes of grouped lines.",
    "identity.own": "Your own orders are matched exactly — the placed items are known.",
    "identity.link": "Change it on the Instrument tab",
    "identity.warn.unsupported": "Line items: {why}.",
    "identity.warn.required": ("How the items are grouped into lines is not recorded yet. Set it on the Instrument "
                               "tab."),
    "identity.agent_looser": ("An agent may only make the grouping of items more exact. Grouping them more loosely is "
                              "the member's decision: tell them what you would change and why."),
    "identity.robot_looser": ("a looser grouping of the items needs the member's answer first: propose it (the "
                              "no-trade investigation's direction `regroup`), never record it yourself"),
    "identity.low_never": "the member chose low risk: a looser grouping of the items is never recorded for them",
})

WORDS_UI.update({
    "value.own.at": "{v} · P34's own",
    "value.meta.at": "{v} · the investigation's answer, until {until}",
    "value.meta.reset": "The investigation's answer",
    "confidence.neutral": "no correction",
    "confidence.active": "Active for new fits {v}",
    "confidence.invalid": "Invalid confidence · fits blocked",
    "confidence.last": "Last fit sent {v}",
    "confidence.hint": "+0.1: fewer, surer picks · 0: no correction · −0.1: more picks, less sure",
    "hist.y": "Outcomes",
    "hist.x.match": "Match",
    "size.now": "Now: {v}, set by {who}",
    "size.now.plain": "Now: {v}",
})

HELP.update({
    "mode": {"title": "Who decides", "what": "Who may change these settings: you, or the app inside limits you set.",
             "lower": "", "higher": "", "auto": "", "example": ""},
    "mode.auto": {"title": "The app decides", "what": "The app changes the settings by itself when the evidence "
                  "supports it, never past the limits you set.", "lower": "", "higher": "",
                  "auto": "You are told about every change and can undo it.", "example": ""},
    "mode.ask": {"title": "Ask me", "what": "The app proposes a change as a question. Nothing loosens until you "
                 "answer.", "lower": "", "higher": "", "auto": "", "example": ""},
    "mode.low": {"title": "Low risk", "what": "Nothing is ever loosened. The app only makes the settings more "
                 "careful, and tells you.", "lower": "", "higher": "", "auto": "", "example": ""},
    "tiers": {"title": "What P34 learns from", "what": "Each outcome P34 is sent is a recorded sale, a reconstruction, "
              "or bought reference history. A reconstruction follows a rule your robot stated: measured, when your "
              "own trades or a calibrated venue measured it; else assumed. Every reconstructed outcome is sent "
              "whatever it says: none is left out for being a sale or not.", "lower": "", "higher": "", "auto": "",
              "example": "Now: {realised} recorded, {measured} by a measured rule, {assumed} by an assumed rule. "
                         "{rows} in all, on {menus} menus."},
    "floor.rows_one_qty": {"title": "Outcomes at one quantity", "what": "P34 needs enough outcomes that share one "
                           "quantity. Below this it refuses the history.", "lower": "", "higher": "", "auto": "",
                           "example": "Now: {best} outcomes share the best quantity."},
    "floor.menus": {"title": "Menus in the history", "what": "P34 needs a few menus to learn from. Below this it "
                    "refuses the history.", "lower": "", "higher": "", "auto": "",
                    "example": "Now: {menus_all} menus."},
    "floor.menus_with_outcomes": {"title": "Menus with an outcome", "what": "P34's deeper analysis wants outcomes "
                                  "on enough menus. Below this it still fits, less deeply.", "lower": "",
                                  "higher": "", "auto": "", "example": "Now: {menus} menus have an outcome."},
    "floor.deals_2q": {"title": "Deals seen at two quantities", "what": "P34 learns how quantity matters from "
                       "deals with outcomes at two quantities or more.", "lower": "", "higher": "", "auto": "",
                       "example": ""},
    "confidence": {"title": "Model confidence", "what": "How sure P34 must be before it picks a deal.",
                   "lower": "Lower: more deals are picked, on weaker predictions.",
                   "higher": "Higher: fewer deals are picked, only the surest.",
                   "auto": "Empty means P34 uses its own value.", "example": ""},
    "recon.on": {"title": "Reconstructed outcomes", "what": "Outcomes your robot worked out from signals, not "
                 "recorded sales. Switch them off to send P34 recorded outcomes only.", "lower": "", "higher": "",
                 "auto": "", "example": "Now P34 would be sent {rows} outcomes on {menus} menus."},
    "recon.signals": {"title": "Evidence used", "what": "The kinds of signal a reconstructed outcome may rest on. "
                      "A kind left out leaves out every outcome built from it, whatever they say.", "lower": "",
                      "higher": "", "auto": "", "example": "Now P34 would be sent {rows} outcomes on {menus} menus."},
    "signal.record": {"title": "Recorded sales", "what": "The sale itself was recorded, for example by the venue.",
                      "lower": "", "higher": "", "auto": "", "example": ""},
    "signal.events": {"title": "Sale signals", "what": "Signals that usually mean a sale: a stock step, a sold "
                      "counter, a rank drop.", "lower": "", "higher": "", "auto": "", "example": ""},
    "signal.vanished": {"title": "Listings that vanished", "what": "A disappearance can signal demand at the last price, "
                        "even for the original offer. A simulated resale uses the ask in effect then.", "lower": "",
                        "higher": "", "auto": "", "example": ""},
    "signal.comps": {"title": "Similar items' sales", "what": "The outcome is taken from sales of similar items.",
                     "lower": "", "higher": "", "auto": "", "example": ""},
    "signal.custom": {"title": "The robot's own method", "what": "A method your robot built for this market. You "
                      "admit it before its outcomes are sent.", "lower": "", "higher": "", "auto": "",
                      "example": ""},
    "match": {"title": "Least item match", "what": "How closely the item that sold must match the item offered.",
              "lower": "Lower: looser matches count, such as similar items.",
              "higher": "Higher: only the same listing or product counts.", "auto": "", "example": ""},
    "refs": {"title": "Reference history", "what": "History bought from others in the same market. Switch a set "
             "off to leave it out whole.", "lower": "", "higher": "", "auto": "", "example": ""},
    "size.p34": {"title": "P34's quantity", "what": "Each order is the quantity P34 selected.", "lower": "",
                 "higher": "", "auto": "", "example": ""},
    "size.min_lot": {"title": "The smallest lot", "what": "Each order is one lot, whatever P34 selected. The most "
                     "careful size.", "lower": "", "higher": "", "auto": "", "example": ""},
    "size.times": {"title": "A few lots", "what": "Each order is a small multiple of one lot. It never goes above "
                   "what P34 selected, unless this business trades one lot per line.", "lower": "", "higher": "",
                   "auto": "", "example": ""},
    "budget": {"title": "Budget", "what": "The most one portfolio may cost. It is the same budget as on the "
               "Portfolios tab.", "lower": "", "higher": "", "auto": "", "example": ""},
    "liquidity": {"title": "How fast it sells", "what": "How quickly this market buys what you sell. Order sizes "
                  "are capped by it.", "lower": "", "higher": "", "auto": "", "example": ""},
    "next.recon_off": {"title": "Send recorded outcomes only", "what": "Once your own trades and recorded sales "
                       "are enough, reconstructions can be left out.", "lower": "", "higher": "", "auto": "",
                       "example": ""},
    "next.ref_off": {"title": "Leave a reference set out", "what": "Once your own history is enough, bought "
                     "history can be left out.", "lower": "", "higher": "", "auto": "", "example": ""},
    "next.contradicted": {"title": "Leave a method blank", "what": "Your own trades contradict a method's "
                          "outcomes, so they can be left out.", "lower": "", "higher": "", "auto": "",
                          "example": ""},
    "next.size_up": {"title": "Buy more per order", "what": "After enough settled trades the order size can go up "
                     "one step.", "lower": "", "higher": "", "auto": "", "example": ""},
    "option.apply": {"title": "Apply it", "what": "The setting changes as described. It applies from the next fit "
                     "on.", "lower": "", "higher": "", "auto": "", "example": ""},
    "option.keep": {"title": "Keep it", "what": "Nothing changes. The same step is not offered again the same "
                    "way.", "lower": "", "higher": "", "auto": "", "example": ""},
    "option.undo": {"title": "Undo it", "what": "The setting goes back to what it was before the change.",
                    "lower": "", "higher": "", "auto": "", "example": ""},
    "option.investigate": {"title": "Let the robot investigate", "what": "Your robot looks for why P34 found no "
                           "trade, and comes back with choices.", "lower": "", "higher": "", "auto": "",
                           "example": ""},
    "option.buy": {"title": "Buy the reference history", "what": "The set is bought and added to what P34 learns "
                   "from. You see the price first.", "lower": "", "higher": "", "auto": "", "example": ""},
    "option.regroup": {"title": "Group the items differently", "what": "Items that sell alike become one line with "
                       "several units to buy. The tables are rebuilt and fitted again. The first portfolio after "
                       "it waits for you.", "lower": "", "higher": "", "auto": "", "example": ""},
    "option.regroup_undo": {"title": "Go back to the grouping before", "what": "The tables are rebuilt with the "
                            "grouping that was in force before, and fitted again.", "lower": "", "higher": "",
                            "auto": "", "example": ""},
    "identity": {"title": "Line items", "what": "How single items of the venues become the lines P34 chooses "
                 "from, and how a sale is counted for a line. It is set on the Instrument tab.",
                 "lower": "", "higher": "", "auto": "", "example": ""},
    "direction.match": {"title": "Accept looser item matches", "what": "The least item match goes down one step, "
                        "so outcomes of similar items count too.", "lower": "", "higher": "", "auto": "",
                        "example": ""},
    "direction.reference": {"title": "Use reference history", "what": "History bought from others in this market "
                            "is added to what P34 learns from.", "lower": "", "higher": "", "auto": "",
                            "example": ""},
})
HELP_KEYS = ("title", "what", "lower", "higher", "auto", "example")


def _json(v: Any, default: Any = None) -> Any:
    if isinstance(v, (dict, list)):
        return v
    if not isinstance(v, str) or not v.strip():
        return default
    try:
        return json.loads(v)
    except (ValueError, RecursionError):
        return default


def _part(name: str) -> Any:
    """One of the optional modules of the later waves (PART_NAMES), None while it does not exist."""
    for m in parts():
        if m.__name__.rsplit(".", 1)[-1] == name:
            return m
    return None


_parts_cache: list | None = None


def parts() -> list:
    """The optional modules that exist — risk_step, risk_size, risk_ladder, risk_transitions, risk_reference — in that order (found once per process)."""
    global _parts_cache
    if _parts_cache is None:
        import importlib
        import importlib.util
        found = []
        for name in PART_NAMES:
            try:
                if importlib.util.find_spec(f"{__package__}.{name}") is not None:
                    found.append(importlib.import_module(f"{__package__}.{name}"))
            except Exception:
                continue
        _parts_cache = found
    return list(_parts_cache)



def current(bid: str) -> dict:
    r = db.q1("SELECT * FROM risk_versions WHERE business_id=? ORDER BY id DESC LIMIT 1", (str(bid),)) if bid else None
    if not r:
        return {"id": None, "business_id": bid, "seq": 0, "levers": copy.deepcopy(DEFAULT), "assessed": False,
                "source": "default", "by": "", "why": "", "cause": "", "run_id": None, "change_id": None,
                "proposal_id": None, "created_at": 0}
    return {**r, "levers": norm_levers(_json(r.get("levers"), {}))[0], "assessed": bool(r.get("assessed"))}


class _Levers(dict):
    bid: str = ""


def _owned(lv: dict, b: dict) -> dict:
    out = _Levers(lv)
    out.bid = str((b or {}).get("id") or "")
    return out


def _levers(b: dict, cur: dict | None = None) -> dict:
    b = b if isinstance(b, dict) else {}
    if cur is None:
        cur = current(b["id"]) if b.get("id") else None
    if not cur or not cur.get("seq"):
        return _owned(_in_force(b), b)
    lv = copy.deepcopy(cur["levers"])
    lv["recon"]["on"] = p34.policy_of(b) == "all"
    lv["recon"]["blank"] = p34.blank_of(b)
    return _owned(lv, b)


def levers(b: dict) -> dict:
    return _levers(b)


def brief(b: dict) -> dict:
    """businesses.risk_brief decoded — {seq, mode, assessed, cc, size {rule, n}, auto, at, q, hold}; {} for a business with no version."""
    v = _json((b or {}).get("risk_brief"), {})
    return v if isinstance(v, dict) else {}


def confidence_of(b: dict) -> float | None:
    try:
        f = _number(brief(b).get("cc"))
        return f if f is not None and -1 <= f <= 1 else None
    except Exception:
        return None


def active_confidence(b: dict, now: float | None = None) -> dict:
    """One selection for the saved Risk view, fit planning and every request."""
    from . import fit_confidence
    return fit_confidence.resolve(b, cc_own(), now)


def agent_confidence(b: dict, cc: float | None) -> tuple[float | None, str]:
    """Old clients may assert the displayed setting, never override it."""
    try:
        active = active_confidence(b)["cc"]
    except (TypeError, ValueError):
        return None, "Cannot read model confidence. Check the Risk tab before fitting."
    if cc is not None and (isinstance(cc, bool) or cc != active):
        return active, (f"Model confidence is {active:+.2f} on the Risk tab. Omit --confidence "
                        "and retry. Only the Risk tab can change it.")
    return active, ""


def clamp_confidence(b: dict, cc: float | None) -> tuple[float | None, str]:
    return agent_confidence(b, cc)


def confidence_view(b: dict) -> dict:
    try:
        return active_confidence(b)
    except (TypeError, ValueError):
        return {"cc": None, "source": "invalid"}


def _lever_value(lv: dict, lever: str) -> Any:
    """A lever's value in a record, as the journal keeps it."""
    rc = lv.get("recon") or {}
    if lever == "mode":
        return lv.get("mode")
    if lever == "confidence":
        return lv.get("confidence")
    if lever == "limits":
        return lv.get("limits")
    if lever == "recon.on":
        return bool(rc.get("on"))
    if lever in ("recon.signals", "recon.blank"):
        return copy.deepcopy(rc.get(lever.split(".", 1)[1]))
    if lever == "match.min":
        return (lv.get("match") or {}).get("min")
    if lever == "size.rule":
        return copy.deepcopy(lv.get("size"))
    if lever.startswith("refs."):
        return (lv.get("refs") or {}).get(lever[len("refs."):])
    if lever == "grouping":
        return _grouping_value(getattr(lv, "bid", ""))
    return None


def _grouping_value(bid: str) -> str | None:
    try:
        if not bid:
            return None
        from . import instrument
        got = instrument.line_items_of(bid, built=True)
        return str(got["fingerprint"]) if isinstance(got, dict) and got.get("fingerprint") else None
    except Exception:
        return None


def _change_of(lever: str, value: Any) -> dict:
    """The partial record that sets one lever to a journal value (`undo`)."""
    if lever in ("mode", "confidence", "limits"):
        return {lever: value}
    if lever in REMOVED_LEVERS:
        raise Invalid(WORDS["undo_removed"])
    if lever in ("recon.on", "recon.signals"):
        return {"recon": {lever.split(".", 1)[1]: value}}
    if lever == "match.min":
        return {"match": {"min": value}}
    if lever == "size.rule":
        sz = value if isinstance(value, dict) else {}
        return {"size": {"rule": sz.get("rule") or "p34", "n": sz.get("n"), "one_lot": bool(sz.get("one_lot"))}}
    if lever.startswith("refs."):
        return {"refs": {lever[len("refs."):]: value}}
    raise Invalid(WORDS["undo_gone"])


def _is_evidence(lever: str) -> bool:
    return lever.startswith(("recon.", "match.", "refs."))


def _projection(b: dict, lv: dict) -> str:
    """businesses.label_risk for a record: the JSON of its request part — with the sticky `scored` — or ''."""
    part = request_part(lv, b)
    return json.dumps(part, sort_keys=True) if part else ""


def _brief_of(lv: dict, *, seq: int, assessed: bool, at: float, old: dict | None = None) -> dict:
    old = old if isinstance(old, dict) else {}
    return {"seq": int(seq), "mode": lv.get("mode") or "ask", "assessed": bool(assessed),
            "cc": lv.get("confidence"), "size": {"rule": (lv.get("size") or {}).get("rule") or "p34",
                                                 "n": (lv.get("size") or {}).get("n")},
            "auto": lv.get("mode") == "auto", "at": at, "q": int(old.get("q") or 0), "hold": bool(old.get("hold")),
            **({"quiet": True} if _plain(lv) else {})}


def _plain(lv: dict) -> bool:
    try:
        base = copy.deepcopy(DEFAULT)
        base["recon"]["on"] = bool((lv.get("recon") or {}).get("on", True))
        base["recon"]["blank"] = list((lv.get("recon") or {}).get("blank") or [])
        return bool(compare(base, {**lv, "recon": {**lv["recon"], "blank": base["recon"]["blank"]}})["same"])
    except Exception:
        return False


def _brief_patch(bid: str, **kv: Any) -> None:
    """Change keys of the brief (the open question, the hold) — only of a business that has one, or to set one."""
    with db._write_lock:
        b = db.business(bid) or {}
        cur = brief(b)
        new = {**cur, **kv}
        if new != cur and (cur or any(kv.values())):
            if not cur:
                c = current(bid)
                new = {**_brief_of(_levers(b, c), seq=c["seq"], assessed=c["assessed"], at=c["created_at"]), **kv}
            db.update_business(bid, risk_brief=json.dumps(new, sort_keys=True))


def _cost(lever: str, bid: str) -> str:
    """What a change of this lever costs the next fit (the journal's `cost`)."""
    if lever in ("mode", "limits") or lever.startswith("size."):
        return "none"
    if lever == "confidence":
        try:
            from . import p34_context
            return "reselect" if p34_context.ready(bid) else "full_fit"
        except Exception:
            return "full_fit"
    return "full_fit"


def _write(b: dict, old: dict, new: dict, changes: list[tuple], *, start_seq: int, source: str, by: str,
           why: str = "", cause: str = "manual", run_id: Any = None, proposal_id: int | None = None,
           project: bool = True, part_text: str | None = None, evidence: str = "", preview: dict | None = None,
           hold_first: bool = False, undo_of: int | None = None, assessed: bool | None = None,
           costs: dict | None = None, via_data: bool = False) -> dict:
    from . import risk_journal
    bid = b["id"]
    now = time.time()
    rec = copy.deepcopy(new)
    rec["recon"].pop("blank", None)
    kept = {k: v for k, v in (old.get("set") or {}).items() if k not in REMOVED_LEVERS}
    pv = None
    if isinstance(preview, dict):
        s = preview.get("sent") if isinstance(preview.get("sent"), dict) else {}
        pv = {"source": preview.get("source"), "ok": preview.get("ok"), "rows": s.get("rows"),
              "menus": s.get("menus"), "menus_with_outcomes": s.get("menus_with_outcomes"),
              "best_qty_rows": s.get("best_qty_rows")}
    loosens = any(way == "looser" for _lever, way, _frm, _to in changes)
    with db._write_lock:
        cur = current(bid)
        if int(cur["seq"]) != int(start_seq):
            raise Conflict(WORDS["conflict"])
        seq = int(cur["seq"]) + 1
        for lever, _way, _frm, _to in changes:
            if lever in REMOVED_LEVERS:
                continue
            kept[lever] = {"by": str(by or "")[:120], "by_kind": source, "at": now, "seq": seq,
                           **({"via": "data"} if via_data else {})}
        rec["set"] = {k: kept[k] for k in list(kept)[-SET_MAX:]}
        done = bool(cur["assessed"]) if assessed is None else bool(assessed)
        vid = db.insert("risk_versions", {
            "business_id": bid, "seq": seq, "levers": json.dumps(rec, sort_keys=True), "assessed": 1 if done else 0,
            "source": source, "by": str(by or "")[:120], "why": str(why or "")[:1000], "cause": str(cause)[:80],
            "run_id": run_id, "change_id": None, "proposal_id": proposal_id, "created_at": now})
        brief_text = json.dumps(_brief_of(rec, seq=seq, assessed=done, at=now, old=brief(db.business(bid) or b)),
                                sort_keys=True)
        if project:
            db.update_business(bid, risk_brief=brief_text,
                               label_risk=part_text if part_text is not None else _projection(b, rec))
        else:
            db.update_business(bid, risk_brief=brief_text)
        journal = [risk_journal.add(bid, version_id=vid, prev_version_id=cur.get("id"), who_kind=source, who=by,
                                    lever=lever, frm=frm, to=to, direction=way, cause=cause, evidence=evidence,
                                    cost=(costs or {}).get(lever, "none"), preview=pv,
                                    hold_first=hold_first and (way == "looser" or not loosens), undo_of=undo_of)
                   for lever, way, frm, to in changes]
    return {"id": vid, "seq": seq, "journal": journal, "levers": rec}


def _changes(old: dict, new: dict, cmp: dict) -> list[tuple]:
    return [(lever, way, _lever_value(old, lever), _lever_value(new, lever))
            for way in ("looser", "tighter", "other") for lever in cmp[way]]


def _validate_on() -> bool:
    return os.environ.get("HCB_RISK_VALIDATE", "").strip().lower() != "off"


def _dry_validate(b: dict, new: dict, part_text: str) -> dict:
    try:
        res = p34.validate({**b, "label_risk": part_text, "label_policy": "" if new["recon"]["on"] else "observed"},
                           record=False)
    except Exception as e:
        return {"ok": None, "words": f"{type(e).__name__}: {e}"[:300]}
    if not isinstance(res, dict) or res.get("ok") is None:
        return {"ok": None, "words": ""}
    errs = res.get("errors") if isinstance(res.get("errors"), list) else []
    return {"ok": bool(res.get("ok")), "words": "; ".join(" ".join(str(e).split()) for e in errs)[:500],
            "at": time.time(), **({"local": True} if res.get("local_check") else {}),
            **({"codes": _err_codes(errs)} if errs else {})}


def _err_codes(errs: Any) -> list:
    """What a validate's errors ARE, apart from their numbers: each error's `code` (else its text without digits), sorted — two answers with the same codes failed the same way."""
    out = set()
    for e in errs if isinstance(errs, list) else [errs]:
        code = e.get("code") if isinstance(e, dict) else None
        out.add(str(code) if code else "".join(ch for ch in " ".join(str(e).split()) if not ch.isdigit())[:200])
    return sorted(out)


def _not_the_candidates(b: dict, old: dict, val: dict) -> bool:
    try:
        if val.get("local"):
            return True
        mine = val.get("codes") or _err_codes([val.get("words") or ""])
        now = _dry_validate(b, old, str(b.get("label_risk") or ""))
        return now.get("ok") is False and (now.get("codes") or _err_codes([now.get("words") or ""])) == mine
    except Exception:
        return False


def _refused(why: str, *, preview: dict | None = None, journal: list | None = None, floor: bool = False,
             retry: bool = False) -> dict:
    """`floor`: the count misses a hard floor."""
    return {"status": "refused", "why": why, "said": why, "warning": why, "version": None,
            "journal": journal or [], "check": None, "preview": preview, "floor": bool(floor),
            **({"retry": True} if retry else {})}


def store(b: dict, change: dict, *, source: str, by: str, why: str = "", cause: str = "manual", run_id: Any = None,
          base: int | None = None, evidence: str = "", confirm: bool = False, check: str | None = None,
          validate: bool = True, hold_first: bool = False, force_version: bool = False,
          proposal_id: int | None = None, consent: bool = False) -> dict:
    if source not in SOURCES:
        raise Invalid(f"source: one of {', '.join(SOURCES)}")
    bid = (b or {}).get("id")
    if not bid:
        raise Invalid("a business")
    for attempt in (0, 1):
        try:
            return _store_once(db.business(bid) or b, change, source=source, by=by, why=why, cause=cause,
                               run_id=run_id, base=base, evidence=evidence, confirm=confirm, check=check,
                               validate=validate, hold_first=hold_first, force_version=force_version,
                               proposal_id=proposal_id, consent=consent)
        except _Moved:
            if source in ("robot", "app") and attempt == 0:
                continue
            raise Conflict(WORDS["conflict"]) from None
    raise Conflict(WORDS["conflict"])


def _installed_refs(b: dict) -> set:
    out: set = set()
    try:
        part = _part("risk_reference")
        if part is not None and hasattr(part, "installed"):
            for r in part.installed(b) or []:
                if isinstance(r, dict) and r.get("set_id") and r.get("version") is not None:
                    out.add(f"{r['set_id']}@v{r['version']}")
                elif isinstance(r, dict) and r.get("id"):
                    out.add(str(r["id"]))
        g = grid(b) or {}
        for k in (g.get("refs") if isinstance(g.get("refs"), dict) else {}):
            if REF_PREFIX.match(str(k)):
                out.add(str(k)[len("ref:"):-1])
    except Exception:
        pass
    return out


class _Moved(Exception):
    """The record moved between `store`'s first read and its write."""


def _store_once(b: dict, change: Any, *, source: str, by: str, why: str, cause: str, run_id: Any, base: Any,
                evidence: str, confirm: bool, check: str | None, validate: bool, hold_first: bool,
                force_version: bool, proposal_id: int | None, consent: bool = False) -> dict:
    from . import risk_journal
    bid = b["id"]
    cur = current(bid)
    start = int(cur["seq"])
    if base is not None:
        if isinstance(base, bool) or not isinstance(base, (int, float)) or int(base) != base:
            raise Invalid(WORDS["base"])
        if int(base) != start:
            raise Conflict(WORDS["conflict"])
    old = _levers(b, cur)
    new, errs = norm_levers(change if change is not None else {}, base=old)
    if errs:
        raise Invalid(errs)
    cmp = compare(old, new)
    if source == "agent":
        if cmp["looser"]:
            raise Forbidden(WORDS["agent_looser"])
        if cmp["other"]:
            raise Forbidden(WORDS["agent_mode"])
    if source in ("robot", "app"):
        if cmp["other"]:
            return _refused(WORDS["robot_mode"])
        if cmp["looser"]:
            ladder = _part("risk_ladder")
            if old["mode"] != "auto" or not hasattr(ladder, "inside_limits"):
                return _refused(WORDS["low_never" if old["mode"] == "low" else "ask_first"])
            outside = ladder.inside_limits(old, new, list(cmp["looser"]))
            if outside:
                return _refused(outside)
    if "mode" in cmp["other"] and new["mode"] == "auto":
        ladder = _part("risk_ladder")
        if not hasattr(ladder, "check_consent"):
            raise Invalid(WORDS["auto_later"])
        lacks = ladder.limit_errors(new.get("limits"))
        if lacks or not consent:
            raise Invalid([WORDS["auto_needs"], *lacks])
    elif "limits" in cmp["other"] and new["mode"] == "auto":
        lacks = _part("risk_ladder").limit_errors(new.get("limits")) if _part("risk_ladder") is not None else []
        if lacks or not consent:
            raise Invalid([WORDS["auto_needs"], *lacks])
    if cmp["same"] and not force_version:
        return {"status": "unchanged", "said": WORDS["unchanged"], "warning": "", "check": None, "preview": None,
                "version": {"id": cur.get("id"), "seq": start}, "journal": []}
    added = sorted(set(new.get("refs") or {}) - set(old.get("refs") or {}))
    if added and (missing := [k for k in added if k not in _installed_refs(b)]):
        raise Invalid([WORDS["ref_not_installed"].format(set=k) for k in missing])
    changes = _changes(old, new, cmp)
    ev = [lever for lever, *_ in changes if _is_evidence(lever)]
    part_text = _projection(b, new)
    pv, failed = None, False
    if ev:
        pv = checked(b, new, check)
        if pv is not None and pv.get("stale"):
            pv = None
        if pv is None and check:
            job = check_get(bid, check)
            if job and job["status"] == "failed":
                failed = True
            elif job and job["status"] == "checking" and source in ("member", "agent"):
                return {"status": "checking", "said": job["words"], "warning": "", "preview": None, "version": None,
                        "journal": [], "check": {"id": job["id"], "status": "checking"}}
        if pv is None and not failed:
            if source in ("member", "agent"):
                st = check_start(b, [{"levers": new}], purpose="preview")
                pv = checked(b, new, st["id"]) if st["status"] == "done" else None
                if pv is None:
                    return {"status": "checking", "said": WORDS["check.checking"], "warning": "", "preview": None,
                            "version": None, "journal": [], "check": {"id": st["id"], "status": st["status"]}}
            else:
                st = check_start(b, [{"levers": new}], purpose="store")
                job = check_wait(bid, st["id"], float(CALIBRATION["check_timeout_s"]) + 60)
                pv = checked(b, new, st["id"]) if job["status"] == "done" else None
                failed = pv is None
        if not (pv is not None and pv.get("ok") is True):
            rows = ((pv or {}).get("sent") or {}).get("rows")
            warning = WORDS["not_counted"] if pv is None or rows is None else \
                WORDS["would_refuse"].format(n=f"{int(rows):,}", s=_plural(rows))
            if source != "member":
                events.emit("supervisor", WORDS["event_refused"].format(who=by, why=warning), business_id=bid,
                            run_id=run_id)
                return _refused(warning, preview=pv, floor=True)
            if not confirm:
                return {"status": "confirm", "said": warning, "warning": warning, "preview": pv, "version": None,
                        "journal": [], "check": {"id": check, "status": "failed" if failed else "done"} if check
                        else None}
    val = None
    if ev and source in ("robot", "app") and validate and _validate_on():
        val = _dry_validate(b, new, part_text)
        if val["ok"] is False and _not_the_candidates(b, old, val):
            val.pop("codes", None)
            events.emit("supervisor", WORDS["event_refused"].format(who=by, why=val["words"] or "P34 refused it"),
                        business_id=bid, run_id=run_id)
            return _refused(WORDS["refused_validate"].format(why=val["words"]), preview=pv, retry=True)
        val.pop("codes", None)
        if val["ok"] is False:
            lever, way, frm, to = next(c for c in changes if c[0] in ev)
            jid = risk_journal.add(bid, version_id=None, prev_version_id=cur.get("id"), who_kind=source, who=by,
                                   lever=lever, frm=frm, to=to, direction=way, cause=cause,
                                   evidence=val["words"] or evidence, cost="none", validate=val, verdict="refused")
            risk_journal.write_file(b)
            events.emit("supervisor", WORDS["event_refused"].format(who=by, why=val["words"] or "P34 refused it"),
                        business_id=bid, run_id=run_id)
            events.state(bid, SIGNAL)
            return _refused(WORDS["refused_validate"].format(why=val["words"]), preview=pv, journal=[jid])
    costs = {lever: _cost(lever, bid) for lever, *_ in changes}
    step = _part("risk_step")
    rebuild = False
    try:
        rebuild = bool(ev and step is not None and hasattr(step, "needs_rebuild") and step.needs_rebuild(b, old, new))
    except Exception:
        rebuild = False
    if rebuild:
        costs = {lever: ("rebuild" if lever in ev else c) for lever, c in costs.items()}
    try:
        ver = _write(b, old, new, changes, start_seq=start, source=source, by=by, why=why, cause=cause,
                     run_id=run_id, proposal_id=proposal_id, part_text=part_text, evidence=evidence, preview=pv,
                     hold_first=hold_first or (source in ("robot", "app") and bool(cmp["looser"])),
                     assessed=True if cause == "setup" else None, costs=costs)
    except Conflict:
        raise _Moved() from None
    what = change_words(changes)
    if "recon.on" in ev:
        _tl.in_store = True
        try:
            from . import label_policy
            label_policy.store(db.business(bid) or b, "all" if new["recon"]["on"] else "observed", by, notify=False)
        finally:
            _tl.in_store = False
    fresh = db.business(bid) or b
    if ev:
        db.merge_meta(bid, p34_context_refresh={"at": time.time(), "by": by or "the app",
                                                "why": ("the risk strategy changed: " + what)[:300]})
        if rebuild:
            try:
                step.file_rebuild(fresh, ver, by=by)
            except Exception as e:
                events.emit("error", f"the rebuild after the risk strategy changed could not be filed: "
                                     f"{type(e).__name__}: {e}"[:400], business_id=bid)
        elif step is not None and hasattr(step, "release_rebuild"):
            step.release_rebuild(fresh, new)
    if consent and new["mode"] == "auto" and ("mode" in cmp["other"] or "limits" in cmp["other"]):
        lim = new.get("limits") if isinstance(new.get("limits"), dict) else {}
        db.merge_meta(bid, risk_consent={"version": int(lim.get("version") or 1), "at": time.time(),
                                         "by": str(by or "")[:120], "limits": lim})
    risk_journal.write_file(fresh)
    events.emit("supervisor" if source != "member" else "user",
                WORDS["event_stored"].format(seq=ver["seq"], what=what or "no lever changed", who=by, cause=cause),
                business_id=bid, run_id=run_id)
    if source != "member" and changes:
        try:
            name = fresh.get("name") or bid
            db.notify(bid, "info", WORDS["agent_notice"].format(Who=by[:1].upper() + by[1:], name=name, what=what)
                      if source == "agent" else WORDS["app_notice"].format(name=name, who=by, what=what))
        except Exception as e:
            events.emit("error", f"could not notify the member of the risk strategy change: {e}", business_id=bid)
    events.state(bid, SIGNAL)
    if ev and source == "member" and validate and _validate_on():
        _validate_later(fresh, new, part_text, ver["journal"])
    elif val is not None:
        risk_journal.set_validate(ver["journal"], val)
    said = (WORDS["stored"].format(what=what[:1].upper() + what[1:]) if what else WORDS["stored_none"]) \
        + (" " + WORDS["stored_evidence"] if ev else "")
    warning = ""
    if pv is not None and pv.get("ok") is not True:
        warning = pv.get("warning") or WORDS["not_counted"]
    elif ev and pv is None:
        warning = WORDS["not_counted"]
    return {"status": "ok", "version": {"id": ver["id"], "seq": ver["seq"]}, "journal": ver["journal"], "said": said,
            "warning": warning, "check": None, "preview": pv}


def _validate_later(b: dict, new: dict, part_text: str, journal: list[int]) -> None:
    """Step F: the dry /validate of a setting the member just stored — in a thread; its result on the journal rows and, refused, one notice."""
    def go() -> None:
        try:
            from . import risk_journal
            val = _dry_validate(b, new, part_text)
            val.pop("codes", None)
            if val["ok"] is None:
                return
            risk_journal.set_validate(journal, val)
            if val["ok"] is False:
                db.notify(b["id"], "warn", WORDS["validate_notice"].format(name=b.get("name") or b["id"],
                                                                           why=val["words"] or "no reason given"))
            events.state(b["id"], SIGNAL)
        except Exception as e:
            events.emit("error", f"the test request after a risk change failed: {type(e).__name__}: {e}"[:400],
                        business_id=b.get("id"))
    try:
        threading.Thread(target=go, daemon=True, name=f"risk-validate-{b['id']}").start()
    except Exception:
        pass


def undo(b: dict, journal_id: int, *, by: str, source: str, base: int | None = None, check: str | None = None,
         confirm: bool = False) -> dict:
    from . import risk_journal
    r = risk_journal.get(journal_id)
    if not r or r.get("business_id") != b.get("id") or not r.get("version_id"):
        raise Invalid(WORDS["undo_gone"])
    if r["lever"] == "recon.blank":
        raise Invalid(WORDS["undo_blank"])
    if r.get("verdict") in ("undone", "superseded", "declined", "refused") \
            or _lever_value(_levers(b), r["lever"]) != r.get("to"):
        raise Invalid(WORDS["undo_moved"])
    out = store(b, _change_of(r["lever"], r.get("frm")), source=source, by=by, cause="undo", base=base, check=check,
                confirm=confirm, evidence=f"undo of change #{r['id']}")
    if out["status"] == "ok":
        risk_journal.close(r["id"], "undone")
        for jid in out["journal"]:
            db.x("UPDATE risk_journal SET undo_of=? WHERE id=?", (r["id"], jid))
        risk_journal.write_file(db.business(b["id"]) or b)
        out["said"] = WORDS["undone"].format(what=change_words_of(r["lever"], r.get("to"), r.get("frm")))
        events.state(b["id"], SIGNAL)
    return out



def _kind_of(who: str | None) -> str:
    """A caller's label → who it is to the record: member | app | agent."""
    if caller.is_member(who):
        return "member"
    label = str(who or "").strip().lower()
    return "app" if label in ("the state review", "") or label.startswith("the app") else "agent"


def _note(b: dict, lever: str, frm: Any, to: Any, direction: str, who: str, cause: str) -> None:
    try:
        if getattr(_tl, "in_store", False) or not (b or {}).get("id"):
            return
        from . import risk_journal
        fresh = db.business(b["id"]) or b
        if not enabled() and not brief(fresh):
            return
        if not current(fresh["id"])["seq"]:
            risk_journal.add(fresh["id"], version_id=None, prev_version_id=None, who_kind=_kind_of(who), who=who,
                             lever=lever, frm=frm, to=to, direction=direction, cause=cause, cost="full_fit")
            events.state(fresh["id"], SIGNAL)
            return
        for _attempt in (0, 1):
            cur = current(fresh["id"])
            lv = _levers(fresh, cur)
            try:
                _write(fresh, lv, lv, [(lever, direction, frm, to)], start_seq=cur["seq"], source=_kind_of(who),
                       by=who, cause=cause, project=False, costs={lever: "full_fit"}, via_data=cause == "policy")
                break
            except Conflict:
                continue
        risk_journal.write_file(fresh)
        events.state(fresh["id"], SIGNAL)
    except Exception as e:
        try:
            events.emit("error", f"the risk journal could not record a change of {lever}: {type(e).__name__}: {e}"[:400],
                        business_id=(b or {}).get("id"))
        except Exception:
            pass


def on_policy_changed(b: dict, old: str, new: str, who: str) -> None:
    """label_policy.store's hook: the outcome policy IS the lever `recon.on` — a version and a journal row (cause `policy`)."""
    if p34.norm_policy(old) != p34.norm_policy(new):
        on = p34.norm_policy(new) == "all"
        _note(b, "recon.on", not on, on, "looser" if on else "tighter", who, "policy")


def on_blank_changed(b: dict, old: list, new: list, who: str, cause: str = "policy") -> None:
    o, n = list(old or []), list(new or [])
    if o != n:
        _note(b, "recon.blank", o, n, "tighter" if set(n) > set(o) else "looser", who, cause)


def policy_refusal(b: dict, who: str, *, policy: str | None = None, blank: list | None = None) -> str | None:
    try:
        if caller.is_member(who) or not brief(b):
            return None
        looser = []
        if policy is not None and p34.norm_policy(policy) == "all" and p34.policy_of(b) != "all":
            looser.append("recon.on")
        if blank is not None and set(p34.blank_of(b)) - set(p34.norm_blank(list(blank))):
            looser.append("recon.blank")
        if not looser:
            return None
        lv = _levers(b)
        if lv["mode"] == "low" or lv.get("limits"):
            return WORDS["agent_looser"]
        if any(e.get("by_kind") == "member" and e.get("via") != "data"
               for e in (((lv.get("set") or {}).get(k) or {}) for k in looser)):
            return WORDS["agent_looser"]
    except Exception:
        return None
    return None


def identity_compare(old: dict | None, new: dict | None) -> str:
    try:
        from . import line_items
        return line_items.compare(old, new)
    except Exception:
        return "other"


def identity_refusal(b: dict, old: dict | None, new: dict | None, who: str) -> str | None:
    try:
        from . import line_items
        if not line_items.enabled() or caller.is_member(who) or not old or not new:
            return None
        if line_items.consent_compare(old, new) not in ("looser", "other"):
            return None
        kind = _kind_of(who)
        if kind == "app":
            return None
        label = str(who or "").strip().lower()
        if "robot" in label:
            lv = _levers(b) if (b or {}).get("id") else {}
            return WORDS_UI["identity.low_never" if lv.get("mode") == "low" else "identity.robot_looser"]
        return WORDS_UI["identity.agent_looser"]
    except Exception:
        return None


def on_identity_changed(b: dict, old: dict | None, new: dict | None, who: str, cause: str = "") -> None:
    """The line items' grouping rule changed."""
    try:
        if not (b or {}).get("id"):
            return
        from . import line_items, risk_journal
        fresh = db.business(b["id"]) or b
        own = str(cause or "").startswith("ladder:") or cause in ("undo", "investigation")
        if not own:
            try:
                from . import grouping_relax as _gr
                own = fresh["id"] in getattr(_gr, "_applying", ())
            except Exception:
                own = False
            if own:
                return
        bounds = line_items.bounds_compare(old, new) if old and new and line_items.same(old, new) else "same"
        if not own and old and new and (not line_items.same(old, new) or bounds != "same") \
                and (enabled() or brief(fresh)):
            from . import grouping_relax
            way = identity_compare(old, new) if bounds == "same" else bounds
            grouping_relax._journal(
                fresh, line_items.fingerprint(old), line_items.fingerprint(new),
                direction=way if way in ("looser", "tighter") else "other", who_kind=_kind_of(who), who=who,
                cause=str(cause or "manual"), evidence=grouping_relax._what(old, new),
                preview={"_what": grouping_relax._what(old, new), "_before": old, "_after": new})
            return
        risk_journal.write_file(fresh)
        events.state(fresh["id"], SIGNAL)
    except Exception as e:
        try:
            events.emit("error", f"the risk strategy could not follow the new grouping: {type(e).__name__}: {e}"[:400],
                        business_id=(b or {}).get("id"))
        except Exception:
            pass


def on_cloned(src_bid: str, dst_bid: str, *, copy_data: bool) -> None:
    """businesses.clone's hook."""
    try:
        if not copy_data:
            return
        ref_part, held = _part("risk_reference"), []
        if ref_part is not None and hasattr(ref_part, "on_cloned"):
            held = ref_part.on_cloned(src_bid, dst_bid) or []
        src, dst = db.business(src_bid), db.business(dst_bid)
        cur = current(src_bid)
        if not src or not dst or not cur["seq"] or current(dst_bid)["seq"]:
            return
        had = _levers(src, cur)
        new = copy.deepcopy(DEFAULT)
        for k in ("signals", "withdrawn"):
            new["recon"][k] = copy.deepcopy(had["recon"][k])
        new["recon"]["on"] = p34.policy_of(dst) == "all"
        new["match"] = copy.deepcopy(had["match"])
        new["size"] = copy.deepcopy(had["size"])
        for k in held:
            on = (had.get("refs") or {}).get(k)
            if on is False or (on is True and ref_part.is_merged(dst, k)):
                new.setdefault("refs", {})[k] = on
        old = _levers(dst)
        changes = [(lever, way, _lever_value(old, lever), _lever_value(new, lever))
                   for way in ("looser", "tighter") for lever in compare(old, new)[way] if lever != "recon.on"]
        _write(dst, old, new, changes, start_seq=0, source="copied", by=WORDS["copied"], cause="copied",
               why=f"copied from {src.get('name') or src_bid}", assessed=False,
               costs={lever: "full_fit" for lever, *_ in changes})
        from . import risk_journal
        risk_journal.write_file(db.business(dst_bid) or dst)
    except Exception as e:
        try:
            events.emit("error", f"the risk strategy was not copied: {type(e).__name__}: {e}"[:400],
                        business_id=dst_bid)
        except Exception:
            pass



def day_words(ts: Any) -> str:
    try:
        t = float(ts or 0)
        return time.strftime("%d %b", time.gmtime(t)).lstrip("0") if t > 0 else ""
    except (TypeError, ValueError, OverflowError, OSError):
        return ""


def who_words(kind: Any, by: Any = "") -> str:
    kind = kind if kind in BY_KINDS else "app"
    if kind == "agent" and str(by or "").strip():
        return str(by).strip()
    return WORDS_UI[f"who.{kind}"]


def lever_label(lever: str) -> str:
    if str(lever).startswith("refs."):
        return WORDS_UI["lever.refs"].format(set=str(lever)[len("refs."):])
    return WORDS_UI.get(f"lever.{lever}") or str(lever)


def _num_words(v: Any) -> str:
    f = _number(v)
    return WORDS_UI["value.none"] if f is None else f"{f:g}"


def value_words(lever: str, v: Any) -> str:
    """A lever's value in plain words (the journal, the notices)."""
    lever = str(lever)
    if lever == "mode":
        return WORDS_UI.get(f"mode.{v}") or str(v)
    if lever == "confidence":
        return WORDS_UI["value.own"] if v is None else _num_words(v)
    if lever == "recon.on":
        return WORDS_UI["value.on" if v else "value.off"]
    if lever in REMOVED_LEVERS and v is None:
        return WORDS_UI["value.removed"]
    if lever in ("recon.min", "match.min"):
        return _num_words(v or 0)
    if lever == "recon.signals":
        return ", ".join(WORDS_UI.get(f"family.{f}", str(f)) for f in v or []) or WORDS_UI["value.none"]
    if lever == "recon.bands_off":
        return ", ".join(f"{_num_words(x[0])}–{_num_words(x[1])}" for x in v or []
                         if isinstance(x, (list, tuple)) and len(x) == 2) or WORDS_UI["value.none"]
    if lever == "recon.blank":
        return ", ".join(str(x) for x in v or []) or WORDS_UI["value.none"]
    if lever == "size.rule":
        sz = v if isinstance(v, dict) else {}
        rule = sz.get("rule") if sz.get("rule") in SIZE_RULES else "p34"
        said = WORDS_UI[f"value.size.{rule}"].format(n=_num_words(sz.get("n")))
        return said + (WORDS_UI["value.size.one_lot"] if sz.get("one_lot") else "")
    if lever == "limits":
        return WORDS_UI["value.limits.set" if v else "value.none"]
    if lever.startswith("refs."):
        return WORDS_UI["value.unused" if v is False else "value.used"]
    if lever == "assessment":
        return ""
    if lever == "grouping":
        return WORDS_UI["value.rule"].format(id=str(v)) if v else WORDS_UI["value.rule.none"]
    return str(v)


def change_words_of(lever: str, frm: Any, to: Any) -> str:
    return f"{lever_label(lever)} {value_words(lever, frm)} → {value_words(lever, to)}"


def change_words(changes: list[tuple]) -> str:
    return "; ".join(change_words_of(lever, frm, to) for lever, _way, frm, to in changes)


def followed_words(f: dict) -> str:
    f = f if isinstance(f, dict) else {}
    out = []
    if f.get("menus"):
        m, e, p = int(f.get("menus") or 0), int(f.get("empty") or 0), int(f.get("picks") or 0)
        out.append(WORDS_UI["followed"].format(menus=m, ms=_plural(m), empty=e, picks=p, ps=_plural(p)))
    if f.get("settled"):
        n = int(f["settled"])
        out.append(WORDS_UI["followed.trades"].format(settled=n, ts=_plural(n),
                                                      realised=f"{float(f.get('realised') or 0):,.2f}",
                                                      predicted=f"{float(f.get('predicted') or 0):,.2f}"))
    return "; ".join(out)


def levers_line(lv: dict) -> str:
    rc, out = lv.get("recon") or {}, []
    if lv.get("confidence") is not None:
        out.append(WORDS_UI["line.confidence"].format(v=_num_words(lv["confidence"])))
    if not rc.get("on", True):
        out.append(WORDS_UI["line.recon_off"])
    else:
        if float((lv.get("match") or {}).get("min") or 0) > 0:
            out.append(WORDS_UI["line.match_min"].format(v=_num_words(lv["match"]["min"])))
        if sorted(rc.get("signals") or []) != sorted(DEFAULT["recon"]["signals"]):
            out.append(WORDS_UI["line.signals"].format(v=value_words("recon.signals", rc.get("signals"))))
    if rc.get("blank"):
        out.append(WORDS_UI["line.blank"].format(v=value_words("recon.blank", rc["blank"])))
    off = sorted(k for k, on in (lv.get("refs") or {}).items() if on is False)
    if off:
        out.append(WORDS_UI["line.refs_off"].format(v=", ".join(off)))
    if _size_rank(lv.get("size")) != _size_rank(DEFAULT["size"]) or (lv.get("size") or {}).get("one_lot"):
        out.append(WORDS_UI["line.size"].format(v=value_words("size.rule", lv.get("size")))
                   + ("" if _part("risk_size") is not None else WORDS_UI["line.size_later"]))
    return "; ".join(out) or WORDS_UI["line.default"]


def strategy_words(b: dict) -> str:
    """The strategy in one paragraph: the mode and each lever that is not the default's."""
    lv = _levers(b)
    line = levers_line(lv)
    return WORDS_UI["strategy.line"].format(mode=WORDS_UI[f"mode.{lv['mode']}"], levers=line[:1].upper() + line[1:])


def fit_hold(b: dict) -> str:
    try:
        step = _part("risk_step")
        return str(step.fit_hold(b) or "") if step is not None and hasattr(step, "fit_hold") else ""
    except Exception:
        return ""



def _proposal(r: dict | None) -> dict | None:
    if not r:
        return None
    doc = _json(r.get("doc"), {})
    return {**r, "doc": doc if isinstance(doc, dict) else {}, "checks": _json(r.get("checks"), {}) or {}}


def proposal_of(task_id: Any) -> dict | None:
    """The proposal a question offers (risk_proposals by task_id), decoded — None without one."""
    try:
        return _proposal(db.q1("SELECT * FROM risk_proposals WHERE task_id=? ORDER BY id DESC LIMIT 1",
                               (int(task_id),)))
    except (TypeError, ValueError):
        return None


def offer(b: dict, *, kind: str, ref: str, title: str, body: str, options: list[dict], doc: dict | None = None,
          run_id: Any = None, proposal_id: int | None = None) -> int:
    """Offer the member a change: ONE `risk_proposals` row and ONE question of category `risk` → the question's id."""
    if kind not in PROPOSAL_KINDS:
        raise Invalid(f"kind: one of {', '.join(PROPOSAL_KINDS)}")
    opts = [o for o in options or [] if isinstance(o, dict) and str(o.get("label") or "").strip()
            and o.get("action") in ACTIONS]
    if not opts or len(opts) != len(options or []):
        raise Invalid("options: [{label, action}] with an action of " + ", ".join(ACTIONS))
    bid, ref = b["id"], str(ref or "")
    with db._write_lock:
        t = db.q1("SELECT id FROM tasks WHERE business_id=? AND list='question' AND category=? AND status='open' AND "
                  "COALESCE(ref,'')=? ORDER BY id DESC LIMIT 1", (bid, CATEGORY, ref))
        if t and proposal_of(t["id"]):
            return int(t["id"])
        from . import orchestrator
        tid = orchestrator.ask(bid, title, body, [str(o["label"]) for o in opts], category=CATEGORY, ref=ref,
                               run_id=run_id)
        text = json.dumps({**(doc or {}), "options": opts}, sort_keys=True, default=str)
        if proposal_id is not None:
            db.x("UPDATE risk_proposals SET kind=?, ref=?, doc=?, status='asked', task_id=? WHERE id=? AND "
                 "business_id=?", (kind, ref, text, tid, int(proposal_id), bid))
        else:
            db.insert("risk_proposals", {"business_id": bid, "run_id": run_id, "kind": kind, "ref": ref,
                                         "doc": text, "checks": "{}", "status": "asked", "task_id": tid,
                                         "answer": "", "created_at": time.time(), "decided_at": None})
    _q_sync(bid)
    events.state(bid, SIGNAL)
    return int(tid)


def _open_questions(bid: str, skip: Any = 0) -> list[dict]:
    """The business's open `risk` questions, newest first: [{id, ref}] (`skip`: one being answered right now)."""
    return [r for r in db.q("SELECT id, COALESCE(ref,'') ref FROM tasks WHERE business_id=? AND list='question' AND "
                            "category=? AND status='open' ORDER BY id DESC", (str(bid), CATEGORY))
            if int(r["id"]) != int(skip or 0)]


def _q_of(bid: str, skip: Any = 0) -> tuple[int, bool]:
    rows = _open_questions(bid, skip)
    return (int(rows[0]["id"]) if rows else 0), any(not r["ref"] or r["ref"].startswith("ladder-first:")
                                                    for r in rows)


def _q_sync(bid: str, skip: Any = 0) -> None:
    """The brief's `q` / `hold` FROM the open questions — never set blindly: a question answered, put away, reopened or closed by the app leaves the rail's count right whichever of them was the newest."""
    q, hold = _q_of(bid, skip)
    _brief_patch(bid, q=q, hold=hold)


def _option_of(options: list[dict], answer: Any) -> dict | None:
    def norm(s: Any) -> str:
        s = " ".join(str(s or "").split()).casefold()
        return s[:-len(RECOMMENDED)].rstrip() if s.endswith(RECOMMENDED.casefold()) else s
    a = norm(answer)
    return next((o for o in options if a and norm(o.get("label")) == a), None) if a else None


def _reopen(task: dict) -> None:
    db.x("UPDATE tasks SET status='open', answer=NULL, answered_by=NULL, updated_at=? WHERE id=?",
         (time.time(), task.get("id")))
    events.state(task.get("business_id"), "tasks")


def on_answer(task: dict, answer: str) -> bool:
    """THE answer hook of every `risk` question (registered once: `register_hooks`)."""
    if (task or {}).get("category") != CATEGORY or not task.get("business_id"):
        return False
    bid = task["business_id"]
    prop = proposal_of(task.get("id"))
    if not prop:
        events.emit("error", WORDS["question_no_proposal"].format(tid=task.get("id"),
                                                                  answer=" ".join(str(answer or "").split())[:120]),
                    business_id=bid)
        return False
    b = db.business(bid)
    if not b:
        return True
    who = task.get("answered_by") or caller.MEMBER
    name = b.get("name") or bid
    if not caller.is_member(who):
        _reopen(task)
        db.notify(bid, "info", WORDS["question_agent"].format(name=name, Who=who[:1].upper() + who[1:]),
                  task_id=task.get("id"))
        return True
    option = _option_of(prop["doc"].get("options") or [], answer)
    if option is None:
        _reopen(task)
        db.notify(bid, "info", WORDS["question_unclear"].format(name=name,
                                                                answer=" ".join(str(answer or "").split())[:120]),
                  task_id=task.get("id"))
        return True
    db.x("UPDATE risk_proposals SET status='applying', answer=?, decided_at=? WHERE id=?",
         (str(option.get("label"))[:400], time.time(), prop["id"]))
    _q_sync(bid, skip=task.get("id"))
    _answer_start(bid, [(prop, option, dict(task), who)])
    return True


def _answer_start(bid: str, items: list[tuple]) -> None:
    """The worker of a business's answers (`risk-answer-<business>`): one after another."""
    def go() -> None:
        for prop, option, task, who in items:
            _answer_go(bid, prop, option, task, who)
    t = threading.Thread(target=go, daemon=True, name=f"risk-answer-{bid}")
    _answers[bid] = t
    t.start()


_resumed = False


def resume_answers(bid: str | None = None) -> list[int]:
    global _resumed
    out: list[int] = []
    try:
        if bid is None:
            if _resumed:
                return out
            _resumed = True
            rows = db.q("SELECT * FROM risk_proposals WHERE status='applying' ORDER BY id")
        else:
            rows = db.q("SELECT * FROM risk_proposals WHERE business_id=? AND status='applying' ORDER BY id",
                        (str(bid),))
        by: dict[str, list] = {}
        for r in rows:
            by.setdefault(r["business_id"], []).append(_proposal(r))
        for b_id, props in by.items():
            t = _answers.get(b_id)
            if t is not None and t.is_alive():
                continue
            items = []
            for prop in props:
                task = db.q1("SELECT * FROM tasks WHERE id=?", (prop.get("task_id"),)) if prop.get("task_id") else None
                option = _option_of(prop["doc"].get("options") or [], prop.get("answer"))
                if not task or option is None or not db.business(b_id):
                    db.x("UPDATE risk_proposals SET status='refused', answer=? WHERE id=? AND status='applying'",
                         (WORDS["answer_gone"], prop["id"]))
                    events.emit("error", f"risk proposal {prop['id']}: its answer could not be applied — "
                                         f"{WORDS['answer_gone']}", business_id=b_id)
                    continue
                items.append((prop, option, dict(task), task.get("answered_by") or caller.MEMBER))
                out.append(int(prop["id"]))
            if items:
                _answer_start(b_id, items)
    except Exception as e:
        try:
            events.emit("error", f"risk answers could not be resumed: {type(e).__name__}: {e}"[:400])
        except Exception:
            pass
    return out


def _counted(b: dict, new: dict) -> str | None:
    """The exact count of candidate `new`, waited for (an answer's worker) → the job's id for `store`; None when the candidate moves no evidence lever."""
    if not any(_is_evidence(x) for way in ("looser", "tighter") for x in compare(_levers(b), new)[way]):
        return None
    st = check_start(b, [{"levers": new}], purpose="answer")
    check_wait(b["id"], st["id"], float(CALIBRATION["check_timeout_s"]) + 60)
    return st["id"]


def without_removed(change: Any) -> tuple[Any, bool]:
    if not isinstance(change, dict):
        return change, False
    out, hit = dict(change), False
    rc = out.get("recon")
    if isinstance(rc, dict) and any(k in rc for k in REMOVED_RECON):
        hit = True
        rest = {k: v for k, v in rc.items() if k not in REMOVED_RECON}
        if rest:
            out["recon"] = rest
        else:
            out.pop("recon")
    lim = out.get("limits")
    if isinstance(lim, dict) and any(k in lim for k in REMOVED_LIMITS):
        out["limits"] = {k: v for k, v in lim.items() if k not in REMOVED_LIMITS}
    return out, hit


def _answer_go(bid: str, prop: dict, option: dict, task: dict, who: str) -> None:
    """The worker of one answer."""
    name = bid
    try:
        b = db.business(bid)
        if not b:
            return
        name = b.get("name") or bid
        action = option.get("action")
        levers_, removed = without_removed(option.get("levers"))
        if action == "apply" and removed and not levers_:
            db.notify(bid, "info", WORDS["answer_removed"].format(name=name))
        elif action == "apply" and isinstance(levers_, dict):
            out: dict = {}
            for _try in range(ANSWER_TRIES):
                b = db.business(bid) or b
                new, errs = norm_levers(levers_, base=_levers(b))
                if errs:
                    raise Invalid(errs)
                out = store(b, levers_, source="member", by=who, cause=str(option.get("cause") or "manual"),
                            confirm=True, check=_counted(b, new), proposal_id=prop["id"], run_id=prop.get("run_id"),
                            force_version=prop.get("kind") == "setup",
                            evidence=str((prop["doc"] or {}).get("why") or "")[:400])
                if out.get("status") != "checking":
                    break
            if out.get("status") not in ("ok", "unchanged"):
                raise RuntimeError(out.get("warning") or out.get("said") or WORDS["not_counted"])
            db.notify(bid, "info", WORDS["answer_applied"].format(name=name, what=out.get("said") or ""))
        elif action == "undo" and option.get("journal_id"):
            from . import risk_journal
            jid = int(option["journal_id"])
            out = {}
            for _try in range(ANSWER_TRIES):
                b = db.business(bid) or b
                row = risk_journal.get(jid)
                if row and row.get("business_id") == bid and row.get("verdict") == "undone":
                    out = {"status": "unchanged", "said": WORDS["unchanged"]}
                    break
                chk = None
                if row and row.get("business_id") == bid and _is_evidence(row["lever"]) \
                        and row["lever"] != "recon.blank":
                    new, errs = norm_levers(_change_of(row["lever"], row.get("frm")), base=_levers(b))
                    if not errs:
                        chk = _counted(b, new)
                out = undo(b, jid, by=who, source="member", confirm=True, check=chk)
                if out.get("status") != "checking":
                    break
            if out.get("status") not in ("ok", "unchanged"):
                raise RuntimeError(out.get("warning") or out.get("said") or WORDS["not_counted"])
            db.notify(bid, "info", WORDS["answer_applied"].format(name=name, what=out.get("said") or ""))
        elif action in ("regroup", "regroup_undo"):
            from . import grouping_relax
            if not grouping_relax.on_answer(b, prop, option, {**task, "answered_by": who}):
                raise RuntimeError(WORDS["not_yours"])
        elif action == "keep":
            if prop.get("kind") in ("ladder", "transition"):
                _declined(b, prop, who)
            db.notify(bid, "info", WORDS["answer_kept"].format(name=name))
        part = _part(KIND_PART.get(prop.get("kind") or "", ""))
        if part is not None and hasattr(part, "on_answer"):
            part.on_answer(db.business(bid) or b, prop, option, task)
    except Exception as e:
        why = "; ".join(e.errors) if isinstance(e, Invalid) else getattr(e, "words", "") or str(e) or type(e).__name__
        try:
            db.notify(bid, "warn", WORDS["answer_failed"].format(name=name, why=" ".join(why.split())[:400]),
                      task_id=task.get("id"))
            events.emit("error", f"the answer to risk question #{task.get('id')} could not be applied: {why}"[:600],
                        business_id=bid)
        except Exception:
            pass
        try:
            part = _part(KIND_PART.get(prop.get("kind") or "", ""))
            cur = db.business(bid)
            if cur and part is not None and hasattr(part, "on_answer_failed"):
                part.on_answer_failed(cur, prop, option, task)
        except Exception as e2:
            try:
                events.emit("error", f"after the failed answer to risk question #{task.get('id')}: "
                                     f"{type(e2).__name__}: {e2}"[:400], business_id=bid)
            except Exception:
                pass
    finally:
        try:
            db.x("UPDATE risk_proposals SET status='answered' WHERE id=? AND status='applying'", (prop.get("id"),))
            events.state(bid, SIGNAL)
        except Exception:
            pass


def task_closed(t: dict, op: str, who: str) -> None:
    """app.task_op's hook: a `risk` question put away without an answer (`done`, `dismiss`) or opened again (`reopen`)."""
    try:
        if (t or {}).get("category") != CATEGORY or (t.get("list") or "question") != "question" \
                or not t.get("business_id"):
            return
        bid = t["business_id"]
        b = db.business(bid)
        prop = proposal_of(t.get("id"))
        if b and prop and op in ("done", "dismiss") and prop["status"] == "asked":
            _put_away(b, prop, who)
        elif b and prop and op == "reopen" and prop["status"] == "answered" and prop.get("answer") == WORDS["put_away"]:
            db.x("UPDATE risk_proposals SET status='asked', answer='', decided_at=NULL WHERE id=? AND "
                 "status='answered'", (prop["id"],))
        if b and prop:
            part = _part(KIND_PART.get(prop.get("kind") or "", ""))
            if part is not None and hasattr(part, "task_closed"):
                part.task_closed(db.business(bid) or b, prop, op, t)
        _q_sync(bid)
        events.state(bid, SIGNAL)
    except Exception as e:
        try:
            events.emit("error", f"risk question #{(t or {}).get('id')} ({op}): {type(e).__name__}: {e}"[:400],
                        business_id=(t or {}).get("business_id"))
        except Exception:
            pass


def _put_away(b: dict, prop: dict, who: str) -> None:
    db.x("UPDATE risk_proposals SET status='answered', answer=?, decided_at=? WHERE id=? AND status='asked'",
         (WORDS["put_away"], time.time(), prop["id"]))
    if prop.get("kind") in ("ladder", "transition"):
        _declined(b, prop, who)


def _declined(b: dict, prop: dict, who: str) -> None:
    from . import risk_journal
    offered = next((o for o in prop["doc"].get("options") or [] if o.get("action") == "apply"
                    and isinstance(o.get("levers"), dict)), None)
    change = without_removed(offered["levers"])[0] if offered else None
    if not change:
        return
    old = _levers(b)
    new, errs = norm_levers(change, base=old)
    if errs:
        return
    for lever, way, frm, to in _changes(old, new, compare(old, new)):
        risk_journal.add(b["id"], version_id=None, prev_version_id=current(b["id"]).get("id"),
                         who_kind=_kind_of(who), who=who, lever=lever, frm=frm, to=to, direction=way,
                         cause=str(offered.get("cause") or prop.get("kind")), verdict="declined")
    risk_journal.write_file(b)


def option_help(task: dict) -> list | None:
    """The help entry of each option of a `risk` question ([{title, what, …} | None], in the options' order) — None for a question that has none."""
    try:
        cat = (task or {}).get("category")
        if cat == CATEGORY:
            prop = proposal_of(task.get("id"))
            if not prop:
                return None
            by = {str(o.get("label")): o for o in prop["doc"].get("options") or []}
            opts = task.get("options") if isinstance(task.get("options"), list) else _json(task.get("options"), [])
            out = [HELP.get(f"option.{(by.get(str(o)) or {}).get('action')}") for o in opts or []]
            return [dict(h) if h else None for h in out] if any(out) else None
        if cat == "investigation":
            part = _part("risk_ladder")
            return part.option_help(task) if part is not None and hasattr(part, "option_help") else None
    except Exception:
        return None
    return None


def register_hooks(hooks: list | None = None) -> None:
    if hooks is None:
        from . import app as _app
        hooks = _app.ANSWER_HOOKS
    if on_answer not in hooks:
        hooks.append(on_answer)



def _action(aid: str, label: str, tip: str, method: str, path: str, body: Any = None, *, confirm: dict | None = None,
            primary: bool = False, disabled: bool = False, why: str = "") -> dict:
    return {"id": aid, "label": label, "tip": tip, "method": method, "path": path, "body": body, "confirm": confirm,
            "primary": bool(primary), "disabled": bool(disabled), "why": why}


def _set_words(lv: dict, lever: str) -> dict:
    e = (lv.get("set") or {}).get(lever)
    if not isinstance(e, dict) or e.get("by_kind") in (None, "default"):
        return {"by": "", "by_kind": "default", "at": 0, "words": WORDS_UI["set.default"]}
    return {"by": e.get("by") or "", "by_kind": e["by_kind"], "at": e.get("at") or 0,
            "words": WORDS_UI["set.by"].format(who=who_words(e["by_kind"], e.get("by")), when=day_words(e.get("at")))}


def _help(pv: dict) -> dict:
    """HELP with each `example` rendered with this business's numbers (the preview in force)."""
    s = pv.get("sent") if isinstance(pv.get("sent"), dict) else {}
    tiers = s.get("by_tier") if isinstance(s.get("by_tier"), dict) else {}
    part = s.get("unsettled") if isinstance(s.get("unsettled"), dict) and not s["unsettled"].get("counted") else {}
    pt = part.get("by_tier") if isinstance(part.get("by_tier"), dict) else {}

    def n(v: Any, u: Any = None) -> str:
        return f"{int(v):,}{unsettled.apart(u)}" if isinstance(v, (int, float)) and not isinstance(v, bool) else "?"
    nums = {"rows": n(s.get("rows"), part.get("rows")), "menus": n(s.get("menus_with_outcomes"),
                                                                   part.get("menus_with_outcomes")),
            "menus_all": n(s.get("menus"), part.get("menus")), "best": n(s.get("best_qty_rows"),
                                                                         part.get("best_qty_rows")),
            "measured": n(tiers.get("measured"), pt.get("measured")),
            "assumed": n(tiers.get("assumed"), pt.get("assumed")),
            "realised": n(tiers.get("realised"), pt.get("realised"))}
    known = s.get("rows") is not None
    out = {}
    for k, e in HELP.items():
        ex = e.get("example") or ""
        try:
            ex = ex.format(**nums) if ex and known else ""
        except (KeyError, IndexError, ValueError):
            ex = ""
        out[k] = {**{x: e.get(x) or "" for x in HELP_KEYS}, "example": ex}
    return out


def _live_check(bid: str) -> dict | None:
    """The business's newest count that is still being counted: {id, status, words} — None with none."""
    with _checks_guard:
        jobs = [j for j in (_checks.get(str(bid)) or {}).values() if j["status"] == "checking"]
        return {"id": jobs[-1]["id"], "status": "checking", "words": _check_view(jobs[-1])["words"]} if jobs else None


def _hist(counts: Any, step: float) -> dict:
    rows = [int(x) for x in counts] if isinstance(counts, list) else []
    n = len(rows)
    return {"edges": [round(min(1.0, i * (1.0 / n)), 4) for i in range(n + 1)] if n else [], "rows": rows,
            "step": step}


AXIS_TICKS = (0.0, 0.2, 0.4, 0.6, 0.8, 1.0)


def _count_short(n: int) -> str:
    n = int(n)
    if n <= 99_999:
        return f"{n:,}"
    if n < 999_500:
        return f"{round(n / 1000):d}k"
    m = n / 1_000_000
    return f"{m:.1f}M".replace(".0M", "M") if m < 9.95 else f"{round(m):,d}M"


def _axes(hist: dict, x_key: str) -> dict:
    try:
        rows = [int(x) for x in (hist or {}).get("rows") or []]
    except (TypeError, ValueError):
        rows = []
    top = max(rows) if rows else 0
    y = [{"at": 0.0, "label": "0"}] + ([{"at": 1.0, "label": _count_short(top), "value": top}] if top > 0 else [])
    return {"x": {"title": WORDS_UI[x_key],
                  "ticks": [{"at": t, "label": "0" if t == 0 else f"{t:.1f}"} for t in AXIS_TICKS]},
            "y": {"title": WORDS_UI["hist.y"], "ticks": y}}


def _journal_view(b: dict, lv: dict, seq: int, *, before: int | None = None, can_undo: bool = True) -> dict:
    """risk_journal.view with each row's undo action: only the newest standing change of a lever that still reads as the row left it."""
    from . import risk_journal
    out = risk_journal.view(b["id"], before=before)
    seen: set[str] = set()
    for r in out["rows"]:
        lever, to, version = r.pop("lever_id"), r.pop("_to", None), r.pop("_version", None)
        newest = lever not in seen
        if version:
            seen.add(lever)
        if newest and not before and can_undo and version and lever not in ("recon.blank", "grouping",
                                                                            *REMOVED_LEVERS) \
                and r["verdict"] in ("", "helped", "did_not_help") and _lever_value(lv, lever) == to:
            r["undo"] = _action(f"undo:{r['id']}", WORDS_UI["undo"], WORDS_UI["undo.tip"], "POST",
                                f"businesses/{b['id']}/risk/undo", {"journal_id": r["id"], "base": seq},
                                confirm={"title": WORDS_UI["undo.confirm.title"],
                                         "text": WORDS_UI["undo.confirm.text"].format(
                                             lever=r["lever"][:1].upper() + r["lever"][1:], now=r["to"],
                                             was=r["from"]),
                                         "ok": WORDS_UI["undo.confirm.ok"], "danger": False})
    return out


def _section_error(bid: str, name: str, e: BaseException, agent: bool) -> str:
    """What a section of the tab that could not be built says: one sentence for the member (the exception is logged); an agent reads what failed."""
    try:
        logging.getLogger(__name__).warning("risk view of %s: section %s failed: %s: %s", bid, name,
                                            type(e).__name__, e)
    except Exception:
        pass
    return f"{type(e).__name__}: {e}"[:200] if agent else WORDS_UI["section.error"]


_SCORES_PATH = " (data/label_scores)"
_NONE_ERROR = re.compile(re.escape(WORDS["none_error"]).replace(re.escape(" ({why})"), r" \(.*\)"), re.S)


def member_words(x: Any) -> Any:
    """A sentence — or every sentence of a dict / list (a preview, a reply) — as the MEMBER reads it on the Risk tab: without the score table's file path and without the name of what failed to read it."""
    if isinstance(x, str):
        if _SCORES_PATH in x:
            x = x.replace(_SCORES_PATH, "")
        if x.startswith(WORDS["none_error"][:20]):
            x = _NONE_ERROR.sub(WORDS["none_error"].replace(" ({why})", ""), x)
        return x
    if isinstance(x, dict):
        return {k: member_words(v) for k, v in x.items()}
    if isinstance(x, list):
        return [member_words(v) for v in x]
    return x


def _limit_label(k: str) -> str:
    try:
        return str(_part("risk_ladder").WORDS_UI[f"item.{k}"])
    except Exception:
        return str(k)


_LIMIT_ERR = re.compile(r"^limits\.([a-z_]+): (.*)$", re.S)
_LIMITS_NEEDED = re.compile(r"^limits: “the app decides” needs (.+)$")


def member_errors(errs: Any) -> tuple[list[str], list[str]]:
    out: list[str] = []
    fields: list[str] = []
    rule = WORDS_UI["size.times"]
    for e in errs or []:
        e = str(e)
        m = _LIMIT_ERR.match(e)
        need = _LIMITS_NEEDED.match(e)
        if e.startswith("size.n: only with"):
            out.append(WORDS_UI["err.size_n_only"].format(rule=rule))
        elif e.startswith("size.n:"):
            out.append(WORDS_UI["err.size_n"].format(rule=rule))
            fields.append("size.n")
        elif need:
            keys = [k.strip() for k in need.group(1).split(",") if k.strip()]
            out.append(WORDS_UI["err.fill"].format(labels=", ".join(_limit_label(k) for k in keys)))
            fields += keys
        elif m and m.group(1) == "size_n" and "size_rule" in m.group(2):
            out.append(WORDS_UI["err.limit.times"].format(rule=rule, label=_limit_label("size_n")))
            fields.append("size_n")
        elif m and m.group(1) in ("confidence", "match_min"):
            k = m.group(1)
            out.append(WORDS_UI["err.limit.range"].format(label=_limit_label(k), lo="-1" if k == "confidence" else "0",
                                                          hi="1"))
            fields.append(k)
        elif m and m.group(1) == "size_n":
            out.append(WORDS_UI["err.limit.above"].format(label=_limit_label("size_n")))
            fields.append("size_n")
        elif m and m.group(1) == "budget":
            out.append(WORDS_UI["err.limit.budget"].format(label=_limit_label("budget")))
            fields.append("budget")
        else:
            out.append(member_words(e))
    return out, list(dict.fromkeys(fields))


def _share_words(v: Any) -> str:
    f = _number(v)
    if f is None:
        return "—"
    return "under 1%" if 0 < f < 0.005 else f"{f:.0%}"


def _distance_words(v: Any) -> str:
    f = _number(v)
    if f is None:
        return "—"
    return "under 0.001" if 0 < f < 0.001 else f"{f:.2g}"


def _identity_gaps(b: dict, li, sec: dict, built_fp: str, man: dict | None) -> list[dict]:
    tables = (man or {}).get("tables") if isinstance((man or {}).get("tables"), dict) else {}
    sales = tables.get("sales") if isinstance(tables.get("sales"), dict) else {}
    rows: list[dict] | None = None
    try:
        from . import grouping_check
        got = grouping_check.gaps(b, b.get("folder"))
        rows = [dict(r) for r in got if isinstance(r, dict)] if isinstance(got, list) else None
    except Exception:
        rows = None
    if rows is None:
        rows = []
        menus, cur = (tables.get(t) if isinstance(tables.get(t), dict) else {} for t in ("menus", "current_menu"))
        un, got_n = int(sales.get("unassigned") or 0), int(sales.get("assigned") or 0)
        rows.append({"what": "unassigned_sales", "n": un, "share": un / (un + got_n) if un + got_n else 0.0})
        ug, mem = int(menus.get("ungroupable") or 0), int(menus.get("members") or 0)
        rows.append({"what": "ungroupable", "n": ug, "share": ug / mem if mem else 0.0})
        rows.append({"what": "saturated", "n": 0, "share": float(_number(sales.get("saturated_share")) or 0.0)})
        nl, ln = int(cur.get("new_lines") or 0), int(cur.get("lines") or 0)
        rows.append({"what": "new_lines", "n": nl, "share": nl / ln if ln else 0.0})
        for t in ("menus", "current_menu", "sales"):
            fp = str((tables.get(t) or {}).get("fingerprint") or "") if isinstance(tables.get(t), dict) else ""
            if fp and built_fp and fp != built_fp:
                rows.append({"what": "not_applied", "n": 1, "share": 1.0, "table": t})
    if sec.get("identifiable") in ("some_venues", "no"):
        rows.append({"what": "venues", "n": 1, "share": 0.0, "identifiable": sec["identifiable"],
                     "note": str(sec.get("identifiable_note") or ""), "warn": True})
    cap = ((sec.get("grouping") or {}).get("aggregate") or {}).get("max_options")
    if cap and not any(r.get("what") == "options_capped" for r in rows):
        rows.append({"what": "options_capped", "n": int(cap), "share": 0.0})
    try:
        from . import own_lines
        own = own_lines.unplaced(b["id"])
        if isinstance(own, dict) and int(own.get("n") or 0):
            rows.append({"what": "own_unplaced", "n": int(own["n"]), "share": float(own.get("share") or 0.0)})
        if isinstance(own, dict) and int(own.get("planned") or 0) and int(own.get("total") or 0):
            rows.append({"what": "own_unconfirmed", "n": int(own["planned"]),
                         "share": int(own["planned"]) / int(own["total"])})
    except Exception:
        pass
    menus_e = tables.get("menus") if isinstance(tables.get("menus"), dict) else {}
    try:
        sp = float(_number(menus_e.get("cost_spread_p90")) or 0.0)
        if sp > float(li.cal("cost_spread_max")):
            rows.append({"what": "cost_spread", "n": 1, "share": sp, "warn": True,
                         "words": WORDS_UI["identity.gap.cost_spread"].format(x=f"{1 + sp:,.1f}")})
    except Exception:
        pass
    limits = {"unassigned_sales": "unassigned_max", "ungroupable": "ungroupable_max", "saturated": "saturated_max",
              "new_lines": "new_line_share_max"}
    out = []
    for r in rows:
        what = str(r.get("what") or "")
        n, share = int(_number(r.get("n")) or 0), float(_number(r.get("share")) or 0.0)
        if not n and not share:
            continue
        if what == "saturated" and int(menus_e.get("lines") or 0) and menus_e.get("single_lines") == menus_e["lines"]:
            continue
        key = f"identity.gap.{what}"
        if what == "venues" and r.get("identifiable"):
            key += f".{r['identifiable']}"
        words = str(r.get("words") or "")
        if not words and key in WORDS_UI:
            words = WORDS_UI[key].format(n=f"{n:,}", s=_plural(n), share=_share_words(share),
                                         note=str(r.get("note") or "—"),
                                         table=str(r.get("table") or "").replace("_", " "))
        if not words:
            continue
        warn = bool(r.get("warn")) or what == "not_applied"
        limit = _number(r.get("limit"))
        if limit is None and what in limits:
            limit = float(li.cal(limits[what]))
        if limit is not None and what in limits:
            warn = warn or share > limit
        out.append({"what": what, "n": n, "share": round(share, 4), "words": words, "warn": warn})
    return out


def identity_view(b: dict) -> dict | None:
    try:
        from . import line_items as li
        bid = (b or {}).get("id") or ""
        base = {"title": HELP["identity"]["title"], "help": "identity", "link": "instrument",
                "link_words": WORDS_UI["identity.link"]}
        rec = built = None
        try:
            from . import instrument
            rec = instrument.line_items_of(b)
            built = instrument.line_items_of(b, built=True)
        except Exception:
            rec = built = None
        if not isinstance(rec, dict) or not isinstance(rec.get("section"), dict) or not rec["section"]:
            if not li.enabled():
                return None
            return {**base, "recorded": False, "words": WORDS_UI["identity.none"], "gaps": []}
        sec = rec["section"]
        g = sec.get("grouping") or {}
        method = str(g.get("method") or "")
        lvl = li.level_in_force(sec) or {}
        key = f"identity.{method}" if f"identity.{method}" in WORDS_UI else "identity.other"
        limit = (g.get("embedding") or {}).get("threshold") if method == "embedding" else g.get("threshold")
        words = WORDS_UI[key].format(level=str(lvl.get("name") or lvl.get("menu_column") or ""),
                                     limit=f"{float(_number(limit) or 0):g}")
        within = [str(c) for c in g.get("within") or []]
        if within:
            words += WORDS_UI["identity.within"].format(cols=", ".join(within))
        sup = rec.get("support") if isinstance(rec.get("support"), dict) else li.support(sec)
        man = li.read_manifest(b.get("folder")) if b.get("folder") else None
        tables = (man or {}).get("tables") if isinstance((man or {}).get("tables"), dict) else {}
        menus = tables.get("menus") if isinstance(tables.get("menus"), dict) else {}
        sales = tables.get("sales") if isinstance(tables.get("sales"), dict) else {}
        spread = []
        if method == "features" and _number(menus.get("mean_score")) is not None and menus.get("members"):
            spread.append(WORDS_UI["identity.spread.score"].format(mean=_share_words(menus.get("mean_score")),
                                                                   p90=_share_words(menus.get("p90_score"))))
        elif method == "embedding" and _number(menus.get("mean_score")) is not None and menus.get("members"):
            spread.append(WORDS_UI["identity.spread.distance"].format(
                mean=_distance_words(menus.get("mean_score")), p90=_distance_words(menus.get("p90_score")),
                limit=_distance_words(limit)))
        if _number(menus.get("cost_spread_p90")) and float(menus["cost_spread_p90"]) > 0:
            spread.append(WORDS_UI["identity.spread.cost"].format(x=f"{1 + float(menus['cost_spread_p90']):.2g}"))
        single = None
        if int(menus.get("lines") or 0) and menus.get("single_lines") is not None:
            share = int(menus["single_lines"]) / int(menus["lines"])
            single = {"share": round(share, 4), "words": WORDS_UI["identity.single"].format(share=_share_words(share))}
        sample = None
        if int(sales.get("distinct_sale_events") or 0):
            sample = {"words": WORDS_UI["identity.sample"].format(
                rows=f"{int(sales.get('tape_rows') or sales.get('rows') or 0):,}",
                events=f"{int(sales['distinct_sale_events']):,}")}
        built_fp = str((built or {}).get("fingerprint") or rec.get("fingerprint") or "")
        relax = {"tried": 0, "rows": []}
        try:
            from . import grouping_relax
            relax = grouping_relax.relaxations(bid)
        except Exception:
            relax = {"tried": 0, "rows": []}
        tried = int(relax.get("tried") or 0)
        note = ""
        kind = li.match_kind(sec)
        if kind and kind != "same_listing":
            try:
                from . import recon
                table = recon.CALIBRATION.get("match") or {}
                top = {"group_features": ("group_hi", 0.9), "group_embedding": ("embed_hi", 0.8)}.get(kind)
                x = table.get(*top) if top else table.get(kind)
                if _number(x) is not None and float(x) < 1:
                    note = WORDS_UI["identity.match_note"].format(name=WORDS_UI["lever.match.min"], x=f"{float(x):g}")
            except Exception:
                note = ""
        return {**base, "recorded": True, "method": method, "words": words, "within": within,
                "bundling": str((sec.get("bundling") or {}).get("mode") or "none"),
                "support": {"level": str((sup or {}).get("level") or ""), "why": str((sup or {}).get("why") or "")},
                "summary": li.summary(sec), "spread": {"words": " ".join(spread)} if spread else None,
                "single": single, "sample": sample, "gaps": _identity_gaps(b, li, sec, built_fp, man),
                "relaxations": {"tried": tried,
                                "words": WORDS_UI["identity.relaxed"].format(n=tried, s=_plural(tried)) if tried
                                else "",
                                "rows": [{**r, "when": day_words(r.get("at"))} for r in relax.get("rows") or []]},
                "match_note": _identity_notes(b, note), "own": _identity_own(bid)}
    except Exception as e:
        try:
            events.emit("error", f"the Risk tab's line items could not be read: {type(e).__name__}: {e}"[:300],
                        business_id=(b or {}).get("id"))
        except Exception:
            pass
        return None


def _identity_own(bid: str) -> str:
    try:
        from . import own_lines
        own = own_lines.unplaced(bid)
        total, exact = int(own.get("total") or 0), int(own.get("exact") or 0)
        if not total:
            return ""
        if exact >= total:
            return WORDS_UI["identity.own"]
        return WORDS_UI["identity.own_some"].format(n=f"{exact:,}", total=f"{total:,}")
    except Exception:
        return ""


def _identity_notes(b: dict, note: str) -> str:
    """The block's note line: the match note, and — in mode low while the grouping is due — that nothing is done about it in this mode (the investigation proposes it)."""
    try:
        from . import grouping_relax
        if _levers(b).get("mode") == "low" and grouping_relax.facts(b).get("due"):
            return " ".join(x for x in (note, WORDS_UI["identity.low_due"]) if x)
    except Exception:
        pass
    return note


def _identity_warnings(b: dict, ident: dict | None) -> list[str]:
    out: list[str] = []
    try:
        if not isinstance(ident, dict):
            return out
        if not ident.get("recorded"):
            from . import instrument
            if instrument.line_items_required(b):
                out.append(WORDS_UI["identity.warn.required"])
            return out
        sup = ident.get("support") or {}
        if sup.get("level") == "unsupported" and sup.get("why"):
            out.append(WORDS_UI["identity.warn.unsupported"].format(why=str(sup["why"]).rstrip(".")))
        out += [g["words"] for g in ident.get("gaps") or [] if g.get("warn")]
    except Exception:
        pass
    return out


def _undo_for(journal: dict, label: str) -> dict | None:
    return next((r["undo"] for r in journal["rows"] if r["lever"] == label and r.get("undo")), None)




def _last_confidence(b: dict) -> dict | None:
    f = db.q1("SELECT request, submitted_at FROM fits WHERE business_id=? AND engine='p34' "
              "ORDER BY submitted_at DESC LIMIT 1", (b["id"],))
    if not f:
        return None
    req = _json(f["request"], {})
    if not isinstance(req, dict) or _number(req.get("confidence_correction")) is None:
        return None
    record = req.get("risk_confidence")
    stamp = (_number(record.get("sent_at")) if isinstance(record, dict) else None) or f["submitted_at"]
    try:
        return {"cc": float(req["confidence_correction"]), "at": time.strftime("%d %b %H:%M UTC", time.gmtime(stamp))}
    except (ValueError, TypeError, OverflowError, OSError):
        return None


def _cc_after_reset(b: dict) -> dict | None:
    try:
        from . import orchestrator
        d = orchestrator.fit_selectivity_of({**b, "risk_brief": None}) if b else None
        if not d or d.get("source") != "meta":
            return None
        return {"value": float(d["cc"]), "until": d.get("until"),
                "words": WORDS_UI["value.meta.at"].replace("{until}", day_words(d.get("until")) or "?"),
                "reset": WORDS_UI["value.meta.reset"]}
    except Exception:
        return None


def _cc_in_force(b: dict, lv: dict) -> dict | None:
    try:
        if lv.get("confidence") is not None:
            return None
        from . import orchestrator
        d = orchestrator.fit_selectivity_of(b)
        if not d or d.get("source") != "meta":
            return None
        return {"value": float(d["cc"]), "until": d.get("until"),
                "words": WORDS_UI["value.meta.at"].replace("{until}", day_words(d.get("until")) or "?"),
                "reset": WORDS_UI["value.meta.reset"]}
    except Exception:
        return None

def _proposal_body(body: str, summary: str) -> str:
    try:
        from . import risk_step
        lines = body.split("\n")
        lead = str(risk_step.WORDS.get("body_summary") or "")
        if len(lines) >= 2 and lead and lines[0].strip() == lead.strip() and lines[1].strip() == summary.strip():
            lines = lines[2:]
            while lines and not lines[0].strip():
                lines = lines[1:]
        return "\n".join(lines).strip()
    except Exception:
        return body

def view(b: dict, *, agent: bool = False, guest: bool = False) -> dict:
    b = b if isinstance(b, dict) else {}
    bid = b.get("id") or ""
    cur = current(bid)
    lv = _levers(b, cur)
    seq = int(cur["seq"])
    br = brief(b)
    try:
        pv = preview(b)
    except Exception as e:
        pv = _none(WORDS["none_error"].format(why=type(e).__name__))
    if not agent:
        pv = member_words(pv)
    g = None
    try:
        g = grid(b)
    except Exception:
        g = None
    g = g if isinstance(g, dict) else {}
    archived = b.get("status") == "archived" or bool(guest)
    path = f"businesses/{bid}/risk"
    ladder = hasattr(_part("risk_ladder"), "check_consent")

    def section(fn) -> dict:
        try:
            return fn()
        except Exception as e:
            return {"error": _section_error(bid, getattr(fn, "__name__", "section"), e, agent)}

    try:
        journal = _journal_view(b, lv, seq, can_undo=not archived)
    except Exception as e:
        journal = {"rows": [], "more": False, "error": _section_error(bid, "journal", e, agent)}

    def strategy() -> dict:
        opts = []
        for m in MODES:
            off = m == "auto" and not ladder
            opts.append({"id": m, "label": WORDS_UI[f"mode.{m}"], "sub": WORDS_UI[f"mode.{m}.sub"],
                         "selected": lv["mode"] == m, "disabled": bool(off or archived or agent),
                         "why": WORDS_UI["mode.auto.why"] if off else WORDS["agent_mode"] if agent else "",
                         "help": f"mode.{m}"})
        lim = lv.get("limits") if isinstance(lv.get("limits"), dict) else None
        lines = []
        if lim and ladder:
            lines = _part("risk_ladder").limits_lines(lim)
        elif lim:
            for k, lever in (("confidence", "confidence"), ("match_min", "match.min")):
                if lim.get(k) is not None:
                    lines.append(f"{lever_label(lever)}: {_num_words(lim[k])}")
        acts = []
        if hasattr(_part("risk_step"), "assess") and enabled() and not archived and not agent:
            acts.append(_action("assess", WORDS_UI["assess"], WORDS_UI["assess.tip"], "POST", f"{path}/assess"))
        return {"mode": lv["mode"], "options": opts, "limits": lim, "limits_lines": lines,
                "set": _set_words(lv, "mode"), "actions": acts, "help": "mode"}

    def evidence() -> dict:
        s = pv.get("sent") or {}
        tiers = s.get("by_tier") or {}
        total = sum(int(tiers.get(t) or 0) for t in TIERS)
        late = s.get("unsettled") if isinstance(s.get("unsettled"), dict) and not s["unsettled"].get("counted") \
            else {}
        lt = late.get("by_tier") if isinstance(late.get("by_tier"), dict) else {}
        bar = [{"id": t, "label": WORDS_UI[f"tier.{t}"], "rows": tiers.get(t),
                "share": round(int(tiers.get(t) or 0) / total, 4) if total else 0.0, "var": f"--risk-{t}",
                "text": WORDS_UI["tier.text"].format(rows=f"{int(tiers.get(t) or 0):,}", s=_plural(tiers.get(t)))
                + unsettled.apart(lt.get(t)) if tiers.get(t) is not None else WORDS["floor.unknown"],
                **({"unsettled": lt.get(t) if tiers.get(t) is not None else None} if "unsettled" in s else {})}
               for t in TIERS]
        blk = pv.get("unsettled") if isinstance(pv.get("unsettled"), dict) else None
        un = _evidence_unsettled(pv) if blk is not None else None
        acts = [_action("measure", WORDS_UI["measure"], WORDS_UI["measure.tip"], "POST", f"{path}/measure", None,
                        disabled=archived),
                _action("exact", WORDS_UI["exact"], WORDS_UI["exact.tip"], "POST", f"{path}/preview",
                        {"levers": {}, "exact": True}, disabled=archived)]
        return {"bar": bar, "help": "tiers", "floors": [{**f, "help": f"floor.{f['id']}"} for f in pv["floors"]],
                "state": ". ".join(x for x in (pv.get("said"), pv.get("warning")) if x),
                "measured": {"at": pv.get("at") or 0, "stale": bool(pv.get("stale")), "source": pv.get("source"),
                             "window_note": pv.get("window_note") or "",
                             "unscored_note": pv.get("unscored_note") or ""}, "actions": acts,
                **({"unsettled": un} if un is not None else {})}

    def confidence() -> dict:
        from . import recon
        m_step = _match_step()
        sweep, sweep_words = [], ""
        try:
            from . import fit_evidence
            last = fit_evidence.last_sweep(b)
            if last:
                sweep = [{"correction": p["correction"], "n": p["n"], "profit": p["profit"], "applied": p["applied"]}
                         for p in last["points"]]
                low = fit_evidence.standing_lower(b)
                sweep_words = fit_evidence.standing_words(low) if low else ""
        except Exception:
            sweep, sweep_words = [], ""
        fams = g.get("by_family") if isinstance(g.get("by_family"), dict) else {}
        hist = g.get("hist") if isinstance(g.get("hist"), dict) else {}
        signals = [{"id": f, "label": WORDS_UI[f"family.{f}"], "admitted": f in lv["recon"]["signals"],
                    "standard": f in recon.STANDARD, "rows": fams.get(f), "help": f"signal.{f}"}
                   for f in recon.FAMILIES]
        blank = list(lv["recon"].get("blank") or [])
        refs = []
        installed = g.get("refs") if isinstance(g.get("refs"), dict) else {}
        for k in sorted(lv.get("refs") or {}):
            on = lv["refs"][k] is not False
            had = installed.get(f"ref:{k}:") if isinstance(installed.get(f"ref:{k}:"), dict) else None
            refs.append({"id": k, "title": k, "on": on, "installed": had is not None,
                         "numbers": [{"label": WORDS_UI["tier.reference"], "value": had.get("rows")}] if had else [],
                         "verdict": "", "set": _set_words(lv, f"refs.{k}"), "help": "refs",
                         "actions": [_action(f"ref:{k}", WORDS_UI["refs.off" if on else "refs.on"],
                                             WORDS_UI["refs.off.tip" if on else "refs.on.tip"], "PUT", path,
                                             {"levers": {"refs": {k: not on}}, "base": seq},
                                             disabled=archived or (agent and not on),
                                             why=WORDS["agent_looser"] if agent and not on else "")]})
        ref_part = _part("risk_reference")
        if ref_part is not None and hasattr(ref_part, "view_refs"):
            try:
                refs = ref_part.view_refs(b, refs, lv, seq, agent=agent, ro=archived)
            except Exception:
                pass
        return {
            "model": {"value": lv.get("confidence"), "active": confidence_view(b), "own": cc_own(),
                      "last": _last_confidence(b), "in_force": _cc_in_force(b, lv),
                      "after_reset": _cc_after_reset(b),
                      "min": -1, "max": 1,
                      "step": float(CALIBRATION["confidence_step"]), "sweep": sweep, "sweep_words": sweep_words,
                      "marks": [{"at": -1, "label": "\u22121"},
                                {"at": 0, "label": "0", "words": WORDS_UI["confidence.neutral"], "neutral": True},
                                {"at": 1, "label": "+1"}],
                      "own_words": WORDS_UI["value.own"], "hint": WORDS_UI["confidence.hint"],
                      "cost": WORDS_UI["cost.model"].format(cost=WORDS_UI["cost." + _cost("confidence", bid)]),
                      "set": _set_words(lv, "confidence"), "undo": _undo_for(journal, lever_label("confidence")),
                      "help": "confidence"},
            "recon": {"on": bool(lv["recon"]["on"]), "on_help": "recon.on", "signals": signals,
                      "said": pv.get("said") or "",
                      "blank": {"methods": blank, "words": WORDS_UI["blank.words" if blank else "blank.none"],
                                "link": "data"},
                      "cost": WORDS_UI["cost.evidence"], "set": _set_words(lv, "recon.signals"),
                      "on_set": _set_words(lv, "recon.on"),
                      "undo": _undo_for(journal, lever_label("recon.signals")), "help": "recon.signals"},
            "match": {"min": lv["match"]["min"], "step": m_step, "hist": _hist(hist.get("match"), m_step),
                      "axes": _axes(_hist(hist.get("match"), m_step), "hist.x.match"),
                      "said": "", "set": _set_words(lv, "match.min"),
                      "undo": _undo_for(journal, lever_label("match.min")), "help": "match"},
            "refs": refs}

    def size() -> dict:
        part = _part("risk_size")
        sz = lv.get("size") or {}
        try:
            from . import sizing
            budget = sizing.budget_view(b)
        except Exception as e:
            budget = {"error": type(e).__name__}
        why = "" if part is not None else WORDS_UI["size.disabled"]
        liquidity = {"value": "unknown", "words": WORDS_UI["liquidity.unknown"], "help": "liquidity"}
        try:
            from . import instrument
            said = str(((instrument.current(bid) or {}).get("observations") or {}).get("sell_liquidity") or "")
            if said and said != "unknown":
                liquidity = {"value": said, "help": "liquidity",
                             "words": WORDS_UI["liquidity.known"].format(v=said.replace("_", " "))}
        except Exception:
            pass
        try:
            if part is not None:
                lam = part.lam_median(bid)
                k = _number(CALIBRATION.get("depth_k"))
                if lam is not None and k is not None and 0 < k <= 1:
                    acts = enabled() and bool(part.rule_of(b).get("stored"))
                    liquidity["words"] += " " + WORDS_UI["depth.acts" if acts else "depth.waits"].format(
                        share=f"{round(100 * k)}%", n=f"{round(lam, 1):g}", s=_plural(round(lam, 1)))
                    liquidity["depth"] = {"lam_median": lam, "depth_k": k, "acts": acts}
                if sz.get("one_lot"):
                    why = WORDS_UI["size.one_lot" if getattr(part, "scales", lambda: False)() else
                                   "size.one_lot.later"]
        except Exception:
            pass
        rule = sz.get("rule") or "p34"
        st = _set_words(lv, "size.rule")
        now = None
        if rule not in SIZE_OFFERED:
            v = value_words("size.rule", sz)
            now = {"words": WORDS_UI["size.now"].format(v=v, who=who_words(st["by_kind"], st["by"]))
                   if st["by_kind"] != "default" else WORDS_UI["size.now.plain"].format(v=v),
                   "help": f"size.{rule}" if f"size.{rule}" in HELP else "size.times"}
        return {"enabled": part is not None, "why": why,
                "rule": rule, "n": sz.get("n"), "one_lot": bool(sz.get("one_lot")),
                "options": [{"id": r, "label": WORDS_UI[f"size.{r}"], "sub": WORDS_UI[f"size.{r}.sub"],
                             "selected": rule == r, "help": f"size.{r}"}
                            for r in SIZE_OFFERED],
                "now": now, "budget": budget, "budget_help": "budget", "liquidity": liquidity,
                "set": st}

    def steps() -> list:
        part = _part("risk_transitions")
        if part is None or not hasattr(part, "list_for"):
            return []
        return list(part.list_for(b, edit=not archived, loosen=not archived and not agent))

    def expected() -> list:
        part = _part("risk_step")
        return list(part.expected(b)) if part is not None and hasattr(part, "expected") else []

    question = proposal = None
    try:
        t = db.q1("SELECT id, title FROM tasks WHERE id=? AND status='open'", (int(br.get("q") or 0),)) \
            if br.get("q") else None
        if t:
            question = {"task_id": t["id"], "title": t["title"]}
        p = _proposal(db.q1("SELECT * FROM risk_proposals WHERE business_id=? AND status IN ('filed','checking',"
                            "'asked') ORDER BY id DESC LIMIT 1", (bid,))) if seq or br else None
        if p:
            pt = db.q1("SELECT status, body FROM tasks WHERE id=?", (int(p["task_id"]),)) \
                if p.get("task_id") and p["status"] == "asked" else None
            opened = bool(pt and pt.get("status") == "open")
            summary = str(p["doc"].get("why") or "")
            proposal = {"summary": summary, "at": p.get("created_at"), "status": p["status"],
                        "kind": p.get("kind") or "", "task_id": p.get("task_id"), "open": opened,
                        "body": _proposal_body(str((pt or {}).get("body") or ""), summary) if opened else "",
                        "body_words": WORDS_UI["proposal.body"],
                        "options": [{"label": o.get("label"), "action": o.get("action"),
                                     "recommended": str(o.get("label") or "").endswith(RECOMMENDED),
                                     "help": f"option.{o.get('action')}"} for o in p["doc"].get("options") or []]}
    except Exception:
        question = proposal = None
    warnings = []
    try:
        if g.get("leak"):
            warnings.append(WORDS["review_leak"].format(cols=", ".join(str(c) for c in g["leak"][:8])))
        if g.get("error"):
            warnings.append(WORDS["none_error"].format(why=str(g["error"])[:200]))
        if lv["recon"]["on"] and _closed(b, request_part(lv)):
            warnings.append(WORDS["closed"])
        if pv.get("unscored_note"):
            warnings.append(pv["unscored_note"])
    except Exception:
        pass
    ident = identity_view(b)
    warnings += _identity_warnings(b, ident)
    if not agent:
        warnings = member_words(warnings)
    return {"seq": seq, "assessed": bool(cur["assessed"]),
            "note": _note_words(b, None if cur["assessed"] else WORDS_UI["not_assessed"]),
            "can": {"edit": not archived, "loosen": not archived and not agent, "mode": not archived and not agent},
            "words": dict(WORDS_UI), "help": _help(pv), "busy": _busy(b), "check": _live_check(bid),
            "hold": WORDS_UI["hold"] if fit_hold(b) else "", "question": question, "proposal": proposal,
            "warnings": warnings,
            "strategy": section(strategy), "evidence": section(evidence), "confidence": section(confidence),
            "size": section(size), "next": section(steps) if _part("risk_transitions") else [],
            "expected": section(expected), "calibration": [], "journal": journal,
            "identity": ident}


def _note_words(b: dict, base: str | None) -> str | None:
    out = [base] if base else []
    try:
        step = _part("risk_step")
        said = step.note_line(b) if step is not None and hasattr(step, "note_line") else ""
        if said:
            out.append(said)
        fill = _part("risk_backfill")
        said = fill.line(b) if fill is not None and enabled() else ""
        if said:
            out.append(said)
    except Exception:
        pass
    return " ".join(out) if out else None


def _busy(b: dict) -> dict | None:
    """The tab's `busy` line ({line, run_id}): the setup flow's own work (risk_step.busy) — None without it."""
    try:
        step = _part("risk_step")
        return step.busy(b) if step is not None and hasattr(step, "busy") and b.get("id") else None
    except Exception:
        return None


def _competition_part(b: dict) -> dict:
    try:
        from . import competition, competition_check
        cur = competition.current(b)
        out: dict[str, Any] = {"competition": {"mode": cur["mode"], "fingerprint": cur["fingerprint"],
                                               "complete": cur["complete"], "missing": cur["missing"]}}
        w = competition_check.wins_view(b)
        if w:
            out["we_win"] = {k: w.get(k) for k in ("sentence", "app_sentence", "share", "mode", "differs")}
        return out
    except Exception:
        return {}


def robot_view(b: dict) -> dict:
    try:
        cur = current(b["id"])
        lv = _levers(b, cur)
        try:
            pv = preview(b)
        except Exception:
            pv = _none(WORDS["none_yet"])
        from . import risk_journal
        fill = _part("risk_backfill")
        line = ""
        try:
            line = fill.line(b) if fill is not None and enabled() else ""
        except Exception:
            line = ""
        return {**({"backfill": line} if line else {}),
                "mode": lv["mode"], "assessed": bool(cur["assessed"]), "seq": cur["seq"],
                "levers_line": levers_line(lv), "levers": {k: lv[k] for k in ("confidence", "recon", "match", "refs",
                                                                              "size")},
                "may_propose": WORDS_UI[f"may.{lv['mode']}"],
                "preview": {"source": pv.get("source"), "ok": pv.get("ok"), "said": pv.get("said"),
                            "warning": pv.get("warning"), "floors": [{"id": f["id"], "have": f["have"],
                                                                      "need": f["need"], "ok": f["ok"],
                                                                      **_robot_floor(f)}
                                                                     for f in pv.get("floors") or []],
                            **_robot_unsettled(pv)},
                "journal": risk_journal.tail(b["id"]), "failed": risk_journal.failed(b["id"])[:20],
                "hold": fit_hold(b), "rule": WORDS["never_again"], **_competition_part(b)}
    except Exception as e:
        return {"mode": "ask", "levers_line": f"unavailable ({type(e).__name__})", "may_propose": "", "hold": ""}


def _evidence_unsettled(pv: dict) -> dict:
    s = pv.get("sent") if isinstance(pv.get("sent"), dict) else {}
    part = s.get("unsettled") if isinstance(s.get("unsettled"), dict) else {}
    counted, u = bool(part.get("counted")), _int(part.get("menus"))
    tip = ""
    if u:
        from .fit_window import late_tip
        of = part.get("of_menus") if counted and isinstance(part.get("of_menus"), int) else \
            _int(s.get("menus")) + (0 if counted else u)
        tip = late_tip(of, u, part.get("until") or "", counted, past=bool(part.get("past")))
    return {"block": pv.get("unsettled"), "note": unsettled_note(pv), "until": part.get("until") or "",
            "past": bool(part.get("past")), "counted": counted, "tip": tip}


def _robot_floor(f: dict) -> dict:
    u = f.get("unsettled") if isinstance(f, dict) else None
    return {"unsettled": u, "words": f.get("words") or ""} if isinstance(u, int) and u > 0 else {}


def _robot_unsettled(pv: dict) -> dict:
    try:
        blk = pv.get("unsettled") if isinstance(pv.get("unsettled"), dict) else None
        s = pv.get("sent") if isinstance(pv.get("sent"), dict) else {}
        part = s.get("unsettled") if isinstance(s.get("unsettled"), dict) else None
        if not blk or not blk.get("horizon") or part is None:
            return {}
        return {"unsettled": {"horizon": blk["horizon"], "until": part.get("until") or "",
                              "counted": bool(part.get("counted")), "rows": part.get("rows"),
                              "menus": part.get("menus"), "menus_with_outcomes": part.get("menus_with_outcomes"),
                              "note": unsettled_note(pv)}}
    except Exception:
        return {}


def robot_brief(b: dict) -> dict:
    """whoami's `risk`: {mode, levers_line, may_propose, hold} — the record in a line, no count (`hcb risk show` has the rest)."""
    try:
        lv = _levers(b) if brief(b) else _in_force(b)
        return {"mode": lv["mode"], "levers_line": levers_line(lv), "may_propose": WORDS_UI[f"may.{lv['mode']}"],
                "hold": fit_hold(b)}
    except Exception as e:
        return {"mode": "ask", "levers_line": f"unavailable ({type(e).__name__})", "may_propose": "", "hold": ""}


def robot_line(b: dict) -> str:
    try:
        if not brief(b):
            return ""
        lv = _levers(b)
        return WORDS_UI["strategy.line"].format(mode=WORDS_UI[f"mode.{lv['mode']}"], levers=levers_line(lv))
    except Exception:
        return ""


def tab_count(b: dict) -> dict | None:
    """The rail's count: an open question about the strategy — from the brief on the business's row only (no query, no file: the summary runs for every business)."""
    try:
        br = brief(b)
        if br.get("q"):
            return {"n": 1, "urgent": 1 if br.get("hold") else 0, "label": WORDS_UI["count_label"]}
    except Exception:
        pass
    return None



def tick(b: dict, event: str, **kw: Any) -> Any:
    """The record's own work at an event, then every part's `on_tick(b, event, **kw)` (a part that defines one; only while the feature is on — `enabled`)."""
    try:
        bid = (b or {}).get("id")
        if not bid:
            return None
        if event == "tick":
            now = time.time()
            if now - _ticked.get(bid, 0) < TICK_EVERY_S:
                return None
            _ticked[bid] = now
            _grouping_tick(b)
            strength_removed(b, now)
        elif event == "profile":
            _mark_scored(b)
        elif brief(b):
            from . import risk_journal
            if event == "fit":
                f = kw.get("f") or {}
                if f.get("engine") == "p34" and f.get("status") == "done":
                    picks = int(p34.selection(f).get("n_selected") or 0)
                    mid = f.get("menu_id") or (db.q1("SELECT menu_id FROM fits WHERE id=?", (f.get("id"),))
                                               or {}).get("menu_id") or f"fit:{f.get('id')}"
                    if picks or _is_verdict(f, mid, kw):
                        risk_journal.follow(bid, menu_id=mid, empty=picks == 0, picks=picks,
                                            at=f.get("submitted_at"))
                        risk_journal.write_file(b)
            elif event == "trade":
                risk_journal.follow_trades(bid)
                risk_journal.write_file(b)
        elif event == "fit":
            _grouping_follow(b, kw)
        if not enabled():
            return None
        out = None
        for part in parts():
            fn = getattr(part, "on_tick", None)
            if fn is None:
                continue
            try:
                out = fn(b, event, **kw) or out
            except Exception as e:
                events.emit("error", f"risk {part.__name__.rsplit('.', 1)[-1]} tick ({event}) failed: "
                                     f"{type(e).__name__}: {e}"[:400], business_id=bid)
        return out
    except Exception as e:
        try:
            events.emit("error", f"risk tick ({event}) failed: {type(e).__name__}: {e}"[:400],
                        business_id=(b or {}).get("id"))
        except Exception:
            pass
        return None


def _grouping_tick(b: dict) -> None:
    """The line items' own clock (grouping_relax.tick: a kept answer applied, a halted business released)."""
    try:
        from . import line_items
        if not enabled() or not line_items.enabled():
            return
        from . import grouping_relax
        grouping_relax.tick(b)
    except Exception:
        pass


def _grouping_follow(b: dict, kw: dict) -> None:
    try:
        from . import grouping_relax, risk_journal
        bid = b["id"]
        f = kw.get("f") or {}
        if f.get("engine") != "p34" or f.get("status") != "done" or not grouping_relax.has_rows(bid):
            return
        picks = int(p34.selection(f).get("n_selected") or 0)
        mid = f.get("menu_id") or f"fit:{f.get('id')}"
        if picks or _is_verdict(f, mid, kw):
            risk_journal.follow(bid, menu_id=mid, empty=picks == 0, picks=picks, at=f.get("submitted_at"),
                                lever=grouping_relax.LEVER)
            grouping_relax.on_menu(db.business(bid) or b, selected=picks > 0)
    except Exception:
        pass


def _is_verdict(f: dict, menu_id: Any, kw: dict) -> bool:
    try:
        from . import deep_step
        if p34.ended_by(f) != "complete" or deep_step.capped_too_slow(f) or p34.declined(f, 0):
            return False
        from . import menus, warmup
        m = None
        if f.get("menu_id") or not str(menu_id).startswith("fit:"):
            try:
                m = menus.get(menu_id)
            except Exception:
                m = None
        if m:
            if warmup.handles(m, f) or m.get("status") == "expired":
                return False
            if "before" in kw and not ((kw["before"] or {}).get("id") == m.get("id")):
                return False
        return True
    except Exception:
        return False


def _mark_scored(b: dict) -> None:
    """The first time a score table is seen under a stored setting that reads the scores: `scored` — sticky from then on (a table that disappears later makes the cut fail closed)."""
    stored = _norm_part(b.get("label_risk"))
    if not needs_score(stored) or stored.get("scored"):
        return
    from . import recon
    if b.get("folder") and recon.scores_path(b["folder"]) is not None:
        with db._write_lock:
            now = _norm_part((db.business(b["id"]) or {}).get("label_risk"))
            if needs_score(now) and not now.get("scored"):
                db.update_business(b["id"], label_risk=json.dumps({**now, "scored": True}, sort_keys=True))



REMOVED_REFS = ("transition:weak_off", "transition:band:%", "ladder:recon.min", "ladder-first:recon.min")
REMOVED_BY = "the app"


def _removed_part(raw: Any) -> list[str]:
    """The keys of a stored request setting (businesses.label_risk) that cut by the strength — `recon_min` above 0, `bands_off` naming a band; a `fallback` alone never cut anything — sorted."""
    try:
        v = _json(raw.decode("utf-8", "replace") if isinstance(raw, (bytes, bytearray)) else raw, None)
        if not isinstance(v, dict):
            return []
        f = _loose(v.get("recon_min"))
        return [k for k, hit in (("bands_off", bool(_listed(v.get("bands_off")))),
                                 ("recon_min", f is not None and f > 0)) if hit]
    except Exception:
        return []


def _removed_version(raw: Any) -> dict:
    out: dict[str, Any] = {}
    try:
        v = _json(raw, {})
        rc = v.get("recon") if isinstance(v, dict) and isinstance(v.get("recon"), dict) else {}
        lim = v.get("limits") if isinstance(v, dict) and isinstance(v.get("limits"), dict) else {}
        f = _loose(rc.get("min"))
        if f is not None and f > 0:
            out["recon.min"] = round(f, 2)
        bands = _listed(rc.get("bands_off"))
        if bands:
            out["recon.bands_off"] = bands
        f = _loose(lim.get("recon_min"))
        if f is not None and f > 0:
            out["limit"] = round(f, 2)
    except Exception:
        return {}
    return out


def strength_removed(b: dict, now: float | None = None, apply: bool = True) -> list[dict]:
    try:
        return _strength_removed(b, now or time.time(), apply)
    except Exception as e:
        try:
            events.emit("error", f"the risk strategy could not be cleaned of the strength levers: "
                                 f"{type(e).__name__}: {e}"[:400], business_id=(b or {}).get("id"))
        except Exception:
            pass
        return []


def _strength_removed(b: dict, now: float, apply: bool) -> list[dict]:
    from . import risk_journal
    bid = (b or {}).get("id")
    if not bid:
        return []
    raw_part = str(b.get("label_risk") or "")
    if not raw_part.strip() and not brief(b):
        return []
    out = _removed_questions(b, now, apply)
    r = db.q1("SELECT id, seq, levers FROM risk_versions WHERE business_id=? ORDER BY id DESC LIMIT 1", (bid,))
    had = _removed_version(r.get("levers")) if r else {}
    part_keys = _removed_part(raw_part)
    if not had and not part_keys:
        return out
    evidence = f"{json.dumps(had, sort_keys=True)[:200]}; stored setting {raw_part[:200]}"
    if not apply:
        return out + [{"check": "risk_strength_removed", "problem": WORDS["review_removed"], "evidence": evidence,
                       "fix": "the record written again without them, with a journal row each", "applied": False}]
    changes: list[tuple] = []
    words: dict[str, str] = {}
    if "recon.min" in had or "limit" in had or "recon_min" in part_keys:
        frm = had.get("recon.min")
        if frm is None and "recon_min" in part_keys:
            frm = _loose((_json(raw_part, {}) or {}).get("recon_min"))
        changes.append(("recon.min", "other", frm if frm is not None else 0.0, None))
        words["recon.min"] = WORDS["strength_removed"] + (" " + WORDS["limit_removed"] if "limit" in had else "")
    if "recon.bands_off" in had or "bands_off" in part_keys:
        frm = had.get("recon.bands_off") or _listed((_json(raw_part, {}) or {}).get("bands_off")) or []
        changes.append(("recon.bands_off", "other", frm, None))
        words["recon.bands_off"] = WORDS["bands_removed"]
    fresh = db.business(bid) or b
    if r and had:
        cur = current(bid)
        lv = _levers(fresh, cur)
        ver = None
        for _attempt in (0, 1):
            try:
                cur = current(bid)
                lv = _levers(db.business(bid) or fresh, cur)
                ver = _write(db.business(bid) or fresh, lv, lv, [], start_seq=cur["seq"], source="app",
                             by=REMOVED_BY, why=WORDS["strength_removed"], cause="removed",
                             costs={lever: "full_fit" for lever, *_ in changes})
                break
            except Conflict:
                continue
        if ver is None:
            return out
        for lever, way, frm, to in changes:
            risk_journal.add(bid, version_id=ver["id"], prev_version_id=cur.get("id"), who_kind="app",
                             who=REMOVED_BY, lever=lever, frm=frm, to=to, direction=way, cause="removed",
                             evidence=words[lever], cost="full_fit")
        what = change_words(changes)
        events.emit("supervisor", WORDS["event_removed"].format(seq=ver["seq"], what=what), business_id=bid)
    else:
        cur = current(bid)
        clean = _norm_part(raw_part)
        with db._write_lock:
            db.update_business(bid, label_risk=json.dumps(clean, sort_keys=True) if clean else "")
        for lever, way, frm, to in changes:
            risk_journal.add(bid, version_id=None, prev_version_id=cur.get("id"), who_kind="app", who=REMOVED_BY,
                             lever=lever, frm=frm, to=to, direction=way, cause="removed", evidence=words[lever],
                             cost="full_fit")
        what = change_words(changes)
        events.emit("supervisor", WORDS["event_removed"].format(seq=cur["seq"], what=what), business_id=bid)
    db.merge_meta(bid, p34_context_refresh={"at": now, "by": REMOVED_BY,
                                            "why": ("the risk strategy changed: " + WORDS["strength_removed"])[:300]})
    risk_journal.write_file(db.business(bid) or fresh)
    events.state(bid, SIGNAL)
    return out + [{"check": "risk_strength_removed", "problem": WORDS["review_removed"], "evidence": evidence,
                   "fix": "wrote the record again without them, with a journal row each", "applied": True}]


def _removed_questions(b: dict, now: float, apply: bool) -> list[dict]:
    """The open `risk` questions that offer a removed lever (REMOVED_REFS) — withdrawn (`strength_removed`)."""
    bid = b["id"]
    likes = " OR ".join("COALESCE(ref,'') LIKE ?" for _ in REMOVED_REFS)
    rows = db.q(f"SELECT id, COALESCE(ref,'') ref FROM tasks WHERE business_id=? AND list='question' AND category=? "
                f"AND status='open' AND ({likes}) ORDER BY id", (bid, CATEGORY, *REMOVED_REFS))
    if not rows:
        return []
    out = [{"check": "risk_question_removed", "problem": WORDS["review_question_removed"].format(tid=r["id"]),
            "evidence": f"ref {r['ref']}", "fix": "withdrew the question with the app's note, nothing changed",
            "applied": bool(apply)} for r in rows]
    if not apply:
        return out
    for r in rows:
        db.x("UPDATE tasks SET status='dismissed', answer=?, updated_at=? WHERE id=? AND status='open'",
             (WORDS["question_removed"], now, r["id"]))
        db.x("UPDATE risk_proposals SET status='superseded', answer=?, decided_at=? WHERE task_id=? AND "
             "status='asked'", (WORDS["question_removed"][:400], now, r["id"]))
    _q_sync(bid)
    tids = ", #".join(str(r["id"]) for r in rows)
    events.emit("supervisor", f"risk question #{tids} withdrawn: {WORDS['question_removed']}", business_id=bid)
    if any(r["ref"].startswith("ladder-first:") for r in rows):
        from . import orchestrator
        cur = db.business(bid) or b
        if cur.get("status") == "needs_user" and not orchestrator.open_main_question(bid):
            orchestrator.set_status(bid, "running")
    try:
        db.notify(bid, "info", WORDS["questions_notice"].format(name=b.get("name") or bid, tids="#" + tids))
    except Exception:
        pass
    events.state(bid, "tasks")
    events.state(bid, SIGNAL)
    return out


def _cmd_show(ctx: dict, body: Any) -> dict:
    """`hcb risk show`: the record as a robot reads it (a read: open to every run)."""
    from .agent_api import _b
    return robot_view(_b(ctx))


def register_agent_commands() -> None:
    from .agent_api import HANDLERS, handler
    if "risk_show" not in HANDLERS:
        handler("risk_show")(_cmd_show)


_routed: set[int] = set()


def register_routes(app: Any) -> None:
    """The routes of the record and of every part that has a `router`, and the robots' commands (app.py, once)."""
    if id(app) not in _routed:
        _routed.add(id(app))
        app.include_router(router)
        for part in parts():
            if getattr(part, "router", None) is not None:
                app.include_router(part.router)
    register_agent_commands()
    for part in parts():
        fn = getattr(part, "register_agent_commands", None)
        if fn is not None:
            fn()


def command_refusal(cmd: str, body: Any, ctx: dict) -> str | None:
    for part in parts():
        fn = getattr(part, "command_refusal", None)
        if fn is None:
            continue
        try:
            why = fn(cmd, body, ctx)
        except Exception:
            why = None
        if why:
            return why
    return None


def screen(b: dict) -> dict | None:
    """The state review's `risk`: {mode, assessed, levers_line, hold, question, open_steps}."""
    br = brief(b)
    if not br:
        return {"mode": "ask", "assessed": False, "levers_line": WORDS_UI["line.default"], "hold": "", "question": 0,
                "open_steps": 0}
    lv = _levers(b)
    n = db.q1("SELECT COUNT(*) n FROM risk_journal WHERE business_id=? AND verdict='' AND cause LIKE 'ladder%'",
              (b["id"],)) or {}
    return {"mode": lv["mode"], "assessed": bool(br.get("assessed")), "levers_line": levers_line(lv),
            "hold": fit_hold(b), "question": int(br.get("q") or 0), "open_steps": int(n.get("n") or 0)}


def review(b: dict, now: float, apply: bool) -> list[dict]:
    """The state review's findings about the record (reconcile.check_risk): [{check, problem, evidence, fix, applied}]."""
    out: list[dict] = strength_removed(b, now, apply)
    bid = b["id"]
    if apply and out:
        b = db.business(bid) or b
    cur = current(bid)
    stored = _norm_part(b.get("label_risk"))
    if cur["seq"]:
        lv = _levers(b, cur)
        want = request_part(lv, b)
        have = dict(stored)
        want_brief = _brief_of(lv, seq=cur["seq"], assessed=cur["assessed"], at=cur["created_at"], old=brief(b))
        if have != want or brief(b) != want_brief:
            lower = have != want and float(want.get("match_min") or 0) < float(have.get("match_min") or 0) - 1e-9
            if apply:
                if lower:
                    db.update_business(bid, risk_brief=json.dumps(want_brief, sort_keys=True))
                else:
                    db.update_business(bid, label_risk=json.dumps(want, sort_keys=True) if want else "",
                                       risk_brief=json.dumps(want_brief, sort_keys=True))
                    if have != want:
                        db.merge_meta(bid, p34_context_refresh={"at": now, "by": "the state review",
                                                                "why": WORDS["review_projection"]})
            if lower:
                out.append({"check": "risk_projection_tighter", "problem": WORDS["review_tighter"],
                            "evidence": f"version {cur['seq']}: stored {json.dumps(have, sort_keys=True)[:200]}, the "
                                        f"version says {json.dumps(want, sort_keys=True)[:200]}",
                            "fix": "report only: the stored setting stays (it is the more careful one) until the "
                                   "member changes it on the Risk tab", "applied": False})
            else:
                out.append({"check": "risk_projection", "problem": WORDS["review_projection"],
                            "evidence": f"version {cur['seq']}: stored {json.dumps(have, sort_keys=True)[:200]}, the "
                                        f"version says {json.dumps(want, sort_keys=True)[:200]}",
                            "fix": "rewrote the stored setting from the newest version", "applied": bool(apply)})
        consented = isinstance((b.get("meta") or {}).get("risk_consent"), dict)
        if lv["mode"] == "auto" and not (isinstance(lv.get("limits"), dict) and lv["limits"] and consented):
            done = False
            if apply:
                try:
                    lv2 = copy.deepcopy(lv)
                    lv2["mode"] = "ask"
                    _write(b, lv, lv2, [("mode", "other", "auto", "ask")], start_seq=cur["seq"], source="app",
                           by="the state review", cause="manual", why=WORDS["review_auto"])
                    db.notify(bid, "warn", WORDS["auto_notice"].format(name=b.get("name") or bid))
                    done = True
                except Exception:
                    done = False
            out.append({"check": "risk_auto_without_limits", "problem": WORDS["review_auto"],
                        "evidence": f"version {cur['seq']}", "fix": "set the mode back to “ask me”", "applied": done})
    elif stored:
        out.append({"check": "risk_setting_without_version", "problem": WORDS["review_orphan"],
                    "evidence": json.dumps(stored, sort_keys=True)[:300],
                    "fix": "report only: it stays in force (it cuts what P34 is sent) until the member changes it "
                           "on the Risk tab", "applied": False})
    for t in db.q("SELECT id FROM tasks WHERE business_id=? AND list='question' AND category=? AND status='open'",
                  (bid, CATEGORY)):
        p = proposal_of(t["id"])
        if p and p["status"] in ("filed", "checking", "asked"):
            continue
        if apply:
            db.x("UPDATE tasks SET status='dismissed', answer=?, updated_at=? WHERE id=? AND status='open'",
                 (WORDS["note_closed"], now, t["id"]))
            _q_sync(bid)
            events.state(bid, "tasks")
        out.append({"check": "risk_question_orphan", "problem": WORDS["review_question"].format(tid=t["id"]),
                    "evidence": f"proposal {(p or {}).get('id') or 'none'}: {(p or {}).get('status') or 'gone'}",
                    "fix": "put the question away", "applied": bool(apply)})
    for r in db.q("SELECT p.* FROM risk_proposals p LEFT JOIN tasks t ON t.id=p.task_id WHERE p.business_id=? AND "
                  "p.status='asked' AND (t.id IS NULL OR t.status IN ('done', 'dismissed'))", (bid,)):
        if apply:
            _put_away(b, _proposal(r), "the state review")
        out.append({"check": "risk_proposal_put_away", "problem": WORDS["review_put_away"].format(pid=r["id"]),
                    "evidence": f"question #{r.get('task_id')}", "fix": "decided the proposal as “keep”",
                    "applied": bool(apply)})
    fresh = db.business(bid) or b
    br = brief(fresh)
    q, hold = _q_of(bid)
    if (int(br.get("q") or 0), bool(br.get("hold"))) != (q, hold):
        if apply:
            _q_sync(bid)
            events.state(bid, SIGNAL)
        out.append({"check": "risk_brief_question", "problem": WORDS["review_brief"],
                    "evidence": f"the brief says question #{int(br.get('q') or 0)}"
                                f"{' (holding)' if br.get('hold') else ''}; open: #{q}{' (holding)' if hold else ''}",
                    "fix": "set the count from the open questions", "applied": bool(apply)})
    worker = _answers.get(bid)
    if not (worker is not None and worker.is_alive()):
        for r in db.q("SELECT id, task_id FROM risk_proposals WHERE business_id=? AND status='applying' AND "
                      "COALESCE(decided_at, 0)<?", (bid, now - 60)):
            out.append({"check": "risk_answer_unapplied", "problem": WORDS["review_unapplied"].format(
                tid=r.get("task_id")), "evidence": f"proposal {r['id']}", "fix": "applying it now",
                "applied": bool(apply)})
        if apply and any(f["check"] == "risk_answer_unapplied" for f in out):
            resume_answers(bid)
    lv = _levers(b, cur)
    if lv["recon"]["on"] and _closed(b, request_part(lv)):
        told = (b.get("meta") or {}).get("risk_closed_told")
        if apply and not told:
            db.notify(bid, "warn", WORDS["closed_notice"].format(name=b.get("name") or bid))
            db.merge_meta(bid, risk_closed_told={"at": now})
        out.append({"check": "risk_scores_missing", "problem": WORDS["review_closed"],
                    "evidence": f"setting {json.dumps(stored, sort_keys=True)[:200]}; no data/label_scores table",
                    "fix": "told the member once: the cut fails closed (no reconstructed outcome is sent) until the "
                           "robot scores the outcomes again (`hcb recon score`)", "applied": bool(apply and not told)})
    elif (b.get("meta") or {}).get("risk_closed_told") and apply:
        db.merge_meta(bid, risk_closed_told=None)
    g = grid(b) if (cur["seq"] or stored) else None
    if isinstance(g, dict):
        no_score, spec = int(g.get("no_score") or 0), int(g.get("spec_labelled") or 0)
        if stored.get("match_min") and spec \
                and no_score / spec > float(CALIBRATION["no_score_refuse"]):
            out.append({"check": "risk_unscored", "problem": WORDS["review_unscored"].format(
                share=f"{no_score / spec:.0%}"), "evidence": f"{no_score:,} of {spec:,} reconstructed outcomes",
                "fix": "report only: the robot scores them (`hcb recon score`); until then each reads the default "
                       "match", "applied": False})
        if g.get("leak"):
            out.append({"check": "risk_evidence_leak", "problem": WORDS["review_leak"].format(
                cols=", ".join(str(c) for c in g["leak"][:8])), "evidence": "the data profile's column check",
                "fix": "report only: the robot moves them to data/label_scores (the labels report refuses them)",
                "applied": False})
    for p in db.q("SELECT id, created_at FROM risk_proposals WHERE business_id=? AND status='checking' AND "
                  "created_at<?", (bid, now - PROPOSAL_STUCK_S)):
        if apply:
            db.x("UPDATE risk_proposals SET status='refused', answer=?, decided_at=? WHERE id=? AND status='checking'",
                 (WORDS["review_stuck"], now, p["id"]))
        out.append({"check": "risk_proposal_stuck", "problem": WORDS["review_stuck"],
                    "evidence": f"proposal {p['id']}, filed {day_words(p['created_at'])}",
                    "fix": "ended it as refused: the robot may propose again", "applied": bool(apply)})
    for part in parts():
        fn = getattr(part, "review", None)
        if fn is None:
            continue
        try:
            out.extend(fn(b, now, apply) or [])
        except Exception as e:
            out.append({"check": "risk_review_failed", "problem": f"{part.__name__.rsplit('.', 1)[-1]}: "
                        f"{type(e).__name__}: {e}"[:300], "evidence": "", "fix": "report only", "applied": False})
    try:
        from . import grouping_relax
        out.extend(grouping_relax.review(b, now, apply) or [])
    except Exception:
        pass
    return out



router = APIRouter()


def _biz(bid: str) -> dict:
    b = db.business(bid)
    if not b:
        raise HTTPException(404, "unknown business")
    return b


def _who(request: Any) -> tuple[str, str, bool]:
    c = caller.of(request)
    return c["label"], ("agent" if c["agent"] else "member"), bool(c["agent"])


def is_guest(request: Any) -> bool:
    """A guest of a shared app looks at the page (app_access.viewer) — never the member."""
    try:
        from . import app_access
        return bool(app_access.viewer(request).get("guest"))
    except Exception:
        return False


def refuse_guest(request: Any) -> None:
    if is_guest(request):
        raise HTTPException(403, WORDS["guest"])


def _body(body: Any) -> dict:
    if not isinstance(body, dict):
        raise HTTPException(422, {"errors": [WORDS["body"]]})
    return body


def _base_of(body: dict) -> int:
    base = body.get("base")
    if isinstance(base, bool) or not isinstance(base, int) or base < 0:
        raise HTTPException(422, {"errors": [WORDS["base"]]})
    return base


def _store_reply(b: dict, out: dict, agent: bool, guest: bool = False) -> dict:
    said = (lambda x: x) if agent else member_words
    if out["status"] == "refused":
        raise HTTPException(422, said({"errors": [out.get("why") or WORDS["not_counted"]],
                                       "preview": out.get("preview")}))
    return {"status": out["status"], "said": said(out.get("said") or ""), "warning": said(out.get("warning") or ""),
            "check": out.get("check"), "preview": said(out.get("preview")),
            "view": view(db.business(b["id"]) or b, agent=agent, guest=guest)}


def _errors_for(errs: list[str], agent: bool) -> dict:
    if agent:
        return {"errors": list(errs)}
    said, fields = member_errors(errs)
    return {"errors": said, "fields": fields}


def _guarded(fn, agent: bool = True) -> dict:
    try:
        return fn()
    except Invalid as e:
        raise HTTPException(422, _errors_for(e.errors, agent)) from None
    except Conflict as e:
        raise HTTPException(409, str(e) or WORDS["conflict"]) from None
    except Forbidden as e:
        raise HTTPException(403, e.words) from None


def _cost_words(cmp: dict, bid: str) -> str:
    levers_ = [*cmp["looser"], *cmp["tighter"], *cmp["other"]]
    order = ("rebuild", "full_fit", "reselect", "none")
    costs = {_cost(x, bid) for x in levers_} or {"none"}
    return WORDS_UI["cost." + next(c for c in order if c in costs)]


@router.get("/api/businesses/{bid}/risk")
def get_risk(bid: str, request: Request = None):
    return view(_biz(bid), agent=_who(request)[2], guest=is_guest(request))


@router.put("/api/businesses/{bid}/risk")
def put_risk(bid: str, body: Any = Body(default=None), request: Request = None):
    """Change levers: {levers: <partial>, base: seq, check?: id, confirm?: bool, why?: str, consent?: 1}."""
    from . import archive
    b = _biz(bid)
    refuse_guest(request)
    archive.refuse_if_archived(b, WORDS["archived"])
    body = _body(body)
    who, source, agent = _who(request)
    base = _base_of(body)
    if not isinstance(body.get("levers"), dict):
        raise HTTPException(422, {"errors": ["levers: an object (the levers to change)"]})
    levers_ = body["levers"]
    consent = False
    ladder = _part("risk_ladder")
    if hasattr(ladder, "check_consent") and (levers_.get("mode") == "auto" or "limits" in levers_):
        ladder.check_consent(b, body, who)
        consent = body.get("consent") in (1, True) and not agent
        if isinstance(levers_.get("limits"), dict):
            stamps = ("version", "at", "by")
            rest = {k: v for k, v in levers_["limits"].items() if k not in stamps}
            now_lv = _levers(b)
            was = now_lv.get("limits")
            was = was if isinstance(was, dict) and now_lv.get("mode") == "auto" \
                and levers_.get("mode") in (None, "auto") else None
            same = False
            if was is not None:
                norm = _limits_of(rest, [])
                same = norm is not None and {k: v for k, v in norm.items() if v is not None} == \
                    {k: v for k, v in was.items() if k not in stamps and v is not None}
            levers_ = {**levers_, "limits": dict(was) if same and was else
                       {**rest, "version": ladder.CONSENT_VERSION, "at": time.time(), "by": who}}
    out = _guarded(lambda: store(b, levers_, source=source, by=who, why=str(body.get("why") or "")[:1000],
                                 base=base, check=str(body["check"]) if body.get("check") else None,
                                 confirm=body.get("confirm") is True and not agent, consent=consent), agent)
    return _store_reply(b, out, agent)


@router.post("/api/businesses/{bid}/risk/preview")
def post_preview(bid: str, body: Any = Body(default=None), request: Request = None):
    b = _biz(bid)
    body = _body(body if body is not None else {})
    old = _levers(b)
    new, errs = norm_levers(body.get("levers") if body.get("levers") is not None else {}, base=old)
    agent = _who(request)[2]
    if errs or not isinstance(body.get("levers", {}), dict):
        raise HTTPException(422, _errors_for(errs or ["levers: an object"], agent))
    chk = None
    if body.get("exact") is True:
        from . import archive
        archive.refuse_if_archived(b, WORDS["archived"])
        st = _guarded(lambda: check_start(b, [{"levers": new}], purpose="preview"))
        chk = {"id": st["id"], "status": st["status"]}
    pv = preview(b, new)
    if not agent:
        pv = member_words(pv)
    cmp = compare(old, new)
    return {"preview": pv, "compare": cmp, "cost": _cost_words(cmp, bid), "warning": pv.get("warning") or "",
            "check": chk}


@router.get("/api/businesses/{bid}/risk/check/{check_id}")
def get_check(bid: str, check_id: str, request: Request = None):
    b = _biz(bid)
    job = check_get(bid, check_id)
    if job is None:
        raise HTTPException(404, WORDS["check.unknown"])
    pv = job["previews"][0] if job["previews"] else None
    if pv is not None and not _who(request)[2]:
        pv = member_words(pv)
    cmp = compare(_levers(b), job["levers"][0]) if job["levers"] else None
    return {"id": job["id"], "status": job["status"], "words": job["words"], "preview": pv, "compare": cmp,
            "cost": _cost_words(cmp, bid) if cmp else "", "warning": (pv or {}).get("warning") or ""}


@router.post("/api/businesses/{bid}/risk/undo")
def post_undo(bid: str, body: Any = Body(default=None), request: Request = None):
    """Undo one journal row: {journal_id, base, check?, confirm?} — who may follows the direction of the undo."""
    from . import archive
    b = _biz(bid)
    refuse_guest(request)
    archive.refuse_if_archived(b, WORDS["archived"])
    body = _body(body)
    who, source, agent = _who(request)
    base = _base_of(body)
    jid = body.get("journal_id")
    if isinstance(jid, bool) or not isinstance(jid, int):
        raise HTTPException(422, {"errors": [WORDS["undo_gone"]]})
    out = _guarded(lambda: undo(b, jid, by=who, source=source, base=base,
                                check=str(body["check"]) if body.get("check") else None,
                                confirm=body.get("confirm") is True and not agent), agent)
    return _store_reply(b, out, agent)


@router.post("/api/businesses/{bid}/risk/measure")
def post_measure(bid: str, request: Request = None):
    from . import archive, profile
    b = _biz(bid)
    refuse_guest(request)
    archive.refuse_if_archived(b, WORDS["archived"])
    profile.request_scores(bid)
    started = bool(b.get("folder")) and profile.start_now(bid, b["folder"])
    return {"said": WORDS["measure_started" if started else "measure_later"], "started": bool(started),
            "view": view(db.business(bid) or b, agent=_who(request)[2], guest=is_guest(request))}


@router.get("/api/businesses/{bid}/risk/journal")
def get_journal(bid: str, before: int | None = None):
    b = _biz(bid)
    cur = current(bid)
    return _journal_view(b, _levers(b, cur), int(cur["seq"]), before=before, can_undo=b.get("status") != "archived")
