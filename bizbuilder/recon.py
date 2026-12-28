from __future__ import annotations

import math
import os
import pathlib
import threading
from typing import Any

CALIBRATION: dict[str, Any] = {
    "fallback_match": {"no_table": 1.0, "table": 0.0},
    "match": {"same_listing": 1.0, "same_product_condition": 0.9, "same_product_variant": 0.7,
              "equivalent_params": 0.7, "similar_lo": 0.3, "similar_hi": 0.6,
              "group_hi": 0.9, "group_lo": 0.5,
              "embed_hi": 0.8, "embed_lo": 0.45,
              "own": 1.0},
    "grid_match_step": 0.1,
    "qty_top": 32,
    "scores_rows_max": 5_000_000,
}
CLARITY_WORDS_GONE = ("sale_event", "sold_counter", "stock_step", "rank_drop", "review_step", "other")

FAMILIES = ("record", "events", "vanished", "comps", "custom")
STANDARD = ("record", "vanished", "comps")
MATCH_KINDS = ("same_listing", "same_product_condition", "same_product_variant", "equivalent_params", "similar",
               "group_embedding", "group_features", "own")
RANGE_KINDS = {"similar": ("similar_lo", "similar_hi"), "group_embedding": ("embed_lo", "embed_hi"),
               "group_features": ("group_lo", "group_hi")}
SCORE_COLS = ("menu", "key", "qty", "strength", "match", "family")
EVIDENCE_COLS = ("sold", "coverage", "lam", "events_n", "clarity", "share", "sellers", "sale_share", "comps_n",
                 "comps_spread", "p", "match_kind", "similarity", "opening_event_id",
                 "evidence_price", "active_ask",
                 "window_start", "window_end", "market_units", "units_ours", "units_cap", "units_dump",
                 "units_equalize", "units_preserve", "profit_dump", "profit_equalize", "profit_preserve",
                 "competitors_t0", "competitors_mean", "window_coverage", "units_per_event")
EVIDENCE_EXTRA = ("item",)
RESERVED_COLS = frozenset({"strength", "match", "family", "own_listing", "vanished_sale", *EVIDENCE_COLS})
LEAK_REFUSED = frozenset({"strength", "sold", "lam", "events_n", "sale_share", "comps_n", "comps_spread",
                          "match_kind", "evidence_price", "active_ask", "opening_event_id", "own_listing", "vanished_sale",
                          "window_start", "window_end", "market_units", "units_ours", "units_cap", "units_dump",
                          "units_equalize", "units_preserve", "profit_dump", "profit_equalize", "profit_preserve",
                          "competitors_mean", "window_coverage"})
LEAK_PREFIX = "li_"
REPLAY_COLS = frozenset({"evidence_price", "active_ask", "opening_event_id", "own_listing", "vanished_sale"})


def leak_name(column: Any) -> bool:
    c = str(column).strip().lower()
    return c in RESERVED_COLS or c.startswith(LEAK_PREFIX)


def leak_refused(column: Any) -> bool:
    """… and of those, the names that are REFUSED (the labels report): LEAK_REFUSED and the kit's (`li_…`)."""
    c = str(column).strip().lower()
    return c in LEAK_REFUSED or c.startswith(LEAK_PREFIX)

SCORES_NAME = "label_scores"
SCORE_SUFFIXES = (".parquet", ".csv")
SOURCE_SUFFIXES = (".parquet", ".csv", ".jsonl")
OUT_COLS = ("menu", "key", "qty", "strength", "match", "family", "method", "p", "coverage", "lam",
            "market_units", "units_ours",
            "evidence_price", "active_ask", "vanished_sale", "own_listing")
BASE_LONG = "long.asset"
SAMPLES = ("research", "samples")
P34_TABLES = ("menus", "sales", "current_menu", "catalog")
LEAK_TABLES = ("menus", "current_menu", "sales")
TABLE_SUFFIXES = (".parquet", ".csv", ".jsonl", ".json")
NEVER_DIRS = ("trades", "ledger", "memory")
BATCH = 65536
ERRORS_MAX = 20
POISSON_TERMS = 4096
POISSON_GONE = 2.0 ** -55
UNITS_MAX = 2.0 ** 62
JSON_HEAD_BYTES = 1 << 20
JSON_HEAD_ROWS = 1000
_UNITS = 10_000

WORDS = {
    "run": "only a robot run (or a scheduler's script of this business) writes the score table — `--sample` scores "
           "without writing",
    "leak": ("{table} has the column{s} {cols}: evidence and scores go in their own files — a column of {table} is "
             "sent to P34 as a feature, and one of these is nearly the outcome. Keep the evidence in a file of its own "
             "(research/…), score it with `hcb recon score`, and remove the column{s} (a real feature that only shares "
             "the name: rename it)"),
    "leak_maybe": ("{table} has the column{s} {cols} — also the name{s} of evidence fields of `hcb recon score`. A "
                   "real feature of that name stays as it is; evidence or scores go in a file of their own "
                   "(research/…): a column of {table} is sent to P34 as a feature"),
    "leak_unread": "{file} could not be read, so it was not checked for evidence or score columns",
    "leak_untold": ("{file} was not checked for evidence or score columns: a .json table this large that is not a "
                    "list of records cannot tell its columns without being loaded — write the table as parquet or "
                    "csv"),
    "not_admitted": ("row {row}: family `{family}` is not admitted for this business — {next}; `--sample` scores "
                     "it without writing"),
    "admit_next": ("report the labels without those rows when other outcomes are left, then end this run with `hcb "
                   "done` and say which family you built: the risk strategy run proposes it"),
    "would_lose": ("{file} does not carry {n} outcome{s} that data/menus still holds and {table} scores now: this "
                   "command REPLACES the score table with the file's rows — they would read as unscored. The evidence "
                   "file must hold EVERY reconstructed row (add the new rows to it and score the whole file); "
                   "`--replace` writes it all the same"),
    "note_written": "Scored {rows} row{s} → {path}. The outcomes themselves are untouched: the app sums the "
                    "competition columns and checks them (data/label_scores.meta.json) — `hcb labels report` names "
                    "what does not hold.",
    "note_sample": "Scored {rows} row{s}; nothing was written (--sample).",
    "event": "reconstruction scores: {rows} row{s} → {path}{wins}",
    "event_wins": " — {sentence}",
    "findings": "the competition numbers: {n} finding{s} (`hcb labels report` refuses them once the competition "
                "section is recorded): {first}",
}

FAMILY_WORDS = {
    "record": "the item's own sale record — needs nothing more",
    "events": "countable sale signals (rank drops, stock-counter steps, sold counters, review steps): `units_ours` "
              "(our expected units in the window under the competition mode), or `events_n` × `units_per_event` × "
              "`share` — every number stated with its source in the labels report's signal_model",
    "vanished": "a listing present then absent on a working feed, including the original offer. Infer demand at "
                "its last posted price (evidence_price) unless venue facts say otherwise. Compare the ask in force "
                "at the time (active_ask for repricing). For one listing sale_share is optional. Leave it blank "
                "when unknown. Use the competition model for aggregate volume.",
    "comps": "recorded sales of equivalent items: `units_ours` (the comparable sales in the window × our share under "
             "the competition mode) with `market_units`",
    "custom": "a formula the app does not know: `units_ours`, or `p` (the probability that the row's verdict holds)",
}

_lock = threading.Lock()
_families_cache: dict[str, tuple] = {}
_score_gate = threading.Lock()


OVERRIDE_NAME = "risk_calibration.json"
PROPOSED_NAME = "risk_calibration.proposed.json"
OVERRIDE_BYTES_MAX = 1 << 20


class _Log:
    """The module's log lines (logging is imported when one is written: the module's top stays as small as it is)."""

    @staticmethod
    def warning(msg: str, *args: Any) -> None:
        import logging
        logging.getLogger(__name__).warning(msg, *args)


_log = _Log()


def override_path() -> pathlib.Path:
    """<HCB_HOME>/risk_calibration.json — the home from the environment (config.HOME's rule, restated: this module never imports the app)."""
    home = os.environ.get("HCB_HOME")
    if not home:
        ws = pathlib.Path(os.environ.get("HCB_WORKSPACE", "/workspace"))
        on_vm = (ws / ".p34_api_key").exists() or os.environ.get("HCB_EDITION") == "cloud"
        home = str(ws / ".business-builder") if on_vm else str(pathlib.Path.home() / ".hyperc-business")
    return pathlib.Path(home) / OVERRIDE_NAME


def read_override(path: Any = None) -> dict:
    import json
    try:
        p = pathlib.Path(path) if path is not None else override_path()
        if p.is_symlink() or not p.is_file():
            return {}
        if p.stat().st_size > OVERRIDE_BYTES_MAX:
            _log.warning("risk calibration: %s is too large — ignored", p)
            return {}
        data = json.loads(p.read_text(encoding="utf-8"))
    except Exception as e:
        _log.warning("risk calibration: the override file could not be read (%s) — ignored", e)
        return {}
    if not isinstance(data, dict):
        _log.warning("risk calibration: the override file is not an object — ignored")
        return {}
    out = {}
    for part, values in data.items():
        if part in ("recon", "risk") and isinstance(values, dict):
            out[part] = values
        elif part == "grouping" and isinstance(values, dict):
            continue
        else:
            _log.warning("risk calibration: `%s` is not a part of the override file (recon, risk) — ignored", part)
    return out


def _number(v: Any) -> bool:
    try:
        return isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v)
    except OverflowError:
        return False


_INF = math.inf
_UNIT = (False, 0.0, 1.0, False)
_STEP = (False, 0.0, 1.0, True)
_ABOVE0 = (False, 0.0, _INF, True)
_FROM0 = (False, 0.0, _INF, False)
_COUNT = (True, 1, _INF, False)
_COUNT0 = (True, 0, _INF, False)
_SIZE_RULES = ("min_lot", "times", "p34")
_RULES: dict[str, dict[str, Any]] = {
    "recon": {"fallback_match": _UNIT, "match": _UNIT, "grid_match_step": _STEP, "qty_top": _COUNT,
              "scores_rows_max": _COUNT},
    "risk": {"cc_own": (False, -1.0, 1.0, False), "confidence_step": _STEP,
             "notch_match": _STEP, "notch_max": _COUNT0, "ladder_gain": _FROM0,
             "ladder_menus_between": _COUNT0, "ladder_trial_menus": _COUNT, "plentiful_rows": _COUNT,
             "plentiful_menus": _COUNT, "own_compared_min": _COUNT, "depth_k": (False, 0.0, 1.0, True), "size_steps": "size_steps",
             "size_up_settled": _COUNT, "paths_min": _COUNT, "paths_sample_rows_min": _COUNT, "no_score_warn": _UNIT,
             "no_score_refuse": _UNIT, "exact_cache_s": _COUNT0, "check_timeout_s": _COUNT, "propose_wait_s": _COUNT0,
             "ref_features": _UNIT, "ref_neighbours": _UNIT, "ref_cosine": _UNIT, "ref_trades_min": _COUNT,
             "ref_sample_items": _COUNT, "ref_sample_docs": _COUNT, "ref_dimensions": _COUNT,
             "backfill_per_day": _COUNT0, "backfill_quiet_s": _COUNT0, "backfill_runs_max": _COUNT,
             "backfill_run_credits": _FROM0, "backfill_flight_max_s": _COUNT},
}


def _like(default: Any, v: Any) -> tuple[bool, Any]:
    """`v` in the shape of the default it replaces: (True, the value to keep) or (False, None)."""
    if default is None:
        return (True, v) if v is None or _number(v) else (False, None)
    if isinstance(default, bool):
        return (True, v) if isinstance(v, bool) else (False, None)
    if isinstance(default, int):
        return (True, int(v)) if _number(v) and float(v).is_integer() else (False, None)
    if isinstance(default, float):
        return (True, float(v)) if _number(v) else (False, None)
    if isinstance(default, str):
        return (True, v) if isinstance(v, str) else (False, None)
    if isinstance(default, (tuple, list)):
        if not isinstance(v, (tuple, list)) or not v or not default:
            return False, None
        items = []
        for x in v:
            first = default[0]
            if isinstance(first, (tuple, list)):
                if not isinstance(x, (tuple, list)) or len(x) != len(first) or not all(
                        c is None or isinstance(c, str) or _number(c) for c in x):
                    return False, None
                items.append(tuple(x))
            elif _number(x):
                items.append(x)
            else:
                return False, None
        return True, (tuple(items) if isinstance(default, tuple) else items)
    return False, None


def _ruled(rule: Any, default: Any, v: Any) -> tuple[bool, Any, str]:
    if rule is None:
        ok, val = _like(default, v)
        return ok, val, "" if ok else "has the wrong shape"
    if rule in ("edges", "size_steps"):
        ok, val = _like(default, v)
        if not ok:
            return False, None, "has the wrong shape"
        if rule == "edges":
            if len(val) < 2 or not all(0.0 <= x <= 1.0 for x in val) or not all(a < b for a, b in zip(val, val[1:])):
                return False, None, "is out of range (two or more edges, rising, within 0..1)"
            return True, val, ""
        for word, n in val:
            if word not in _SIZE_RULES or (not (_number(n) and n > 0) if word == "times" else n is not None):
                return False, None, f"is out of range (rows of [{' | '.join(_SIZE_RULES)}, n]: n above 0 for times, " \
                                    "null for the others)"
        return True, val, ""
    whole, lo, hi, lo_open = rule
    if v is None and default is None:
        return True, None, ""
    if not _number(v) or isinstance(default, (dict, list, tuple, str, bool)):
        return False, None, "has the wrong shape"
    f = float(v)
    if whole and not f.is_integer():
        return False, None, "has the wrong shape"
    if f > hi or f < lo or (lo_open and f == lo):
        top = "" if hi == _INF else f" to {hi:g}"
        return False, None, f"is out of range ({'above' if lo_open else 'from'} {lo:g}{top})"
    return True, (int(f) if whole or (isinstance(default, int) and f.is_integer()) else f), ""


def apply_override(target: dict, part: str, data: dict | None = None, *, path: Any = None) -> list[str]:
    changed: list[str] = []
    try:
        values = (read_override(path) if data is None else data).get(part)
        if not isinstance(values, dict):
            return changed
        rules = _RULES.get(part) or {}
    except Exception as e:
        _log.warning("risk calibration: the override was not applied (%s)", e)
        return changed
    for key, v in values.items():
        try:
            if key not in target:
                _log.warning("risk calibration: unknown key %s.%s — ignored", part, str(key)[:80])
                continue
            default, rule = target[key], rules.get(key)
            if isinstance(default, dict):
                if not isinstance(v, dict):
                    _log.warning("risk calibration: %s.%s wants a table — ignored", part, key)
                    continue
                for sub, sv in v.items():
                    try:
                        if sub not in default:
                            _log.warning("risk calibration: unknown key %s.%s.%s — ignored", part, key, str(sub)[:80])
                            continue
                        ok, val, why = _ruled(rule, default[sub], sv)
                        if not ok:
                            _log.warning("risk calibration: %s.%s.%s %s — ignored", part, key, sub, why)
                            continue
                        default[sub] = val
                        changed.append(f"{key}.{sub}")
                    except Exception as e:
                        _log.warning("risk calibration: %s.%s.%s could not be applied (%s) — ignored", part, key,
                                     str(sub)[:80], e)
                continue
            ok, val, why = _ruled(rule, default, v)
            if not ok:
                _log.warning("risk calibration: %s.%s %s — ignored", part, key, why)
                continue
            target[key] = val
            changed.append(str(key))
        except Exception as e:
            _log.warning("risk calibration: %s.%s could not be applied (%s) — ignored", part, str(key)[:80], e)
    return changed


apply_override(CALIBRATION, "recon")


def enabled() -> bool:
    """The risk switch as this module reads it (no app import: child-safe): environment HCB_RISK other than `off`."""
    return os.environ.get("HCB_RISK", "").strip().lower() != "off"



def _f(v: Any) -> float | None:
    """A finite number, else None (None, a blank, a word, NaN, ±inf)."""
    if isinstance(v, bool):
        return float(v)
    if isinstance(v, str):
        v = v.strip()
        if not v:
            return None
    try:
        f = float(v)
    except (TypeError, ValueError):
        return None
    return f if math.isfinite(f) else None


def _c01(v: Any) -> float:
    f = _f(v)
    return 0.0 if f is None or f < 0 else 1.0 if f > 1 else f


def _rn(x: float, units: int = _UNITS) -> float:
    """x to 1/units (4 decimals), half up — the SAME arithmetic as score_frame's columns (`_rn_col`), so a row scores the same alone and in a table."""
    return math.floor(x * units + 0.5) / units


def _rn_col(x: Any, units: int = _UNITS) -> Any:
    import numpy as np
    return np.floor(np.asarray(x, dtype="float64") * units + 0.5) / units


def strength(p: float, coverage: float = 1.0) -> float:
    """|2p − 1| × coverage, both clamped to 0..1, to 4 decimals."""
    if _f(p) is None:
        return 0.0
    return _rn(abs(2 * _c01(p) - 1) * _c01(coverage))


def _verdict_strength(p: float, coverage: float = 1.0) -> float:
    f = _f(p)
    return 0.0 if f is None or f < 0.5 else strength(f, coverage)


def _units(q: Any) -> int:
    f = _f(q)
    return 1 if f is None else int(min(UNITS_MAX, max(1, math.ceil(round(f, 6)))))


def _poisson_first(lam: float) -> int:
    return max(0, math.floor(lam - 9.0 * math.sqrt(lam) - 2.0))


def _poisson_tail(lam: float, k: int) -> float:
    """P(Poisson(lam) >= k); a k below 1 reads as 1 (a verdict needs at least one unit)."""
    k = max(1, k)
    if not lam > 0:
        return 0.0
    if lam == math.inf:
        return 1.0
    if k > POISSON_TERMS:
        return min(1.0, max(0.0, 0.5 * math.erfc((k - 0.5 - lam) / math.sqrt(2 * lam))))
    i0 = _poisson_first(lam)
    if i0 >= k:
        return 1.0
    logl = math.log(lam)
    t = -lam + i0 * logl - math.lgamma(i0 + 1.0) if i0 else -lam
    cdf = math.exp(t)
    for i in range(i0 + 1, k):
        t += logl - math.log(i)
        e = math.exp(t)
        cdf += e
        if e < POISSON_GONE and i > lam and cdf >= 0.5:
            break
    return min(1.0, max(0.0, 1.0 - cdf))


def p_events(lam: float, q: float, sold: bool = True) -> float:
    t = _poisson_tail(_f(lam) or 0.0, _units(q))
    return t if sold else 1.0 - t


def units_per_event_of(v: Any) -> float:
    """How many of the market's units one event stands for: a number 0 or above — the signal model's central number, stated with its source in the labels report (`signal_model.units_per_event`)."""
    f = _f(v)
    if f is not None and not isinstance(v, bool):
        if f < 0:
            raise ValueError("units_per_event: a number 0 or above")
        return f
    raise ValueError(WORD_GONE.format(word=str(v or "")[:40]))


WORD_GONE = ("clarity `{word}`: the app keeps no number per signal word any more — state `units_per_event` (a number, "
             "with its source and range in the labels report's signal_model) or `units_ours` "
             "(skills/outcome-paths.md, “From a signal to our sales”)")
SHARE_NEEDED = ("share: our share of the market's units under the instrument's competition mode (0..1) — or "
                "`units_ours`; the app assumes no split with the other sellers (skills/competition.md)")
LEGACY_MARKS = ("no number per signal word", "assumes no split", "no comps formula", "the app keeps no default")
WORDS_LEGACY = ("{n:,} evidence row{s} rest on a number the app no longer keeps ({first}) — scored for the item match "
                "and family only; refused once the competition section is recorded (skills/outcome-paths.md, “From a "
                "signal to our sales”)")


def _legacy(msg: str) -> bool:
    return any(m in msg for m in LEGACY_MARKS)


def clarity_of(v: Any) -> float:
    f = _f(v)
    if f is not None and not isinstance(v, bool) and not 0 <= f <= 1:
        raise ValueError("clarity: a number 0..1")
    return units_per_event_of(v)


def lam_of(events: list[tuple], sellers: float | None = None) -> float:
    """Expected own units: Σ units_per_event × our share over the events [(units_per_event, share)]."""
    total = 0.0
    for ev in events or []:
        c = units_per_event_of(ev[0])
        share = _f(ev[1]) if len(ev) > 1 else None
        if share is None:
            raise ValueError(SHARE_NEEDED)
        if not 0 <= share <= 1:
            raise ValueError("share: 0..1")
        total += c * share
    return total


def p_vanished(sale_share: float | None = None) -> float:
    """The share of vanished listings that were sales, as the robot states it (measured on the venue, or assumed with its range) — required: no default."""
    f = _f(sale_share)
    if f is None:
        raise ValueError("sale_share: the share of vanished listings that were sales (0..1), as measured or stated in "
                         "the labels report — the app keeps no default")
    return _c01(f)


def p_comps(n: int, spread: float) -> float:
    raise ValueError("comps: state `units_ours` (the comparable sales in the window × our share under the competition "
                     "mode) and `market_units` — the app keeps no comps formula")


def p_custom(p: float) -> float:
    """A custom formula's own probability, clamped (no cap: nothing selects rows by strength)."""
    return _c01(p)


def _kinds(kind: Any) -> list[str]:
    if isinstance(kind, (list, tuple, set)):
        words = [str(k) for k in kind]
    else:
        words = str(kind or "").split("|")
    return [w.strip().lower() for w in words if w and w.strip()]


def match_of(kind: str | list[str], similarity: float | None = None) -> float:
    table = CALIBRATION["match"]
    kinds = _kinds(kind)
    if not kinds:
        raise ValueError(f"match_kind: one of {', '.join(MATCH_KINDS)}")
    out = 1.0
    for k in kinds:
        if k in RANGE_KINDS:
            lo, hi = (float(table[x]) for x in RANGE_KINDS[k])
            v = lo + (hi - lo) * _c01(similarity)
        elif k in MATCH_KINDS:
            v = float(table[k])
        else:
            raise ValueError(f"match_kind `{k[:40]}`: one of {', '.join(MATCH_KINDS)}")
        out = min(out, v)
    return _rn(out)


def _blank(v: Any) -> bool:
    return v is None or (isinstance(v, float) and v != v) or (isinstance(v, str) and not v.strip())


def _flag(v: Any) -> bool | None:
    """sold: 1/0, true/false — None for anything else."""
    if isinstance(v, bool):
        return v
    f = _f(v)
    if f is not None:
        return True if f == 1 else False if f == 0 else None
    return {"true": True, "false": False}.get(str(v).strip().lower())


EVIDENCE_PRICE_WORDS = ("evidence_price: the per-unit price at which the evidence shows the sale (a completed sale's "
                        "price; a vanished listing's last posted price) — a number 0 or above, or blank when not "
                        "stated")


def _listing_key(key: Any, item: Any, menu: Any) -> bool:
    import re
    import unicodedata
    it = key_text(item)
    if not it or it == key_text(key):
        return True
    line, sep, suffix = key_text(key).rpartition("@")
    if not sep or not suffix or suffix != menu_text(menu):
        return False
    name = unicodedata.normalize("NFC", _plain_text(item).casefold())
    if re.fullmatch(r"[+-]?\d+\.0+", name):
        name = name.split(".", 1)[0].lstrip("+")
    return line == name


def own_listing(family: Any, kind: Any, key: Any, item: Any, menu: Any = None) -> bool:
    """An original-offer disappearance."""
    return (str(family or "").strip().lower() == "vanished" and not _blank(kind)
            and "same_listing" in _kinds(kind) and _listing_key(key, item, menu))


def _listing_rows(df, candidates):
    import numpy as np
    if "item" not in df.columns:
        return candidates
    if not {"key", "menu"}.issubset(df.columns):
        return np.zeros(len(df), dtype=bool)
    rows = np.flatnonzero(candidates)
    out = np.zeros(len(df), dtype=bool)
    out[rows] = [_listing_key(k, i, m) for k, i, m in zip(
        *(df[c].to_numpy()[rows] for c in ("key", "item", "menu")))]
    return out


ACTIVE_ASK_WORDS = "active_ask: the per-unit ask in force at the inferred sale, 0 or above, or blank"
NO_UNIT_WORDS = "vanished: a sold unit contradicts zero demand, zero sale share or insufficient stock"
VOLUME_WORDS = "vanished: aggregate demand needs units_ours or sale_share (0..1)"


COMP_BOUNDS = (("market_units", 0.0, None), ("units_cap", 0.0, None),
               ("units_dump", 0.0, None), ("units_equalize", 0.0, None), ("units_preserve", 0.0, None),
               ("competitors_t0", 0.0, None), ("competitors_mean", 0.0, None), ("window_coverage", 0.0, 1.0),
               ("units_per_event", 0.0, None))


def _own_units(row: dict, errs: list[str], fam: str) -> float | None:
    for c in ("units_ours", "lam"):
        if not _blank(row.get(c)):
            v = _f(row.get(c))
            if v is None or v < 0:
                errs.append(f"{c}: a number 0 or above")
                return None
            return v
    if fam != "events":
        return None
    n = _f(row.get("events_n"))
    if n is None or n < 0:
        errs.append("events: `units_ours`, or `events_n` (0 or above) + `units_per_event` + `share`")
        return None
    legacy = _blank(row.get("units_per_event"))
    upe = row.get("clarity") if legacy else row.get("units_per_event")
    try:
        c = None if _blank(upe) else clarity_of(upe) if legacy else units_per_event_of(upe)
    except ValueError as e:
        errs.append(str(e))
        return None
    if c is None:
        errs.append("units_per_event: how many of the market's units one event stands for (a number)")
        return None
    sh = _f(row.get("share"))
    if _blank(row.get("share")):
        errs.append(SHARE_NEEDED)
        return None
    if sh is None or not 0 <= sh <= 1:
        errs.append("share: 0..1")
        return None
    return n * c * sh


def score_row(row: dict, *, legacy: bool = False) -> tuple[dict | None, list[str]]:
    """One evidence row → ({strength, match, family, p, coverage, lam, evidence_price, own_listing}, []) — or (None, every error)."""
    errs: list[str] = []
    row = row if isinstance(row, dict) else {}
    fam = str(row.get("family") or "").strip().lower()
    if fam not in FAMILIES:
        errs.append(f"family: one of {', '.join(FAMILIES)}")
    for c in ("menu", "key"):
        if _blank(row.get(c)):
            errs.append(f"{c}: missing")
    qty = _f(row.get("qty"))
    if qty is None or qty <= 0:
        errs.append("qty: a number above 0")
    sold = True if _blank(row.get("sold")) else _flag(row.get("sold"))
    if sold is None:
        errs.append("sold: 1 or 0")
    ev_price = None
    if not _blank(row.get("evidence_price")):
        ev_price = _f(row.get("evidence_price"))
        if ev_price is None or ev_price < 0:
            errs.append(EVIDENCE_PRICE_WORDS)
            ev_price = None
    own = own_listing(fam, row.get("match_kind"), row.get("key"), row.get("item"), row.get("menu"))
    ask = None
    if not _blank(row.get("active_ask")):
        ask = _f(row.get("active_ask"))
        if ask is None or ask < 0:
            errs.append(ACTIVE_ASK_WORDS)
    cov = 1.0 if _blank(row.get("coverage")) else _f(row.get("coverage"))
    if cov is None or not 0 <= cov <= 1:
        errs.append("coverage: 0..1")
    m = None
    if not _blank(row.get("match")):
        m = _f(row.get("match"))
        if m is None or not 0 <= m <= 1:
            errs.append("match: 0..1")
    elif not _blank(row.get("match_kind")):
        sim = None
        if not _blank(row.get("similarity")):
            sim = _f(row.get("similarity"))
            if sim is None or not 0 <= sim <= 1:
                errs.append("similarity: 0..1")
        try:
            m = match_of(row.get("match_kind"), sim)
        except ValueError as e:
            errs.append(str(e))
    elif fam == "record":
        m = 1.0
    else:
        errs.append("match: `match` (0..1) or `match_kind`")
    if fam in ("events", "custom") and _blank(row.get("method")):
        errs.append(f"method: the labels report's method id (required on a row of family {fam})")
    if fam != "record":
        for c, lo, hi in COMP_BOUNDS:
            if not _blank(row.get(c)):
                v = _f(row.get(c))
                if v is None or v < lo or (hi is not None and v > hi):
                    errs.append(f"{c}: a number {lo:g}{f'..{hi:g}' if hi is not None else ' or above'}")
        ws, we = row.get("window_start"), row.get("window_end")
        if not (_blank(ws) and _blank(we)):
            a, b = _f(ws), _f(we)
            if a is None or b is None or not b > a:
                errs.append("window_start, window_end: the row's selling window on the menus' clock (end after start)")
    p, lam, single = None, None, False
    cap = _f(row.get("units_cap")) if not _blank(row.get("units_cap")) else None
    if fam == "record":
        p = 1.0
    elif fam in ("events", "comps"):
        if fam == "comps" and _blank(row.get("units_ours")) and _blank(row.get("lam")):
            errs.append("comps: state `units_ours` (the comparable sales in the window × our share under the "
                        "competition mode) and `market_units` — the app keeps no comps formula")
        else:
            lam = _own_units(row, errs, fam)
    elif fam == "vanished":
        if not _blank(row.get("units_ours")) or not _blank(row.get("lam")):
            lam = _own_units(row, errs, fam)
        single = qty == 1 and (_f(row.get("market_units")) or 0) <= 1 and (lam or 0) <= 1
        if not _blank(row.get("sale_share")):
            share = _f(row.get("sale_share"))
            if share is None or not 0 <= share <= 1:
                errs.append("sale_share: 0..1")
            elif sold is not None:
                p = share if sold else 1.0 - share
        elif not single and lam is None:
            errs.append(VOLUME_WORDS)
        if single and sold and ((cap is not None and cap < qty - 1e-9)
                                or lam == 0 or _f(row.get("market_units")) == 0
                                or _f(row.get("sale_share")) == 0):
            errs.append(NO_UNIT_WORDS)
    elif fam == "custom":
        if not _blank(row.get("units_ours")):
            lam = _own_units(row, errs, fam)
        else:
            p = _f(row.get("p"))
            if p is None or not 0 <= p <= 1:
                errs.append("p: the probability that the row's verdict is right (0..1) — or `units_ours`")
    soft = [e for e in errs if _legacy(e)] if legacy else []
    if soft:
        errs = [e for e in errs if not _legacy(e)]
        lam, p = None, None
    if lam is not None and cap is not None:
        lam = min(lam, cap)
    if lam is not None and lam >= 0 and qty and qty > 0 and sold is not None:
        if fam != "vanished" or not single:
            p = p_events(lam, qty, sold)
        if cap is not None and _units(qty) > cap + 1e-9:
            p = 0.0 if sold else 1.0
    if errs:
        return None, errs
    s = _verdict_strength(p, cov)
    out = {"strength": _rn(s), "match": _rn(float(m)), "family": fam,
           "p": None if p is None else _rn(float(p), 1_000_000), "coverage": float(cov),
           "lam": None if lam is None else float(lam)}
    if ev_price is not None and sold:
        out["evidence_price"] = ev_price
    if ask is not None and sold:
        out["active_ask"] = ask
    if own and sold:
        out["own_listing"] = True
    if soft:
        out["legacy"] = soft
    return out, []



def _series(v: Any, n: int | None = None) -> Any:
    """Anything column-like as a pandas Series (a pyarrow array, a numpy array, a list, one value)."""
    import pandas as pd
    if isinstance(v, pd.Series):
        return v
    if hasattr(v, "to_pandas"):
        v = v.to_pandas()
        return v if isinstance(v, pd.Series) else pd.Series(v)
    if isinstance(v, (str, bytes)) or not hasattr(v, "__len__"):
        v = [v] * (n or 1)
    return pd.Series(v)


def _text_col(s: Any, fold: Any = None) -> Any:
    import numpy as np
    import pandas as pd
    codes, uniq = pd.factorize(_series(s), use_na_sentinel=True)
    fold = fold or key_text
    texts = np.empty(len(uniq) + 1, dtype=object)
    texts[:-1] = [fold(u) for u in uniq]
    texts[-1] = ""
    return texts[codes]


def _num_col(df: Any, col: str) -> tuple:
    import numpy as np
    import pandas as pd
    n = len(df)
    if col not in df.columns:
        return np.full(n, np.nan), np.ones(n, bool), np.zeros(n, bool)
    s = df[col]
    if pd.api.types.is_bool_dtype(s.dtype):
        return s.to_numpy(dtype="float64", na_value=np.nan), np.zeros(n, bool), np.zeros(n, bool)
    if pd.api.types.is_numeric_dtype(s.dtype):
        v = s.to_numpy(dtype="float64", na_value=np.nan)
        blank = np.isnan(v)
        bad = np.isinf(v)
        return np.where(bad, np.nan, v), blank, bad
    t = _text_col(s, _num_text)
    blank = t == ""
    v = pd.to_numeric(pd.Series(t, dtype=object), errors="coerce").to_numpy(dtype="float64", na_value=np.nan)
    v = np.where(np.isfinite(v), v, np.nan)
    return v, blank, ~blank & np.isnan(v)


def _plain_text(v: Any) -> str:
    if v is None:
        return ""
    if hasattr(v, "item") and not isinstance(v, (str, bytes)):
        try:
            v = v.item()
        except (ValueError, AttributeError):
            pass
    if isinstance(v, bool):
        return "true" if v else "false"
    if isinstance(v, float):
        if v != v:
            return ""
        if math.isfinite(v) and v.is_integer():
            return str(int(v))
        return repr(v)
    if isinstance(v, bytes):
        v = v.decode("utf-8", "replace")
    return str(v).strip()


def _num_text(v: Any) -> str:
    """A cell on its way to a number: `_plain_text`, with true / false (any case) as 1 / 0."""
    s = _plain_text(v)
    if len(s) in (4, 5):
        low = s.lower()
        return "1" if low == "true" else "0" if low == "false" else s
    return s


def _poisson_tail_col(lam: Any, k: Any) -> Any:
    """`_poisson_tail` over arrays — the same sum per row (a quantity past POISSON_TERMS row by row)."""
    import numpy as np
    lam = np.asarray(lam, dtype="float64")
    with np.errstate(invalid="ignore"):
        k = np.clip(np.nan_to_num(np.asarray(k, dtype="float64"), nan=UNITS_MAX, posinf=UNITS_MAX, neginf=1.0),
                    1.0, UNITS_MAX).astype("int64")
        pos = lam > 0
    out = np.zeros(len(lam))
    out[pos & np.isposinf(lam)] = 1.0
    pos = pos & np.isfinite(lam)
    big = pos & (k > POISSON_TERMS)
    for i in np.flatnonzero(big):
        out[i] = _poisson_tail(float(lam[i]), int(k[i]))
    idx = np.flatnonzero(pos & ~big)
    if not len(idx):
        return out
    la, kk = lam[idx], k[idx]
    first = np.maximum(0.0, np.floor(la - 9.0 * np.sqrt(la) - 2.0))
    cdf_of = np.zeros(len(idx))
    at = np.flatnonzero(first < kk)
    need = (kk[at] - first[at]).astype("int64")
    order = np.argsort(need, kind="stable")
    at, need = at[order], need[order]
    la, first = la[at], first[at]
    logl = np.log(la)
    lg = np.zeros(len(at))
    far = first > 0
    if far.any():
        uniq, inv = np.unique(first[far], return_inverse=True)
        lg[far] = np.array([math.lgamma(u + 1.0) for u in uniq.tolist()])[inv]
    t = np.where(far, -la + first * logl - lg, -la)
    cdf = np.exp(t)
    j = 1
    while True:
        done = int(np.searchsorted(need, j, side="right"))
        if done:
            cdf_of[at[:done]] = cdf[:done]
            at, need, la, first, logl, t, cdf = (a[done:] for a in (at, need, la, first, logl, t, cdf))
        if not len(at):
            break
        i = first + j
        t += logl - np.log(i)
        e = np.exp(t)
        cdf += e
        if j % 16 == 0:
            gone = (e < POISSON_GONE) & (i > la) & (cdf >= 0.5)
            if gone.any():
                cdf_of[at[gone]] = cdf[gone]
                keep = ~gone
                at, need, la, first, logl, t, cdf = (a[keep] for a in (at, need, la, first, logl, t, cdf))
        j += 1
    out[idx] = np.clip(1.0 - cdf_of, 0.0, 1.0)
    return out


def score_frame(df: Any, *, offset: int = 0, legacy: bool = False) -> tuple[Any, list[str]]:
    import numpy as np
    n = len(df)
    notes: list[tuple[int, int, str]] = []
    bad_rows = np.zeros(n, bool)
    seq = [0]

    soft_rows = np.zeros(n, bool)
    soft_first: list[str] = []

    def fail(mask: Any, msg: str) -> None:
        mask = np.asarray(mask, bool)
        seq[0] += 1
        if legacy and mask.any() and _legacy(msg):
            soft_rows[mask] = True
            if not soft_first:
                soft_first.append(msg)
            return
        if mask.any():
            bad_rows[mask] = True
            notes.extend((int(i), seq[0], msg) for i in np.flatnonzero(mask)[:ERRORS_MAX])

    def text(col: str) -> Any:
        return _text_col(df[col], _plain_text) if col in df.columns else np.full(n, "", dtype=object)

    fam = np.array([w.lower() for w in text("family")], dtype=object) if n else np.empty(0, dtype=object)
    known = np.isin(fam, FAMILIES)
    fail(~known, f"family: one of {', '.join(FAMILIES)}")
    for c in ("menu", "key"):
        fail(text(c) == "", f"{c}: missing")
    qty, _qb, _qbad = _num_col(df, "qty")
    q_ok = np.isfinite(qty) & (qty > 0)
    fail(~q_ok, "qty: a number above 0")
    sold_v, sold_blank, _sb = _num_col(df, "sold")
    sold_ok = sold_blank | (sold_v == 1) | (sold_v == 0)
    fail(~sold_ok, "sold: 1 or 0")
    sold = sold_blank | (sold_v == 1)
    cov, cov_blank, _cb = _num_col(df, "coverage")
    cov = np.where(cov_blank, 1.0, cov)
    fail(~(np.isfinite(cov) & (cov >= 0) & (cov <= 1)), "coverage: 0..1")

    m_v, m_blank, _mb = _num_col(df, "match")
    kind = np.array([w.lower() for w in text("match_kind")], dtype=object) if n else np.empty(0, dtype=object)
    sim, sim_blank, _sb2 = _num_col(df, "similarity")
    use_kind = m_blank & (kind != "")
    fail(~m_blank & ~(np.isfinite(m_v) & (m_v >= 0) & (m_v <= 1)), "match: 0..1")
    fail(use_kind & ~sim_blank & ~(np.isfinite(sim) & (sim >= 0) & (sim <= 1)), "similarity: 0..1")
    match = np.where(m_blank, np.nan, m_v)
    table = CALIBRATION["match"]
    for word in sorted(set(kind[use_kind].tolist())):
        rows = use_kind & (kind == word)
        kinds = _kinds(word)
        wrong = [k for k in kinds if k not in MATCH_KINDS]
        if wrong or not kinds:
            fail(rows, f"match_kind `{(wrong[0] if wrong else word)[:40]}`: one of {', '.join(MATCH_KINDS)}")
            continue
        base = min([float(table[k]) for k in kinds if k not in RANGE_KINDS] or [1.0])
        ranged = [k for k in kinds if k in RANGE_KINDS]
        if ranged:
            s01 = np.clip(np.where(np.isfinite(sim), sim, 0.0), 0.0, 1.0)
            m_rows = np.full(n, base)
            for k in ranged:
                k_lo, k_hi = (float(table[x]) for x in RANGE_KINDS[k])
                m_rows = np.minimum(m_rows, k_lo + (k_hi - k_lo) * s01)
            match = np.where(rows, m_rows, match)
        else:
            match = np.where(rows, base, match)
    rec = fam == "record"
    match = np.where(m_blank & ~use_kind & rec, 1.0, match)
    fail(m_blank & ~use_kind & ~rec, "match: `match` (0..1) or `match_kind`")

    ev, cu, va, co = fam == "events", fam == "custom", fam == "vanished", fam == "comps"
    built = ev | cu | va | co
    method = text("method")
    for f_, rows in (("events", ev), ("custom", cu)):
        fail(rows & (method == ""), f"method: the labels report's method id (required on a row of family {f_})")
    for c, lo, hi in COMP_BOUNDS:
        if c in df.columns:
            v, v_blank, _vb = _num_col(df, c)
            v_ok = np.isfinite(v) & (v >= lo) & ((v <= hi) if hi is not None else True)
            fail(built & ~v_blank & ~v_ok, f"{c}: a number {lo:g}{f'..{hi:g}' if hi is not None else ' or above'}")
    if "window_start" in df.columns or "window_end" in df.columns:
        ws, ws_blank, _wsb = _num_col(df, "window_start")
        we, we_blank, _web = _num_col(df, "window_end")
        fail(built & ~(ws_blank & we_blank) & ~(np.isfinite(ws) & np.isfinite(we) & (we > ws)),
             "window_start, window_end: the row's selling window on the menus' clock (end after start)")

    p = np.full(n, np.nan)
    p[rec] = 1.0
    lam = np.full(n, np.nan)
    uo, uo_blank, _uob = _num_col(df, "units_ours")
    lv, lv_blank, _lvb = _num_col(df, "lam")
    fail(built & ~uo_blank & ~(np.isfinite(uo) & (uo >= 0)), "units_ours: a number 0 or above")
    fail(built & uo_blank & ~lv_blank & ~(np.isfinite(lv) & (lv >= 0)), "lam: a number 0 or above")
    own = np.where(~uo_blank, uo, np.where(~lv_blank, lv, np.nan))
    own_given = ~uo_blank | ~lv_blank
    own_ok = own_given & np.isfinite(own) & (own >= 0)
    if ev.any():
        parts = ev & ~own_given
        en, _eb, _ebad = _num_col(df, "events_n")
        en_ok = np.isfinite(en) & (en >= 0)
        fail(parts & ~en_ok, "events: `units_ours`, or `events_n` (0 or above) + `units_per_event` + `share`")
        parts = parts & en_ok
        up_v, up_blank, up_bad = _num_col(df, "units_per_event")
        cl_v, cl_blank, cl_bad = _num_col(df, "clarity")
        use_cl = up_blank
        upe = np.where(use_cl, np.where(cl_bad, np.nan, cl_v), np.where(up_bad, np.nan, up_v))
        cl_text = np.array([x.lower() for x in text("clarity")], dtype=object)
        up_text = np.array([x.lower() for x in text("units_per_event")], dtype=object)
        word_text = np.where(use_cl, cl_text, up_text)
        word = np.where(use_cl, cl_bad, up_bad)
        for w in sorted(set(word_text[parts & word].tolist())):
            fail(parts & word & (word_text == w), WORD_GONE.format(word=str(w)[:40]))
        missing = parts & ~word & (use_cl & cl_blank)
        fail(missing, "units_per_event: how many of the market's units one event stands for (a number)")
        neg = parts & ~word & ~missing & ~(np.isfinite(upe) & (upe >= 0))
        fail(neg, "units_per_event: a number 0 or above")
        cl_range = parts & use_cl & ~cl_blank & ~cl_bad & ~((cl_v >= 0) & (cl_v <= 1))
        fail(cl_range, "clarity: a number 0..1")
        upe_ok = parts & np.isfinite(upe) & (upe >= 0) & ~cl_range
        sh, sh_blank, _shb = _num_col(df, "share")
        fail(upe_ok & sh_blank, SHARE_NEEDED)
        sh_ok = upe_ok & ~sh_blank & np.isfinite(sh) & (sh >= 0) & (sh <= 1)
        fail(upe_ok & ~sh_blank & ~sh_ok, "share: 0..1")
        lam = np.where(ev & own_ok, own, np.where(sh_ok, en * upe * sh, lam))
    if co.any():
        fail(co & ~own_given, "comps: state `units_ours` (the comparable sales in the window × our share under the "
                              "competition mode) and `market_units` — the app keeps no comps formula")
        lam = np.where(co & own_ok, own, lam)
    single = np.zeros(n, dtype=bool)
    if va.any():
        lam = np.where(va & own_ok, own, lam)
        ss, ss_blank, _ssb = _num_col(df, "sale_share")
        market = _num_col(df, "market_units")[0]
        from .competition_math import single_disappearance
        single = va & single_disappearance(qty, market, own)
        need = va
        fail(va & ~single & ~own_given & ss_blank, VOLUME_WORDS)
        ss_ok = va & ~ss_blank & np.isfinite(ss) & (ss >= 0) & (ss <= 1)
        fail(need & ~ss_blank & ~ss_ok, "sale_share: 0..1")
        p = np.where(ss_ok, np.where(sold, ss, 1.0 - ss), p)
    if cu.any():
        lam = np.where(cu & own_ok, own, lam)
        pv, _pb, _pbad = _num_col(df, "p")
        need = cu & ~own_given
        p_ok = need & np.isfinite(pv) & (pv >= 0) & (pv <= 1)
        fail(need & ~p_ok, "p: the probability that the row's verdict is right (0..1) — or `units_ours`")
        p = np.where(p_ok, pv, p)
    cap, cap_blank, _capb = _num_col(df, "units_cap")
    lam = np.where(~cap_blank & np.isfinite(cap) & np.isfinite(lam), np.minimum(lam, cap), lam)
    if single.any():
        fail(single & sold & ((cap < qty - 1e-9) | (lam == 0) | (market == 0) | (ss == 0)), NO_UNIT_WORDS)
    p = np.where(single & np.isfinite(lam) & (cap < qty - 1e-9), np.where(sold, 0.0, 1.0), p)
    go = built & ~single & np.isfinite(lam) & (lam >= 0) & q_ok & sold_ok
    if go.any():
        k = np.clip(np.ceil(np.round(qty[go], 6)), 1.0, UNITS_MAX).astype("int64")
        tail = _poisson_tail_col(lam[go], k)
        over = ~cap_blank[go] & np.isfinite(cap[go]) & (k > cap[go] + 1e-9)
        tail = np.where(over, 0.0, tail)
        p[go] = np.where(sold[go], tail, 1.0 - tail)
    lam = np.where(built, lam, np.nan)

    evp, evp_blank, _evpb = _num_col(df, "evidence_price")
    evp_ok = np.isfinite(evp) & (evp >= 0)
    fail(~evp_blank & ~evp_ok, EVIDENCE_PRICE_WORDS)
    evp = np.where(evp_ok & sold, evp, np.nan)
    ask, ask_blank, _ = _num_col(df, "active_ask")
    fail(~ask_blank & ~(np.isfinite(ask) & (ask >= 0)), ACTIVE_ASK_WORDS)
    own = np.zeros(n, dtype=bool)
    sl_words = [w for w in set(kind[va].tolist()) if w and "same_listing" in _kinds(w)] if va.any() else []
    if sl_words:
        cand = va & np.isin(kind, sl_words)
        own = _listing_rows(df, cand)

    ok = ~bad_rows
    p = np.where(soft_rows, np.nan, p)
    lam = np.where(soft_rows, np.nan, lam)
    with np.errstate(invalid="ignore"):
        s = np.where(p >= 0.5, np.abs(2 * np.clip(p, 0.0, 1.0) - 1) * np.clip(cov, 0.0, 1.0), 0.0)
    s = _rn_col(s)
    out = df.copy()
    out["family"] = fam
    out["strength"] = np.where(ok, _rn_col(s), np.nan)
    out["match"] = np.where(ok, _rn_col(match), np.nan)
    out["p"] = np.where(ok, _rn_col(p, 1_000_000), np.nan)
    out["coverage"] = np.where(ok, cov, np.nan)
    if (built & uo_blank & ~lv_blank).any():
        out["units_ours"] = np.where(uo_blank & built, lv, uo)
    out["lam"] = np.where(ok, lam, np.nan)
    out["evidence_price"] = np.where(ok, evp, np.nan)
    out["active_ask"] = np.where(ok & sold, ask, np.nan)
    out["vanished_sale"] = np.where(ok & va & sold, 1.0, 0.0)
    out["own_listing"] = np.where(ok & own & sold, 1.0, 0.0)
    out.attrs["legacy"] = {"rows": int((soft_rows & ok).sum()), "first": soft_first[0] if soft_first else None}
    notes.sort()
    errors = [f"row {offset + i + 1}: {msg}" for i, _s, msg in notes[:ERRORS_MAX]]
    named = len({i for i, _s, _m in notes[:ERRORS_MAX]})
    more = int(bad_rows.sum()) - named
    if more > 0:
        errors.append(f"… and {more} more row{'s' if more != 1 else ''} with errors")
    return out, errors



def _whole(s: str) -> str | None:
    body = s[1:] if s[:1] in "+-" else s
    head, dot, tail = body.partition(".")
    if not head or not head.isascii() or not head.isdigit() or (dot and tail.strip("0")):
        return None
    return str(int(("-" if s[:1] == "-" else "") + head))


def menu_text(v: Any) -> str:
    if v is None:
        return ""
    if hasattr(v, "item") and not isinstance(v, (str, bytes)):
        try:
            v = v.item()
        except (ValueError, AttributeError):
            pass
    if isinstance(v, bool):
        return str(v)
    if isinstance(v, int):
        return str(v)
    if isinstance(v, float):
        if v != v:
            return ""
        return str(int(v)) if math.isfinite(v) and v.is_integer() else repr(v)
    if isinstance(v, bytes):
        v = v.decode("utf-8", "replace")
    s = str(v).strip()
    w = _whole(s)
    return s if w is None else w


def key_text(v: Any) -> str:
    """A key as text for the JOIN: stripped — and ONE reading of a key that is a number, whatever reader met it."""
    s = _plain_text(v)
    if not s or not (s[-1].isdigit() or s[-1] == "."):
        return s
    w = _whole(s)
    if w is not None:
        return "0" if w == "-0" else w
    body = s[1:] if s[:1] in "+-" else s
    head, dot, tail = body.partition(".")
    if dot and head.isascii() and head.isdigit() and tail.isascii() and tail.isdigit() and len(head) + len(tail) <= 15:
        try:
            f = float(s)
            return str(int(f)) if f.is_integer() else repr(f)
        except ValueError:
            return s
    return s


_MASK = (1 << 64) - 1


def _mix64(x: Any) -> Any:
    import numpy as np
    x = x.astype(np.uint64, copy=True)
    x ^= x >> np.uint64(30)
    x *= np.uint64(0xBF58476D1CE4E5B9)
    x ^= x >> np.uint64(27)
    x *= np.uint64(0x94D049BB133111EB)
    x ^= x >> np.uint64(31)
    return x


def _hash_text(col: Any, fold: Any) -> Any:
    import numpy as np
    import pandas as pd
    codes, uniq = pd.factorize(_series(col), use_na_sentinel=True)
    texts = np.empty(len(uniq) + 1, dtype=object)
    texts[:-1] = [fold(u) for u in uniq]
    texts[-1] = ""
    return pd.util.hash_array(texts, categorize=False)[codes]


def row_hash(key: Any, menu: Any, qty: Any) -> Any:
    import numpy as np
    import pandas as pd
    k = _series(key)
    n = len(k)
    hk = _hash_text(k, key_text)
    hm = _hash_text(_series(menu, n), menu_text)
    q = _series(qty, n)
    if not pd.api.types.is_numeric_dtype(q.dtype) or pd.api.types.is_bool_dtype(q.dtype):
        q = pd.to_numeric(pd.Series(_text_col(q, _plain_text), dtype=object), errors="coerce")
    qv = np.round(q.to_numpy(dtype="float64", na_value=np.nan), 6) + 0.0
    qv = np.where(np.isnan(qv), np.nan, qv)
    hq = np.ascontiguousarray(qv).view(np.uint64)
    with np.errstate(over="ignore"):
        h = _mix64(hk.astype(np.uint64) ^ np.uint64(0x9E3779B97F4A7C15))
        h = _mix64(h ^ (_mix64(hm.astype(np.uint64)) + np.uint64(0xC2B2AE3D27D4EB4F)))
        h = _mix64(h ^ (_mix64(hq) + np.uint64(0x165667B19E3779F9)))
    return h



def scores_path(folder: Any) -> pathlib.Path | None:
    """data/label_scores.parquet, else .csv — a REGULAR file inside the business folder once its links are followed, its suffix in lower case (the readers compare it so)."""
    try:
        root = pathlib.Path(folder).resolve()
        d = root / "data"
        names = set(os.listdir(d))
        for ext in SCORE_SUFFIXES:
            name = SCORES_NAME + ext
            if name not in names:
                continue
            p = (d / name).resolve()
            if root in p.parents and p.is_file():
                return p
    except (OSError, RuntimeError, TypeError, ValueError):
        return None
    return None


def _rel(folder: Any, p: pathlib.Path) -> str:
    try:
        return p.relative_to(pathlib.Path(folder).resolve()).as_posix()
    except (OSError, ValueError, RuntimeError):
        return p.name


def scores_sig(folder: Any) -> list | None:
    """What changes when the score table is rewritten: [its path in the folder, mtime_ns, size] — None without one."""
    p = scores_path(folder)
    if not p:
        return None
    try:
        st = p.stat()
    except OSError:
        return None
    return [_rel(folder, p), st.st_mtime_ns, st.st_size]


def _keys(rows: Any) -> list[str] | None:
    """The union of the records' keys, in the order met — None when one of them is no JSON object."""
    names: dict[str, None] = {}
    for row in rows:
        if not isinstance(row, dict):
            return None
        names.update((str(c), None) for c in row)
    return list(names)


def _json_columns(path: pathlib.Path) -> list[str] | None:
    import json
    with path.open("rb") as fh:
        raw = fh.read(JSON_HEAD_BYTES + 1)
    whole = len(raw) <= JSON_HEAD_BYTES
    text = raw[:JSON_HEAD_BYTES].decode("utf-8", errors="replace").lstrip("\ufeff")
    if path.suffix == ".jsonl":
        lines = text.split("\n")
        if not whole:
            lines.pop()
        lines = [ln for ln in lines if ln.strip()][:JSON_HEAD_ROWS]
        if not lines:
            return [] if whole else None
        return _keys(json.loads(ln) for ln in lines)
    text = text.lstrip()
    if whole:
        doc = json.loads(text) if text else []
        if isinstance(doc, dict):
            return [str(c) for c in doc]
        if not isinstance(doc, list):
            return None
        return _keys(doc) if doc and isinstance(doc[0], dict) else []
    if not text.startswith("["):
        return None
    dec, pos, rows = json.JSONDecoder(), 1, []
    while len(rows) < JSON_HEAD_ROWS:
        while pos < len(text) and text[pos] in " \t\r\n,":
            pos += 1
        if pos >= len(text) or text[pos] != "{":
            break
        try:
            row, pos = dec.raw_decode(text, pos)
        except ValueError:
            break
        rows.append(row)
    return _keys(rows) if rows else None


def _columns(path: pathlib.Path) -> list[str] | None:
    """A table's column names from its schema (parquet), its header (csv) or the head of its rows (jsonl, json: `_json_columns`)."""
    try:
        if path.suffix == ".parquet":
            import pyarrow.parquet as pq
            return [str(c) for c in pq.read_schema(path).names]
        if path.suffix == ".csv":
            import csv
            with path.open(newline="", encoding="utf-8-sig", errors="replace") as fh:
                return [str(c) for c in next(csv.reader(fh), [])]
        if path.suffix in (".jsonl", ".json"):
            return _json_columns(path)
    except Exception:
        return None
    return None


def _batches(path: pathlib.Path, wanted: tuple, rows: int | None = None):
    import pandas as pd
    rows = rows or BATCH
    names = _columns(path)
    if names is None:
        raise ValueError(f"{path.name} cannot be read")
    cols = [c for c in wanted if c in names]
    if path.suffix == ".parquet":
        import pyarrow.parquet as pq
        for rb in pq.ParquetFile(path, pre_buffer=False).iter_batches(batch_size=rows, columns=cols,
                                                                      use_threads=False):
            yield rb.to_pandas()
        return
    if path.suffix == ".csv":
        for df in pd.read_csv(path, usecols=cols, chunksize=rows, dtype=str, keep_default_na=False,
                              encoding="utf-8-sig"):
            yield df[cols]
        return
    if path.suffix == ".jsonl":
        for df in pd.read_json(path, lines=True, chunksize=rows, dtype=False, convert_dates=False):
            yield df[[c for c in wanted if c in df.columns]]
        return
    raise ValueError(f"{path.name}: a .parquet, .csv or .jsonl table")


METHODS_MAX = 10_000


def _f32_up(v: Any) -> Any:
    import numpy as np
    v = np.round(np.asarray(v, dtype="float64"), 4)
    f = v.astype("float32")
    return np.where(f.astype("float64") < v, np.nextafter(f, np.float32(np.inf)), f).astype("float32")


def _no_scores(code: str, error: str) -> dict:
    import numpy as np
    return {"h": np.empty(0, np.uint64), "strength": np.empty(0, np.float32), "match": np.empty(0, np.float32),
            "family": np.empty(0, np.int8), "lam": None, "rows": 0, "read": 0, "ignored": 0, "dupes": 0,
            "code": code, "error": error}


def _family_codes(words: Any) -> Any:
    """int8 index in FAMILIES per row; a word that is no family reads as `custom` (its strength capped)."""
    import numpy as np
    custom = FAMILIES.index("custom")
    out = np.full(len(words), custom, dtype=np.int8)
    low = np.array([str(w).lower() for w in words], dtype=object) if len(words) else words
    for i, f in enumerate(FAMILIES):
        out[low == f] = i
    return out


def load_scores(path: Any, *, rows_max: int | None = None) -> dict:
    try:
        return _load_scores(path, rows_max)
    except Exception as e:
        return _no_scores("unreadable", f"{type(e).__name__}: {e}"[:300])


def _load_scores(path: Any, rows_max: int | None) -> dict:
    import numpy as np
    if not path:
        return _no_scores("missing", "no score table")
    path = pathlib.Path(path)
    if path.suffix not in SCORE_SUFFIXES:
        return _no_scores("unreadable", f"{path.name}: a .parquet or .csv table")
    if not path.is_file():
        return _no_scores("missing", "no score table")
    limit = int(CALIBRATION["scores_rows_max"] if rows_max is None else rows_max)
    names = _columns(path)
    if names is None:
        return _no_scores("unreadable", f"{path.name} cannot be read")
    lacking = [c for c in SCORE_COLS if c not in names]
    if lacking:
        return _no_scores("unreadable", f"{path.name} has no {', '.join(lacking)} column")
    has_lam = "lam" in names
    hs, ss, ms, fs, ls = [], [], [], [], []
    read = ignored = 0
    methods: dict[str, int] = {}
    rank = {FAMILIES.index("custom"): 2, FAMILIES.index("events"): 1}
    for df in _batches(path, (*SCORE_COLS, "lam", "method")):
        read += len(df)
        if read > limit:
            return {**_no_scores("too_large", f"{path.name} has more than {limit:,} rows"), "read": read}
        s, _b1, _x1 = _num_col(df, "strength")
        m, _b2, _x2 = _num_col(df, "match")
        q, _b3, _x3 = _num_col(df, "qty")
        with np.errstate(invalid="ignore"):
            ok = (s >= 0) & (s <= 1) & (m >= 0) & (m <= 1) & (q > 0)
        ignored += int((~ok).sum())
        if not ok.any():
            continue
        df = df[ok]
        fam = _family_codes(_text_col(df["family"], _plain_text))
        s = s[ok]
        hs.append(row_hash(df["key"], df["menu"], df["qty"]))
        ss.append(_f32_up(s))
        ms.append(_f32_up(m[ok]))
        fs.append(fam)
        if "method" in df.columns and len(methods) < METHODS_MAX:
            import pandas as pd
            pairs = pd.DataFrame({"m": _text_col(df["method"], _plain_text), "f": fam}).drop_duplicates()
            for mw, fc in zip(pairs["m"].tolist(), pairs["f"].tolist()):
                if mw and (mw not in methods or rank.get(int(fc), 0) > rank.get(methods[mw], 0)):
                    methods[mw] = int(fc)
        if has_lam:
            ls.append(_num_col(df, "lam")[0].astype("float32"))
    if not hs:
        return {**_no_scores("", ""), "read": read, "ignored": ignored, "code": None, "error": None,
                "lam": np.empty(0, np.float32) if has_lam else None}
    h = np.concatenate(hs)
    order = np.argsort(h, kind="stable")
    h = h[order]
    first = np.ones(len(h), bool)
    first[1:] = h[1:] != h[:-1]
    keep = order[first]
    return {"h": h[first], "strength": np.concatenate(ss)[keep], "match": np.concatenate(ms)[keep],
            "family": np.concatenate(fs)[keep], "lam": np.concatenate(ls)[keep] if has_lam else None,
            "rows": int(first.sum()), "read": read, "ignored": ignored, "dupes": int((~first).sum()),
            "code": None, "error": None, "methods": methods}


def lookup(sc: dict, h: Any) -> tuple:
    """Where each row hash is in a loaded table: (idx into sc's arrays, hit) — `hit` False = no score row (idx is then meaningless but in range, or 0 for an empty table)."""
    import numpy as np
    h = np.asarray(h, dtype=np.uint64)
    table = sc.get("h") if isinstance(sc, dict) else None
    if table is None or not len(table):
        return np.zeros(len(h), dtype=np.intp), np.zeros(len(h), dtype=bool)
    idx = np.searchsorted(table, h)
    idx[idx >= len(table)] = len(table) - 1
    return idx, table[idx] == h


FACT_COLS = ("evidence_price", "active_ask", "vanished_sale", "own_listing")
EVIDENCE_DEFAULT = ("research", "evidence")
META_BYTES_MAX = 8 << 20
OWN_CACHE_ROWS = 65_536
_evidence_cache: dict[str, tuple] = {}
_own_cache: dict[str, tuple] = {}


def merge_facts(parts: list) -> dict | None:
    import numpy as np
    parts = [x for x in parts or [] if len(x[0])]
    if not parts:
        return None
    h = np.concatenate([np.asarray(x[0], dtype=np.uint64) for x in parts])
    price = np.concatenate([np.asarray(x[1], dtype="float64") for x in parts])
    own = np.concatenate([np.asarray(x[2], dtype=bool) for x in parts])
    ask = np.concatenate([x[3] if len(x) > 3 else np.full(len(x[0]), np.nan) for x in parts])
    vanished = np.concatenate([x[4] if len(x) > 4 else x[2] for x in parts]).astype(bool)
    uh, inv = np.unique(h, return_inverse=True)
    u_own = np.zeros(len(uh), dtype=bool)
    np.logical_or.at(u_own, inv, own)
    u_price = np.full(len(uh), np.nan)
    at = np.flatnonzero(np.isfinite(price))[::-1]
    u_price[inv[at]] = price[at]
    u_ask = np.full(len(uh), np.nan)
    at = np.flatnonzero(np.isfinite(ask))[::-1]
    u_ask[inv[at]] = ask[at]
    u_vanished = np.zeros(len(uh), dtype=bool)
    np.logical_or.at(u_vanished, inv, vanished)
    return {"h": uh, "price": u_price, "own": u_own, "ask": u_ask, "vanished": u_vanished, "rows": int(len(uh))}


def _file_sig(path: pathlib.Path | None) -> list | None:
    try:
        st = path.stat() if path is not None else None
    except OSError:
        return None
    return [st.st_mtime_ns, st.st_size] if st else None


def evidence_source(folder: Any) -> pathlib.Path | None:
    import json
    try:
        root = pathlib.Path(folder).resolve()
        cands: list[pathlib.Path] = []
        meta = root / "data" / f"{SCORES_NAME}.meta.json"
        try:
            if meta.is_file() and meta.stat().st_size <= META_BYTES_MAX:
                src = (json.loads(meta.read_text(encoding="utf-8")) or {}).get("src")
                if isinstance(src, str) and src.strip():
                    cands.append(root / src.strip())
        except (OSError, ValueError, AttributeError):
            pass
        cands += [root.joinpath(*EVIDENCE_DEFAULT[:-1], EVIDENCE_DEFAULT[-1] + x) for x in SOURCE_SUFFIXES]
        for c in cands:
            c = c.resolve()
            rel = c.relative_to(root).parts if root in c.parents else None
            if not rel or c.suffix not in SOURCE_SUFFIXES or not c.is_file():
                continue
            if rel[0] == "data" and len(rel) == 2 and c.stem in P34_TABLES:
                continue
            return c
    except (OSError, RuntimeError, TypeError, ValueError):
        return None
    return None


def _own_rows(src: pathlib.Path) -> dict | None:
    import numpy as np
    names = _columns(src)
    if not names or not {"menu", "key", "qty", "family", "match_kind"} <= set(names):
        return None
    parts = []
    limit = int(CALIBRATION["scores_rows_max"])
    read = 0
    for df in _batches(src, ("menu", "key", "qty", "family", "match_kind", "item", "sold", "evidence_price")):
        read += len(df)
        if read > limit:
            return None
        n = len(df)
        fam = np.array([w.lower() for w in _text_col(df["family"], _plain_text)], dtype=object)
        va = fam == "vanished"
        if not va.any():
            continue
        kind = np.array([w.lower() for w in _text_col(df["match_kind"], _plain_text)], dtype=object)
        words = [w for w in set(kind[va].tolist()) if w and "same_listing" in _kinds(w)]
        if not words:
            continue
        kt = _text_col(df["key"], key_text)
        own = _listing_rows(df, va & np.isin(kind, words) & (kt != ""))
        sold_v, sold_blank, _sb = _num_col(df, "sold")
        own &= sold_blank | (sold_v == 1)
        if own.any():
            sub = df[own]
            k = int(own.sum())
            evp = _num_col(sub, "evidence_price")[0]
            evp = np.where(np.isfinite(evp) & (evp >= 0), evp, np.nan)
            parts.append((row_hash(sub["key"], sub["menu"], sub["qty"]), evp, np.ones(k, bool)))
    return merge_facts(parts)


def own_from_evidence(src: Any) -> dict | None:
    if not src:
        return None
    path = pathlib.Path(src)
    sig = _file_sig(path)
    if not sig:
        return None
    k = str(path)
    with _lock:
        got = _own_cache.get(k)
    if got and got[0] == sig and (got[1] is not None or got[2] == 0):
        return {"rows": got[2], "facts": got[1]}
    try:
        facts = _own_rows(path)
    except Exception:
        return None
    rows = int(facts["rows"]) if facts else 0
    with _lock:
        _own_cache[k] = (sig, facts if rows <= OWN_CACHE_ROWS else None, rows)
        while len(_own_cache) > 32:
            _own_cache.pop(next(iter(_own_cache)))
    return {"rows": rows, "facts": facts}


def _has_own_column(path: pathlib.Path | None) -> bool:
    return bool(path) and "own_listing" in (_columns(path) or [])


def evidence_facts(path: Any, *, folder: Any = None, rows_max: int | None = None) -> dict | None:
    try:
        import numpy as np
        if not path:
            return None
        path = pathlib.Path(path)
        if path.suffix not in SCORE_SUFFIXES or not path.is_file():
            return None
        names = _columns(path)
        if not names or not {"menu", "key", "qty"} <= set(names):
            return None
        parts: list = []
        if set(FACT_COLS) & set(names):
            limit = int(CALIBRATION["scores_rows_max"] if rows_max is None else rows_max)
            read = 0
            for df in _batches(path, ("menu", "key", "qty", "family", *FACT_COLS)):
                read += len(df)
                if read > limit:
                    return None
                price = _num_col(df, "evidence_price")[0]
                price = np.where(price >= 0, price, np.nan)
                own = _num_col(df, "own_listing")[0] > 0
                ask = _num_col(df, "active_ask")[0]
                keep = np.isfinite(price) | own | np.isfinite(ask)
                vanished = (_num_col(df, "vanished_sale")[0] > 0 if "vanished_sale" in df
                            else (keep & df["family"].eq("vanished").to_numpy() if "family" in df else own))
                keep |= vanished
                if keep.any():
                    sub = df[keep]
                    parts.append((row_hash(sub["key"], sub["menu"], sub["qty"]), price[keep], own[keep],
                                  ask[keep], vanished[keep]))
        if "own_listing" not in names:
            if folder is None and path.parent.name == "data":
                folder = path.parent.parent
            got = own_from_evidence(evidence_source(folder)) if folder is not None else None
            if got and got["rows"]:
                ev = got["facts"] or _own_rows(evidence_source(folder))
                if ev:
                    parts.append((ev["h"], ev["price"], ev["own"]))
        return merge_facts(parts)
    except Exception:
        return None


def _carries_facts(path: pathlib.Path) -> bool:
    names = _columns(path) or []
    cols = [c for c in FACT_COLS if c in names]
    if not cols:
        return False
    if path.suffix == ".parquet":
        import pyarrow.parquet as pq
        meta = pq.ParquetFile(path, pre_buffer=False).metadata
        at = {meta.schema.column(i).name: i for i in range(meta.num_columns)}
        for g in range(meta.num_row_groups):
            rg = meta.row_group(g)
            for c in cols:
                col = rg.column(at[c])
                st = col.statistics
                if st is None:
                    return True
                if c in ("evidence_price", "active_ask") and (st.null_count is None or st.null_count < col.num_values):
                    return True
                if c in ("own_listing", "vanished_sale") and (not st.has_min_max or float(st.max) > 0):
                    return True
        return False
    import numpy as np
    for df in _batches(path, tuple(cols)):
        if (any(np.isfinite(_num_col(df, c)[0]).any() for c in ("evidence_price", "active_ask"))
                or any((_num_col(df, c)[0] > 0).any() for c in ("own_listing", "vanished_sale"))):
            return True
    return False


def evidence_sig(folder: Any) -> list | None:
    sig = scores_sig(folder)
    if not sig:
        return None
    try:
        path = scores_path(folder)
        src = None if _has_own_column(path) else evidence_source(folder)
        ssig = _file_sig(src)
    except Exception:
        return None
    key = (tuple(sig), str(src) if src else None, tuple(ssig) if ssig else None)
    k = str(folder)
    with _lock:
        got = _evidence_cache.get(k)
    if got and got[0] == key:
        return got[1]
    try:
        table = _carries_facts(path)
        own = own_from_evidence(src) if src is not None else None
        from_file = bool(own and own["rows"])
        out = (list(sig) + ([_rel(folder, src), *ssig] if from_file else [])) if (table or from_file) else None
    except Exception:
        out = None
    with _lock:
        _evidence_cache[k] = (key, out)
        while len(_evidence_cache) > 64:
            _evidence_cache.pop(next(iter(_evidence_cache)))
    return out


def families_of(folder: Any) -> dict | None:
    sig = scores_sig(folder)
    if not sig:
        return None
    k = str(folder)
    with _lock:
        got = _families_cache.get(k)
    if got and got[0] == sig:
        return got[1]
    try:
        import pandas as pd
        counts: dict[tuple, int] = {}
        for df in _batches(scores_path(folder), ("family", "method")):
            if "family" not in df.columns:
                return None
            fam = [FAMILIES[i] for i in _family_codes(_text_col(df["family"], _plain_text))]
            meth = _text_col(df["method"], _plain_text) if "method" in df.columns else [""] * len(df)
            part = pd.DataFrame({"f": fam, "m": meth})
            part = part[~part["f"].isin(STANDARD)]
            for (f, m), c in part.groupby(["f", "m"], sort=False).size().items():
                counts[(f, m)] = counts.get((f, m), 0) + int(c)
    except Exception:
        return None
    by_family: dict[str, int] = {}
    rows: dict[str, dict] = {}
    for (f, m), c in counts.items():
        by_family[f] = by_family.get(f, 0) + c
        rows.setdefault(m, {})[f] = c
    methods = {m: max(fr, key=lambda f: (fr[f], f == "custom")) for m, fr in rows.items()}
    out = {"by_family": by_family, "methods": methods, "method_rows": rows}
    with _lock:
        _families_cache[k] = (sig, out)
        while len(_families_cache) > 64:
            _families_cache.pop(next(iter(_families_cache)))
    return out


def _table(folder: Any, name: str) -> pathlib.Path | None:
    d = pathlib.Path(folder) / "data"
    for ext in TABLE_SUFFIXES:
        p = d / f"{name}{ext}"
        try:
            if p.is_file():
                return p
        except OSError:
            return None
    return None


def _leak_look(folder: Any) -> tuple[dict[str, list[str]], list[pathlib.Path]]:
    out: dict[str, list[str]] = {}
    untold: list[pathlib.Path] = []
    for name in LEAK_TABLES:
        p = None
        try:
            p = _table(folder, name)
            cols = _columns(p) if p else []
        except Exception:
            cols = None
        if cols is None:
            if p is not None:
                untold.append(p)
            continue
        hit = sorted(c for c in cols if leak_name(c))
        if hit:
            out[f"data/{name}"] = hit
    return out, untold


def leaks(folder: Any) -> dict[str, list[str]]:
    return _leak_look(folder)[0]


def leak_check(folder: Any) -> tuple[list[str], list[str]]:
    found, untold = _leak_look(folder)
    bad: list[str] = []
    maybe: list[str] = []
    for table, cols in found.items():
        for words, key, into in ((sorted(c for c in cols if leak_refused(c)), "leak", bad),
                                 (sorted(c for c in cols if not leak_refused(c)), "leak_maybe", maybe)):
            if words:
                into.append(WORDS[key].format(table=table, cols=", ".join(f"`{c}`" for c in words),
                                              s="" if len(words) == 1 else "s"))
    for p in untold:
        try:
            big = p.suffix == ".json" and p.stat().st_size > JSON_HEAD_BYTES
        except OSError:
            big = False
        maybe.append(WORDS["leak_untold" if big else "leak_unread"].format(file=f"data/{p.name}"))
    return bad, maybe


def leak_columns(folder: Any) -> list[str]:
    return sorted({c for cols in leaks(folder).values() for c in cols})



def _resolved(root: pathlib.Path, v: Any) -> pathlib.Path | None:
    if not isinstance(v, (str, os.PathLike)) or not str(v).strip():
        return None
    p = pathlib.Path(str(v).strip())
    p = (p if p.is_absolute() else root / p).resolve()
    return p if root in p.parents else None


def _zone(rel: tuple) -> str | None:
    """Why a path of the business folder is no evidence file and no place for scores."""
    if rel[0] in NEVER_DIRS:
        return f"is under {rel[0]}/"
    if rel[:2] == ("data", "packs"):
        return "is under data/packs/"
    if len(rel) == 2 and rel[0] == "data" and any(rel[1].lower().startswith(t + ".") for t in P34_TABLES):
        return "is a P34 table"
    return None


def path_refusal(folder: Any, src: Any, out: Any, *, sample: bool) -> str | None:
    """Why `hcb recon score --in src [--out out]` is refused, or None."""
    try:
        root = pathlib.Path(folder).resolve()
        s = _resolved(root, src)
        if s is None:
            return "--in: a file inside the business folder"
        why = _zone(s.relative_to(root).parts)
        if why:
            return (f"--in {s.relative_to(root).as_posix()} {why}: the evidence goes in a file of its own "
                    f"(research/…), never in a table P34 is sent or the app's own records")
        srel = s.relative_to(root).parts
        if len(srel) == 2 and srel[0] == "data" and srel[1].lower().startswith(SCORES_NAME + "."):
            return (f"--in {'/'.join(srel)} is the score table itself: the evidence goes in a file of its own "
                    f"(research/…)")
        if s.suffix not in SOURCE_SUFFIXES:
            return "--in: a .parquet, .csv or .jsonl file (the suffix in lower case)"
        if not s.is_file():
            return f"--in {s.relative_to(root).as_posix()} is not in the business folder"
        if out is None or (isinstance(out, str) and not out.strip()):
            return None
        o = _resolved(root, out)
        if o is None:
            return "--out: a file inside the business folder"
        rel = o.relative_to(root).parts
        why = _zone(rel)
        if why:
            return (f"--out {'/'.join(rel)} {why}: scores are written to data/{SCORES_NAME}.parquet (the default) or "
                    f"to research/samples/ only")
        live = len(rel) == 2 and rel[0] == "data" and rel[1] in tuple(SCORES_NAME + x for x in SCORE_SUFFIXES)
        samp = len(rel) == 3 and rel[:2] == SAMPLES and o.suffix in SCORE_SUFFIXES
        if not (live or samp):
            return (f"--out: only data/{SCORES_NAME}.parquet | .csv (the score table) or research/samples/<name>"
                    f".parquet | .csv")
        if o == s:
            return "--in and --out are the same file"
        if live and o.suffix == ".csv" and (root / "data" / f"{SCORES_NAME}.parquet").exists():
            return (f"data/{SCORES_NAME}.parquet exists and is read first: write that one (leave --out out), or "
                    f"remove it")
        if o.exists() and not o.is_file():
            return f"--out {'/'.join(rel)} is not a file"
    except (OSError, RuntimeError, TypeError, ValueError) as e:
        return f"the paths cannot be checked: {type(e).__name__}"
    return None


def _default_out(root: pathlib.Path) -> pathlib.Path:
    d = root / "data"
    if not (d / f"{SCORES_NAME}.parquet").exists() and (d / f"{SCORES_NAME}.csv").is_file():
        return d / f"{SCORES_NAME}.csv"
    return d / f"{SCORES_NAME}.parquet"


def _quantile(counts: Any, q: float) -> float | None:
    """The q-quantile (nearest rank) of 4-decimal values counted per value."""
    import numpy as np
    total = int(counts.sum())
    if not total:
        return None
    rank = max(1, math.ceil(q * total))
    return round(int(np.searchsorted(np.cumsum(counts), rank)) / _UNITS, 4)


def _hist(counts: Any, bins: int) -> list[int]:
    import numpy as np
    idx = np.minimum(np.arange(_UNITS + 1) * bins // _UNITS, bins - 1)
    return [int(x) for x in np.bincount(idx, weights=counts, minlength=bins)]


def _would_lose(root: pathlib.Path, live: pathlib.Path, new_h: Any) -> tuple[int, int]:
    import numpy as np
    lost: list = []
    for df in _batches(live, ("menu", "key", "qty")):
        if not {"menu", "key", "qty"} <= set(df.columns):
            return 0, 0
        h = row_hash(df["key"], df["menu"], df["qty"])
        h = h[~np.isin(h, new_h)]
        if len(h):
            lost.append(h)
    if not lost:
        return 0, 0
    gone = np.unique(np.concatenate(lost))
    try:
        menus = next((root / "data" / f"menus{x}" for x in (".parquet", ".csv", ".jsonl")
                      if (root / "data" / f"menus{x}").is_file()), None)
        if menus is None:
            return len(gone), len(gone)
        still = 0
        for df in _batches(menus, ("menu", "key", "qty", "profit")):
            if "profit" not in df.columns:
                return len(gone), 0
            if not {"menu", "key", "qty"} <= set(df.columns):
                return len(gone), len(gone)
            lab = ~_num_col(df, "profit")[1]
            if lab.any():
                d = df[lab]
                still += int(np.isin(np.unique(row_hash(d["key"], d["menu"], d["qty"])), gone).sum())
        return len(gone), still
    except Exception:
        return len(gone), len(gone)


def _competition_meta(root: pathlib.Path, s_path: pathlib.Path, summ: Any, comp: dict) -> dict | None:
    import time

    from . import competition_math as cm
    try:
        res = summ.result()
        if not (res.get("total") or {}).get("rows"):
            return None
        direct = res["total"]["rows"] == res["total"].get("direct")
        table = None if direct else cm.resolve_table(root, comp.get("table"))
        rows = summ.sample_rows()
        sample = cm.sample_check(table, rows, res["mode"], res["fraction"]) if rows else None
        tcheck = cm.table_check(table, {r["item"] for r in rows}) if (table is not None or rows) else None
        pairs, seen = [], set()
        for r in rows:
            k = (menu_text(r.get("menu")), key_text(r.get("key")), str(r.get("item") or ""))
            if k[0] and k[1] and k[2] and k not in seen:
                seen.add(k)
                pairs.append(list(k))
            if len(pairs) >= 400:
                break
        found = cm.findings(res, sample)
        for e in (tcheck or {}).get("errors") or []:
            found.append({"code": "table", "share": 1.0, "words": f"the competition table: {e}"})
        return {"v": 1, "at": time.time(), "src": _rel(root, s_path), "mode": res.get("mode"),
                "fraction": res.get("fraction"), "fingerprint": None if direct else comp.get("fingerprint"),
                "summary": res,
                "sample": sample, "table": tcheck, "pairs": pairs, "findings": found,
                "sentence": cm.wins_sentence(res.get("total"), res.get("mode"))}
    except Exception as e:
        return {"v": 1, "error": f"{type(e).__name__}: {e}"[:300], "summary": {"total": {}}, "findings": [],
                "sentence": None}


def score_file(folder: Any, src: Any, out: Any = None, *, sample: bool = False, admitted: tuple = STANDARD,
               strong_line: float | None = None, replace: bool = False, admit_next: dict | None = None,
               competition: dict | None = None, legacy: bool = False, facts: list | None = None) -> dict:
    """Score an evidence file (`score_frame`, BATCH rows at a time) and write the score table — `out`, default data/label_scores.parquet — through a temporary file and one rename."""
    with _score_gate:
        return _score_file(folder, src, out, sample=sample, admitted=admitted, replace=replace,
                           admit_next=admit_next, competition=competition, legacy=legacy, facts=facts)


def _score_file(folder: Any, src: Any, out: Any, *, sample: bool, admitted: tuple, replace: bool = False,
                admit_next: dict | None = None, competition: dict | None = None, legacy: bool = False,
                facts: list | None = None) -> dict:
    import numpy as np

    from . import competition_math as cm
    res: dict[str, Any] = {"rows": 0, "written": 0, "path": None, "sig": None,
                           "strength": {"hist": [0] * 20, "p10": None, "p50": None, "p90": None, "share_strong": None},
                           "match": {"hist": [0] * 10, "p50": None}, "by_family": {}, "errors": [],
                           "sample": bool(sample)}
    errors: list[str] = res["errors"]
    why = path_refusal(folder, src, out, sample=sample)
    if why:
        errors.append(why)
        return res
    root = pathlib.Path(folder).resolve()
    s_path = _resolved(root, src)
    o_path = None if sample else (_resolved(root, out) if out and str(out).strip() else _default_out(root))
    tmp = o_path.with_name(f".{o_path.name}.{os.getpid()}-{threading.get_ident()}.tmp") if o_path else None
    comp = competition if isinstance(competition, dict) else {}
    summ = cm.Summary(comp.get("mode"), fraction=comp.get("fraction"), react=bool(comp.get("react")))
    legacy_rows, legacy_first = 0, None
    s_counts, m_counts = np.zeros(_UNITS + 1, dtype=np.int64), np.zeros(_UNITS + 1, dtype=np.int64)
    by_family = {f: 0 for f in FAMILIES}
    hashes: list = []
    rows = bad = refused = 0
    row_errs: list[str] = []
    admit_errs: list[str] = []
    out_fams: set[str] = set()
    out_methods: set[str] = set()
    nxt = admit_next or {}
    writer = None
    limit = int(CALIBRATION["scores_rows_max"])
    try:
        names = _columns(s_path)
        if names is None:
            errors.append(f"{s_path.name} cannot be read")
            return res
        lacking = [c for c in ("menu", "key", "qty", "family") if c not in names]
        if lacking:
            errors.append(f"{s_path.name} has no {', '.join(lacking)} column — an evidence row is menu, key, qty, "
                          f"family and the family's own fields (`hcb recon schema`)")
            return res
        wanted = tuple(dict.fromkeys(("menu", "key", "qty", "family", "method", "match", *EVIDENCE_EXTRA,
                                      *EVIDENCE_COLS)))
        for df in _batches(s_path, wanted):
            df = df.reset_index(drop=True)
            scored, errs = score_frame(df, offset=rows, legacy=legacy)
            lg = scored.attrs.get("legacy") or {}
            legacy_rows += int(lg.get("rows") or 0)
            legacy_first = legacy_first or lg.get("first")
            ok = scored["strength"].notna().to_numpy()
            if errs:
                bad += int((~ok).sum())
                if len(row_errs) < ERRORS_MAX:
                    row_errs.extend(e for e in errs if not e.startswith("…"))
            fam = scored["family"].to_numpy(dtype=object)
            if not sample:
                out_of = ok & ~np.isin(fam, tuple(admitted))
                if out_of.any():
                    refused += int(out_of.sum())
                    if len(admit_errs) < ERRORS_MAX:
                        admit_errs.extend(WORDS["not_admitted"].format(row=rows + int(i) + 1, family=fam[i],
                                                                       next=nxt.get(fam[i]) or WORDS["admit_next"])
                                          for i in np.flatnonzero(out_of)[:ERRORS_MAX])
                    out_fams.update(str(x) for x in set(fam[out_of].tolist()))
                    if "method" in df.columns and len(out_methods) < 20:
                        out_methods.update(str(x).strip() for x in df["method"][out_of].dropna().unique()[:20]
                                           if str(x).strip())
            good = scored[ok]
            if len(good):
                hg = row_hash(good["key"], good["menu"], good["qty"])
                hashes.append((rows, None if ok.all() else np.flatnonzero(ok).astype(np.int32), hg))
                if facts is not None:
                    fp = good["evidence_price"].to_numpy(dtype="float64")
                    fo = good["own_listing"].to_numpy(dtype="float64") > 0
                    fa = good["active_ask"].to_numpy(dtype="float64")
                    fv = good["vanished_sale"].to_numpy() > 0
                    fk = np.isfinite(fp) | fo | np.isfinite(fa) | fv
                    if fk.any():
                        facts.append((hg[fk], fp[fk], fo[fk], fa[fk], fv[fk]))
                summ.add(good.reset_index(drop=True), hg)
                s_counts += np.bincount(np.rint(good["strength"].to_numpy(float) * _UNITS).astype(np.int64),
                                        minlength=_UNITS + 1)
                m_counts += np.bincount(np.rint(good["match"].to_numpy(float) * _UNITS).astype(np.int64),
                                        minlength=_UNITS + 1)
                for f, c in good["family"].value_counts().items():
                    by_family[f] = by_family.get(f, 0) + int(c)
            rows += len(df)
            if rows > limit:
                errors.append(f"{s_path.name} has more than {limit:,} rows: a score table that large is not read")
                break
            if o_path and not (errors or row_errs or admit_errs) and len(good):
                writer = _write_batch(writer, tmp, good, csv=o_path.suffix == ".csv")
            del df, scored, good
        dupes, n_dupes = _duplicates(hashes)
        live = None if (sample or replace or o_path is None) else scores_path(root)
        if live is not None and o_path.parent == live.parent and o_path.stem == live.stem \
                and not (errors or row_errs or admit_errs or n_dupes):
            new_h = np.unique(np.concatenate([h for _at, _idx, h in hashes])) if hashes else np.empty(0, np.uint64)
            n_lost, n_still = _would_lose(root, live, new_h)
            del new_h
            if n_still:
                errors.append(WORDS["would_lose"].format(file=s_path.name, n=f"{n_still:,}",
                                                         s="" if n_still == 1 else "s", table=live.name))
        del hashes[:]
        named = [*row_errs[:ERRORS_MAX], *admit_errs[:ERRORS_MAX],
                 *(f"row {b}: the same menu, key and qty as row {a} — one score row per outcome" for a, b in dupes)]
        if len(named) > ERRORS_MAX or bad + refused + n_dupes > len(named):
            del named[ERRORS_MAX:]
            named.append(f"… in all: {bad} row{'s' if bad != 1 else ''} with errors, {refused} of a family not "
                         f"admitted, {n_dupes} duplicate{'s' if n_dupes != 1 else ''}")
        if refused:
            res["refused"] = {"families": sorted(out_fams), "methods": sorted(out_methods)[:20], "rows": refused,
                              "only": not (errors or row_errs or n_dupes)}
        errors.extend(named)
        total = int(s_counts.sum())
        res["rows"] = rows
        res["by_family"] = {f: c for f, c in by_family.items() if c}
        res["strength"] = {"hist": _hist(s_counts, 20), "p10": _quantile(s_counts, 0.10),
                           "p50": _quantile(s_counts, 0.50), "p90": _quantile(s_counts, 0.90), "share_strong": None}
        res["match"] = {"hist": _hist(m_counts, 10), "p50": _quantile(m_counts, 0.50)}
        if legacy_rows:
            res.setdefault("warnings", []).append(WORDS_LEGACY.format(
                n=legacy_rows, s="" if legacy_rows == 1 else "s", first=str(legacy_first or "")[:160]))
        if writer is not None:
            writer.close()
            writer = None
        meta = _competition_meta(root, s_path, summ, comp) if not errors and total else None
        if meta is not None:
            res["competition"] = {"total": {k: (meta["summary"]["total"] or {}).get(k) for k in (
                "rows", "rows_units", "market_units", "units_ours", "share", "competitors_median", "verdict_mismatch",
                "verdict_checked", "over_market", "low_coverage", "ours_mode")},
                "findings": [f["words"] for f in meta["findings"]], "sentence": meta.get("sentence")}
        if o_path and not errors and total:
            o_path.parent.mkdir(parents=True, exist_ok=True)
            os.replace(tmp, o_path)
            res["written"] = total
            res["path"] = _rel(root, o_path)
            st = o_path.stat()
            res["sig"] = [res["path"], st.st_mtime_ns, st.st_size]
            if meta is not None and o_path.parent == root / "data" and o_path.stem == SCORES_NAME:
                try:
                    from . import competition_check
                    competition_check.write_meta(root, {**meta, "scores": res["path"]})
                except Exception as e:
                    errors_meta = f"the competition summary was not written: {type(e).__name__}: {e}"
                    res.setdefault("warnings", []).append(errors_meta[:300])
        elif o_path and not errors:
            errors.append(f"{s_path.name} has no rows to score")
    except Exception as e:
        errors.append(f"{pathlib.Path(str(src)).name} could not be scored: {type(e).__name__}: {e}"[:400])
    finally:
        try:
            if writer is not None:
                writer.close()
        except Exception:
            pass
        if tmp is not None:
            try:
                tmp.unlink()
            except OSError:
                pass
    return res


class _CsvWriter:
    def __init__(self, path: pathlib.Path):
        self.fh = path.open("w", newline="", encoding="utf-8")
        self.header = True

    def write(self, frame: Any) -> None:
        frame.to_csv(self.fh, index=False, header=self.header)
        self.header = False

    def close(self) -> None:
        self.fh.close()


class _ParquetWriter:
    def __init__(self, path: pathlib.Path, schema: Any):
        import pyarrow.parquet as pq
        self.schema = schema
        self.w = pq.ParquetWriter(path, schema)

    def write(self, frame: Any) -> None:
        import pyarrow as pa
        self.w.write_table(pa.Table.from_pandas(frame, schema=self.schema, preserve_index=False))

    def close(self) -> None:
        self.w.close()


def _write_batch(writer: Any, tmp: pathlib.Path, good: Any, *, csv: bool) -> Any:
    import numpy as np
    import pandas as pd
    frame = pd.DataFrame({
        "menu": pd.Series(_text_col(good["menu"], menu_text), dtype=object),
        "key": pd.Series(_text_col(good["key"], key_text), dtype=object),
        "qty": np.round(_num_col(good, "qty")[0], 6),
        "strength": good["strength"].to_numpy(dtype="float64"),
        "match": good["match"].to_numpy(dtype="float64"),
        "family": pd.Series(good["family"].to_numpy(dtype=object), dtype=object),
        "method": pd.Series(_text_col(good["method"], _plain_text) if "method" in good.columns
                            else np.full(len(good), "", dtype=object), dtype=object),
        "p": good["p"].to_numpy(dtype="float64"),
        "coverage": good["coverage"].to_numpy(dtype="float64"),
        "lam": good["lam"].to_numpy(dtype="float64"),
        "market_units": _num_col(good, "market_units")[0] if "market_units" in good.columns
        else np.full(len(good), np.nan),
        "units_ours": _num_col(good, "units_ours")[0] if "units_ours" in good.columns
        else np.full(len(good), np.nan),
        "evidence_price": good["evidence_price"].to_numpy(dtype="float64") if "evidence_price" in good.columns
        else np.full(len(good), np.nan),
        "active_ask": _num_col(good, "active_ask")[0],
        "vanished_sale": _num_col(good, "vanished_sale")[0],
        "own_listing": good["own_listing"].to_numpy(dtype="float64") if "own_listing" in good.columns
        else np.zeros(len(good)),
    })
    if writer is None:
        tmp.parent.mkdir(parents=True, exist_ok=True)
        if csv:
            writer = _CsvWriter(tmp)
        else:
            import pyarrow as pa
            text = ("menu", "key", "family", "method")
            writer = _ParquetWriter(tmp, pa.schema([(c, pa.string() if c in text else pa.float64())
                                                    for c in frame.columns]))
    writer.write(frame)
    return writer


def _duplicates(hashes: list, most: int = ERRORS_MAX) -> tuple[list[tuple[int, int]], int]:
    """([(first row, later row)] of the first `most` later rows that repeat a (menu, key, qty) — data rows counted from 1 —, how many such rows there are)."""
    import numpy as np
    if not hashes:
        return [], 0
    h = np.concatenate([x[2] for x in hashes])
    h.sort()
    rep = np.unique(h[1:][h[1:] == h[:-1]])
    del h
    if not len(rep):
        return [], 0
    hs, rows = [], []
    for off, idx, hb in hashes:
        at = np.minimum(np.searchsorted(rep, hb), len(rep) - 1)
        m = rep[at] == hb
        if m.any():
            hs.append(hb[m])
            rows.append(off + (np.flatnonzero(m) if idx is None else idx[m]).astype(np.int64) + 1)
    h, row = np.concatenate(hs), np.concatenate(rows)
    order = np.argsort(h, kind="stable")
    hs_ = h[order]
    again = np.zeros(len(hs_), bool)
    again[1:] = hs_[1:] == hs_[:-1]
    start = np.maximum.accumulate(np.where(~again, np.arange(len(hs_)), 0))
    later, first = row[order[again]], row[order[start[again]]]
    pick = np.argsort(later, kind="stable")[:max(0, int(most))]
    return [(int(first[i]), int(later[i])) for i in pick], int(again.sum())


def unscored_cap(family: Any) -> float | None:
    return None


def fallback_of(methods: list[dict] | None) -> dict:
    return {}


def method_families(sc: Any) -> dict:
    got = sc.get("methods") if isinstance(sc, dict) else None
    if not isinstance(got, dict):
        return {}
    return {str(k): (int(v), unscored_cap(int(v))) for k, v in got.items()}



EXAMPLES = {
    "record": {"menu": 12, "key": "B00X-new", "qty": 1, "family": "record", "sold": 1},
    "events": {"menu": 12, "key": "B00X-new", "qty": 2, "family": "events", "method": "bsr-drops", "sold": 1,
               "item": "B00X", "window_start": -30, "window_end": 0, "market_units": 21.0, "units_ours": 2.6,
               "units_dump": 9.5, "units_equalize": 2.6, "units_preserve": 1.0, "competitors_t0": 7,
               "competitors_mean": 7.1, "window_coverage": 0.96, "units_cap": 10, "coverage": 0.96,
               "match_kind": "same_product_condition"},
    "vanished": {"menu": 12, "key": "lot-881", "qty": 1, "family": "vanished", "sold": 1, "sale_share": 0.7,
                 "item": "lot-902", "match_kind": "same_product_condition", "evidence_price": 140.0},
    "comps": {"menu": 12, "key": "card-ab12", "qty": 1, "family": "comps", "sold": 1, "item": "card-ab",
              "window_start": -14, "window_end": 0, "market_units": 5.0, "units_ours": 1.25, "competitors_mean": 3.0,
              "match_kind": "same_product_variant|similar", "similarity": 0.5},
    "custom": {"menu": 12, "key": "sku-7", "qty": 1, "family": "custom", "method": "my-signal", "sold": 0, "p": 0.8,
               "match": 0.9},
}

RULES = [
    "One evidence row per labelled outcome you reconstructed: menu, key, qty exactly as in data/menus (the join key), "
    "family, sold (1 = the row says at least qty sold, 0 = it says not; default 1), coverage (the share of the selling "
    "window in which the signal was actually read, 0..1; default 1).",
    "For an aggregate reconstruction state and measure three steps (skills/outcome-paths.md, “From a signal "
    "to our sales”): what one event is, how many of the market's units it stands for, and how many of those are ours "
    "under the instrument's competition mode (`hcb instrument competition`). The app keeps no number per signal: a "
    "word for `clarity`, `sellers` without a share or comps without `units_ours` cannot supply a volume model.",
    "events: `units_ours` (our expected units in the row's window under the mode), or `events_n` × `units_per_event` "
    "× `share`. comps: `units_ours` with `market_units`. vanished: `sale_share` optional for one unit. custom: "
    "`units_ours` or `p`. `units_cap`: the batch's units (the verdict reads min(units_ours, units_cap)).",
    "The competition columns of an aggregate reconstruction: `item` (the venue item; a grouped line: its line id), "
    "`window_start`, `window_end` (the row's selling window on the menus' clock), `market_units` (the market's units "
    "in it), `units_ours` (= units_<the instrument's mode>), `units_dump`, `units_equalize`, `units_preserve` (the "
    "what-if), `profit_dump|equalize|preserve` (optional), `competitors_t0`, `competitors_mean`, `window_coverage`. "
    "The app sums them, checks `sold` = (min(units_ours, units_cap) ≥ qty) and recomputes a sample from "
    "research/competition.parquet (skills/competition.md).",
    "match: `match` (0..1), or `match_kind` — one kind, or several joined by | (the lowest counts: a row's match is "
    "the lowest among the sales its outcome counts); `similar` reads `similarity` (0..1) and never exceeds its top.",
    "A line that groups venue items by features (tools/hcb_grouping.py): `match_kind` group_features with "
    "`similarity` = 1 − the largest score between a sale the outcome counts and the nearest of the menu's own offers; "
    "by similar descriptions (an embedding rule): `match_kind` group_embedding with `similarity` = 1 − the largest "
    "cosine distance ÷ the rule's limit (the kit writes both for each taped line, data/line_evidence.*). The "
    "business's own placed line (`hcb trade list` → `placed`): `match_kind` own.",
    "`method` (the labels report's method id) is required on events and custom rows.",
    "`evidence_price` (any family): the per-unit price at which the evidence shows the sale happened — a completed "
    "sale's price; a vanished listing's last posted price. A sale is evidenced only at or below the price the "
    "evidence shows: `hcb p34 validate` refuses a labelling method whose outcomes credit more "
    "(`labels.unevidenced_price` — the credited price is (profit + qty × unit_cost) ÷ qty), and `hcb recon score` "
    "warns. Rule 4 does not measure a row without it.",
    "A working feed showing presence then absence can alone support inferred demand at the last posted price. "
    "Use `same_listing` for the original listing even when our hypothetical resale would get another ID. "
    "Respect routine venue withdrawal, known cancellation and gaps. Do not count the displaced seller twice. "
    "For repricing state `active_ask` from the decision's rule at fill time. For long.asset compare that ask "
    "to `evidence_price` for original and equivalent offers alike. A missing price leaves the signal intact.",
    "The evidence file is your own (research/… or data/raw/…): never data/menus, data/sales, data/current_menu, "
    "data/catalog, and nothing under trades/, ledger/, memory/ or data/packs/. No evidence or score column may be a "
    "column of a P34 table — P34 would be sent it as a feature.",
    "`hcb recon score --in FILE` writes data/label_scores.parquet (one row per menu, key, qty — a duplicate is an "
    "error); `--out research/samples/NAME.parquet` writes a sample table instead; `--sample` scores and writes "
    "nothing. A family the member has not admitted is scored only with `--sample`.",
    "Re-score after every rebuild of the history: a labelled row with no score row reads no match once a score "
    "table exists, and the labels report checks the competition numbers of the newest score step.",
]


def schema_view() -> dict:
    """`hcb recon schema`: example rows per family, the rules, the families and the match kinds with their numbers."""
    table = CALIBRATION["match"]
    examples = {f: dict(EXAMPLES[f]) for f in FAMILIES}
    return {"ok": True, "example": examples, "examples": examples, "rules": list(RULES),
            "families": {f: FAMILY_WORDS[f] for f in FAMILIES}, "standard": list(STANDARD),
            "match_kinds": {**{k: table[k] for k in MATCH_KINDS if k not in RANGE_KINDS},
                            **{k: [table[lo], table[hi]] for k, (lo, hi) in RANGE_KINDS.items()}},
            "columns": {"evidence": ["menu", "key", "qty", "family", "method", "match", *EVIDENCE_EXTRA,
                                     *EVIDENCE_COLS],
                        "scores": list(OUT_COLS)},
            "competition": {"modes": ["dump", "equalize", "preserve"], "table": "research/competition.parquet",
                            "command": "hcb instrument competition", "skill": "skills/competition.md"},
            "table": f"data/{SCORES_NAME}.parquet"}


def _cmd_schema(ctx, body):
    return schema_view()


def _cmd_score(ctx, body):
    """`hcb recon score --in F [--out F] [--sample] [--replace]` — any robot run of the business, and a scheduler's script (its run is the scheduler's: a labels monitor re-scores the rows it adds)."""
    from .agent_api import Bad, _b, _emit
    b = _b(ctx)
    body = body or {}
    sample = bool(body.get("sample"))
    if not sample and not ctx.get("run_id"):
        raise Bad(WORDS["run"])
    src, out = body.get("src"), body.get("out") or None
    why = path_refusal(b["folder"], src, out, sample=sample)
    if why:
        raise Bad(why)
    admitted = STANDARD
    try:
        from . import risk
        admitted = tuple(risk.admitted_families(b))
    except Exception:
        admitted = STANDARD
    comp = None
    try:
        from . import competition
        cur = competition.current(b)
        comp = {"mode": cur["mode"], "fraction": (cur.get("params") or {}).get("preserve_fraction"),
                "react": competition.reacts(cur), "table": cur.get("table"), "fingerprint": cur.get("fingerprint")}
        legacy = not cur.get("complete")
    except Exception:
        comp, legacy = None, True
    nxt = None
    try:
        from . import risk_step
        nxt = {f: risk_step.admit_next(b, ctx, by="recon", family=f)
               for f in FAMILIES if f not in admitted}
    except Exception:
        nxt = None
    facts: list = []
    told: list[str] = []
    res = score_file(b["folder"], src, out, sample=sample, admitted=admitted, replace=bool(body.get("replace")),
                     admit_next=nxt, competition=comp, legacy=legacy, facts=facts)
    if facts and not res["errors"]:
        try:
            from . import label_balance
            told = label_balance.score_warnings(b, merge_facts(facts))
            if told:
                res.setdefault("warnings", []).extend(told)
        except Exception:
            pass
    del facts
    if res["errors"]:
        said = True
        ref = res.pop("refused", None)
        try:
            if ref:
                from . import risk_step
                said = risk_step.note_refused(b, ctx, families=ref.get("families") or [],
                                              methods=ref.get("methods") or [], by="recon_score",
                                              only=bool(ref.get("only"))) != risk_step.QUIET
        except Exception:
            said = True
        if said:
            _emit(ctx, "error", "reconstruction scores rejected:\n" + "\n".join(res["errors"][:ERRORS_MAX]))
        raise Bad(res["errors"])
    res.pop("refused", None)
    s = "" if res["rows"] == 1 else "s"
    if sample or not res["written"]:
        return {"ok": True, **res, "note": " ".join([WORDS["note_sample"].format(rows=res["rows"], s=s), *told])}
    live = res["path"] in tuple(f"data/{SCORES_NAME}{x}" for x in SCORE_SUFFIXES)
    if live:
        try:
            import time

            from . import db, p34
            risk_of = getattr(p34, "risk_of", None)
            if risk_of and risk_of(b):
                db.merge_meta(b["id"], p34_context_refresh={"at": time.time(), "by": "the app",
                                                            "why": "the reconstruction scores were rewritten"})
        except Exception as e:
            _emit(ctx, "error", f"the P34 context refresh could not be asked: {type(e).__name__}: {e}")
        try:
            from . import events
            events.state(b["id"], "data")
        except Exception:
            pass
    c = res.get("competition") or {}
    _emit(ctx, "tool", WORDS["event"].format(rows=res["written"], s=s, path=res["path"],
                                             wins=WORDS["event_wins"].format(sentence=c["sentence"])
                                             if c.get("sentence") else ""))
    note = WORDS["note_written"].format(rows=res["written"], s=s, path=res["path"])
    for w in res.get("warnings") or []:
        note += " " + w
    found = c.get("findings") or []
    if found:
        note += " " + WORDS["findings"].format(n=len(found), s="" if len(found) == 1 else "s", first=found[0])
    return {"ok": True, **res, "note": note}


COMMANDS = ("recon_schema", "recon_score")


def register_agent_commands() -> None:
    """`hcb recon schema | score` (app.py calls it once, after every module is imported)."""
    from .agent_api import handler
    for name, fn in (("recon_schema", _cmd_schema), ("recon_score", _cmd_score)):
        handler(name)(fn)
