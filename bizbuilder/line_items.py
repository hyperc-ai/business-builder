"""Line items: how an instrument's units are grouped into lines, and how bundling is handled."""
from __future__ import annotations

import copy
import hashlib
import importlib.util
import json
import logging
import math
import os
import pathlib
import re
import threading
from typing import Any

from . import db

_log = logging.getLogger(__name__)

VERSION = 1
ALGO = 1
NORM = 1
EMBED_ALGO = 1
METHODS = ("single_unit", "product_id", "features", "embedding")
BUNDLING = ("none", "bundle", "unbundle")
ID_KINDS = ("ticker", "upc", "ean", "asin", "isbn", "sku", "cusip", "venue_item_id", "title", "other")
COMBINE = ("weighted_mean", "max")
IDENTIFIABLE = ("yes", "some_venues", "no")
SINCE_SETTING = "instrument_line_items_since"
CONFIG_FILE = "data/line_items.config.json"
MANIFEST_FILE = "data/line_items.manifest.json"
MEMBERS_DIR = "data/line_members"
ANCHORS_STEM = "data/line_anchors"
KIT_FILE = "tools/hcb_grouping.py"
KIT_COLUMN_PREFIX = "li_"

DIR = pathlib.Path(__file__).resolve().parent / "data"
FILE = DIR / "instrument" / "line_items.json"
KIT_SRC = DIR / "grouping_kit" / "hcb_grouping.py"
KIT_META = "grouping_kit_sha"
OVERRIDE_NAME = "risk_calibration.json"
OVERRIDE_PART = "grouping"
OVERRIDE_BYTES_MAX = 1 << 20
TABLES = ("menus", "current_menu", "sales")
MEMBER_SUFFIXES = (".parquet", ".csv.gz")
SIDES = ("buy", "sell", "both")
ORDERS = ("cheapest_first", "member_named")
FEATURE_TYPES = ("number", "integer", "category")
SCALES = {"number": ("relative", "absolute"), "integer": ("relative", "absolute", "exact"), "category": ("exact",)}
AS_OF = ("decision",)
SALES_BY = ("member", "features", "embedding")
SALES_BY_OF = {"features": ("member", "features"), "embedding": ("member", "embedding")}
EMBED_DIMS = (32, 4096)
STORE_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]{0,63}$")
AGG_RULES = ("cheapest_first", "custom")
AGG_PRICES = ("median", "min", "anchor")
LEVELS = ("production", "testing", "unsupported")
GROUPED = ("product_id", "features", "embedding")

TOP_KEYS = ("version", "grouping", "bundling", "venues", "identifiable", "identifiable_note", "relaxed")
GROUPING_KEYS = ("method", "within", "id", "features", "combine", "threshold", "widen_to", "sales_by", "embedding",
                 "aggregate", "why")
METHOD_FIELDS = {"single_unit": (), "product_id": ("id",),
                 "features": ("features", "combine", "threshold", "widen_to", "sales_by"),
                 "embedding": ("embedding", "sales_by")}
ID_KEYS = ("level", "levels")
LEVEL_KEYS = ("name", "kind", "menu_column", "sales_column")
FEATURE_KEYS = ("menu_column", "sales_column", "type", "scale", "tolerance", "weight", "as_of", "why")
EMBEDDING_KEYS = ("model", "model_version", "dimensions", "store", "text", "sales_text", "distance", "threshold",
                  "widen_to")
AGG_KEYS = ("rule", "price", "max_options")
BUNDLING_KEYS = ("mode", "units", "ratio", "note")
VENUE_KEYS = ("venue", "side", "id_column", "item_id", "maps", "order")
RELAXED_KEYS = ("steps", "from")

COLUMN_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]{0,63}$")
CONTROL_RE = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")
FP_RE = re.compile(r"^[0-9a-f]{16}$")
_FALLBACK_LIMITS = {"text_max": 400, "name_max": 80, "within_max": 6, "id_levels_max": 4, "features_max": 12,
                    "text_columns_max": 6, "venues_max": 12, "why_min": 10, "relaxed_steps_max": 100}

WORDS = {
    "object": "line_items: a JSON object {version: 1, grouping, bundling, venues, identifiable} "
              "(`hcb instrument lines` shows the choices)",
    "version": "line_items.version: {v!r} is not a supported version (this app reads version 1)",
    "unknown": "{where}: `{k}` is not a field here ({keys})",
    "part": "{where}: a JSON object",
    "list": "{where}: a list",
    "text": "{where}: text of at most {n} characters without control characters",
    "secret": "{where}: holds a password, key or token — never write a secret into the instrument",
    "column": "{where}: `{v}` is not a column name (a letter or _ first, then letters, digits or _, at most 64)",
    "refused": "{where}: `{v}` cannot be used to group items — it is an outcome or a structure column of the tables "
               "(grouping never looks at what happened afterwards)",
    "kit_column": "{where}: `{v}` — names starting `li_` are the grouping kit's own columns",
    "choice": "{where}: {v!r} is not one of {ids}",
    "too_many": "{where}: at most {n}",
    "duplicate": "{where}: `{v}` is named twice",
    "within_single": "grouping.within: a single unit is its own line — nothing to keep it within",
    "only_with": "grouping.{k}: only with the method {methods} (this record's method is {method})",
    "level": "grouping.id.level: {v!r} is not one of the id levels (0 to {n})",
    "number": "{where}: a finite number",
    "positive": "{where}: more than 0",
    "whole": "{where}: a whole number",
    "exact_extra": "{where}: an exact feature has no {k} (it must be equal)",
    "why_short": "{where}: say why in at least {n} characters",
    "no_tolerance": "grouping.features: at least one feature with a tolerance (number or integer, relative or "
                    "absolute) — features that must all be equal are a product ID",
    "as_of": "{where}: {v!r} — the only value is \"decision\" (the value known when the menu was decided)",
    "threshold": "grouping.threshold: more than 0, at most 1",
    "widen_to": "grouping.widen_to: from the threshold ({t}) up to 1 — how far the threshold may be widened without "
                "a new record",
    "emb_threshold": "grouping.embedding.threshold: more than 0, at most 1 (a cosine distance)",
    "emb_widen_to": "grouping.embedding.widen_to: from the threshold ({t}) up to 1 — how far the threshold may be "
                    "widened without a new record (blank: never widened)",
    "dimensions": "grouping.embedding.dimensions: a whole number from {lo} to {hi} (the width of the stored vectors)",
    "store": "grouping.embedding.store: a store name — a letter or digit first, then letters, digits, _ or -, at "
             "most 64 (text/stores/<name>/ in the business folder)",
    "distance": "grouping.embedding.distance: \"cosine\"",
    "max_options": "grouping.aggregate.max_options: null (every option) or a whole number of at least 2",
    "ratio": "bundling.ratio: more than 1 (how many are joined or split per line)",
    "bundle_none": "bundling.{k}: only with bundle or unbundle",
    "order_side": "{where}: only a venue the business buys on says which items an order buys",
    "identifiable_yes": "identifiable: \"yes\" needs the id column of every venue ({venues} has none)",
    "relaxed": "relaxed: {{steps: a whole number from 0, from: a rule id or \"\"}}",
    "not_recorded": "NOT RECORDED: the instrument does not say how units are grouped or how bundling is handled "
                    "(`hcb instrument lines`, then `hcb instrument lines set …`)",
    "draft": "DRAFT — missing: {missing}",
    "unsupported": "NOT SUPPORTED YET: {why}",
    "testing": "STILL BEING PROVEN: {why}",
    "status.complete": "Complete",
    "status.draft": "Draft — missing {missing}",
    "status.none": "Not recorded",
    "rule": "every historical menu, the task menu and the sales tape are built with this rule "
            "(tools/hcb_grouping.py; `hcb instrument lines`)",
    "what.coarser_id": "product ID on {to} instead of {frm}",
    "what.widen": "similar features up to {to} instead of {frm}",
    "what.widen_embedding": "similar descriptions up to a cosine distance of {to} instead of {frm}",
    "emb.summary": "similar descriptions — {text}, cosine distance ≤ {limit} ({model}, {dims} dims)",
    "emb.grouping": "similar descriptions — {text}; same line up to a cosine distance of {limit} from the line's "
                    "first item{widen}; {model}, {dims} dims, the stored vectors of `{store}`{pin}; sales are matched "
                    "by {by}",
    "emb.widen": " (may be widened to {to})",
    "emb.pin": " (recorded with {pin})",
    "emb.by_member": "the venue item a sale names",
    "emb.by_text": "similar descriptions of {cols}",
    "what.method": "another grouping rule than {frm} (a robot proposes it, you decide)",
    "status.robot_fills": "The robot fills the details",
    "badge.none": "Not recorded",
    "badge.choose": "Not complete — choose {missing}",
    "badge.invalid": "Not valid",
    "badge.robot_fills": "The robot fills the details",
    "badge.unsupported": "Not supported yet",
    "badge.testing": "In testing",
    "badge.recorded": "Recorded",
    "member.grouping.method": "the grouping",
    "member.bundling.mode": "the bundling",
    "robot_fills": ("the member chose {choices}; the robot fills the details from evidence — missing: {missing} "
                    "(`hcb instrument lines set …` with only those parts: the member's choices stay)"),
}

MEMBER_PATHS = ("grouping.method", "bundling.mode")



_lock = threading.Lock()
_cache: dict[str, Any] = {"key": None, "doc": {}}
_ocache: dict[str, Any] = {"key": None, "values": {}}
_kcache: dict[str, Any] = {"key": None, "mod": None}


def enabled() -> bool:
    """The switch: environment HCB_LINE_ITEMS other than `off`."""
    return os.environ.get("HCB_LINE_ITEMS", "").strip().lower() != "off"


def registry() -> dict:
    """data/instrument/line_items.json, read again when it changes; {} when it is missing or unreadable."""
    try:
        key = FILE.stat().st_mtime_ns
    except OSError:
        return {}
    with _lock:
        if _cache["key"] != key:
            try:
                doc = json.loads(FILE.read_text(encoding="utf-8"))
            except Exception as e:
                _log.warning("line items: the registry could not be read (%s)", e)
                doc = {}
            _cache["doc"] = doc if isinstance(doc, dict) else {}
            _cache["key"] = key
        return _cache["doc"]


def _limit(name: str) -> int:
    v = (registry().get("limits") or {}).get(name)
    return int(v) if isinstance(v, int) and not isinstance(v, bool) and v > 0 else _FALLBACK_LIMITS[name]


def _override_path() -> pathlib.Path:
    try:
        return pathlib.Path(db.config.HOME) / OVERRIDE_NAME
    except Exception:
        home = os.environ.get("HCB_HOME") or str(pathlib.Path.home() / ".hyperc-business")
        return pathlib.Path(home) / OVERRIDE_NAME


def _override() -> dict:
    """The `grouping` part of <HCB_HOME>/risk_calibration.json — {} when there is none."""
    try:
        p = _override_path()
        if p.is_symlink() or not p.is_file():
            return {}
        st = p.stat()
        key = (str(p), st.st_mtime_ns, st.st_size)
        with _lock:
            if _ocache["key"] == key:
                return _ocache["values"]
        values: dict = {}
        if st.st_size <= OVERRIDE_BYTES_MAX:
            data = json.loads(p.read_text(encoding="utf-8"))
            part = data.get(OVERRIDE_PART) if isinstance(data, dict) else None
            values = part if isinstance(part, dict) else {}
        with _lock:
            _ocache["key"], _ocache["values"] = key, values
        return values
    except Exception as e:
        _log.warning("line items: the calibration override was not applied (%s)", e)
        return {}


def calibration() -> dict:
    out = dict(registry().get("calibration") or {})
    for k, v in _override().items():
        if k not in out:
            continue
        d = out[k]
        if isinstance(v, bool) or not isinstance(v, (int, float)) or not math.isfinite(v) or v < 0:
            continue
        if isinstance(d, int) and not isinstance(d, bool):
            if float(v).is_integer():
                out[k] = int(v)
        else:
            out[k] = float(v)
    return out


def cal(key: str) -> Any:
    """One calibration value (KeyError for a name that is none)."""
    return calibration()[key]


def refused_columns() -> frozenset[str]:
    """Names never a `within`, an id or a feature column (no outcome hindsight): the tables' outcome and structure columns and the reconstruction evidence names."""
    return frozenset(str(c) for c in registry().get("refused_columns") or ())


def column_refusal(name: str, where: str = "column") -> str | None:
    """Why `name` cannot be a within / id / feature column — None when it can."""
    if not isinstance(name, str) or not COLUMN_RE.match(name):
        return WORDS["column"].format(where=where, v=str(name)[:80])
    if name.lower().startswith(KIT_COLUMN_PREFIX):
        return WORDS["kit_column"].format(where=where, v=name)
    low = {c.lower() for c in refused_columns()}
    if name in refused_columns() or name.lower() in low:
        return WORDS["refused"].format(where=where, v=name)
    return None


def _by_id(items: Any) -> dict[str, dict]:
    return {x["id"]: x for x in items or [] if isinstance(x, dict) and "id" in x}


def _label(kind: str, oid: str, key: str = "label") -> str:
    reg = registry()
    src = (reg.get("aggregate") or {}).get(kind[4:]) if kind.startswith("agg.") else reg.get(kind)
    return str((_by_id(src).get(oid) or {}).get(key) or oid)



def empty_report() -> dict:
    return {"status": "", "missing": [], "errors": [], "missing_member": [], "missing_agent": [],
            "robot_fills": False}


def owner_of(path: Any) -> str:
    p = str(path or "")
    if p in MEMBER_PATHS:
        return "member"
    if p == "relaxed" or p.startswith("relaxed."):
        return "app"
    return "agent"


def committable(rep: dict | None) -> bool:
    """A section's report says it may be committed by the member: no error and none of the member's choices missing — the robot's details may still be (it fills them: `robot_fills`)."""
    rep = rep or {}
    if rep.get("errors") or rep.get("status") not in ("complete", "draft"):
        return False
    if "missing_member" not in rep:
        return rep.get("status") == "complete"
    return not rep.get("missing_member")


def _blank(v: Any) -> bool:
    return v is None or (isinstance(v, str) and not v.strip()) or (isinstance(v, (list, dict)) and not v)


def _num(v: Any) -> float | None:
    if isinstance(v, bool) or v is None:
        return None
    if isinstance(v, str):
        try:
            v = float(v.strip())
        except ValueError:
            return None
    if not isinstance(v, (int, float)):
        return None
    try:
        f = float(v)
    except OverflowError:
        return None
    return f if math.isfinite(f) else None


def _plain(f: float) -> int | float:
    return int(f) if float(f).is_integer() and abs(f) < 2 ** 53 else float(f)


def _unknown(errs: list[str], d: dict, keys: tuple, where: str) -> None:
    for k in d:
        if k not in keys:
            errs.append(WORDS["unknown"].format(where=where or "line_items", k=str(k)[:60], keys=", ".join(keys)))


def _text(errs: list[str], v: Any, where: str, n: int | None = None) -> str:
    n = n or _limit("text_max")
    if v is None:
        return ""
    if not isinstance(v, str):
        errs.append(WORDS["text"].format(where=where, n=n))
        return ""
    s = v.strip()
    if len(s) > n or CONTROL_RE.search(s):
        errs.append(WORDS["text"].format(where=where, n=n))
        return ""
    return s


def _col(errs: list[str], v: Any, where: str) -> str:
    if _blank(v):
        return ""
    why = column_refusal(v, where)
    if why:
        errs.append(why)
        return ""
    return v


def _choice(errs: list[str], miss: list[str], v: Any, ids: tuple, where: str) -> str:
    if _blank(v):
        miss.append(where)
        return ""
    if v not in ids:
        errs.append(WORDS["choice"].format(where=where, v=v if isinstance(v, (str, int, float)) else type(v).__name__,
                                           ids=", ".join(ids)))
        return ""
    return v


def _cols(errs: list[str], v: Any, where: str, most: int) -> list[str]:
    if _blank(v):
        return []
    if not isinstance(v, list):
        errs.append(WORDS["list"].format(where=where))
        return []
    out: list[str] = []
    for i, c in enumerate(v):
        name = _col(errs, c, f"{where}[{i}]")
        if name and name in out:
            errs.append(WORDS["duplicate"].format(where=where, v=name))
        elif name:
            out.append(name)
    if len(out) > most:
        errs.append(WORDS["too_many"].format(where=where, n=most))
        out = out[:most]
    return out


def _price_like(*names: str) -> bool:
    words = {str(w).lower() for w in registry().get("price_words") or ()}
    for n in names:
        if n and words & set(re.split(r"[^a-z0-9]+|_", n.lower())):
            return True
    return False


def _realised(name: str) -> bool:
    return bool(name) and name.lower() in {str(c).lower() for c in registry().get("realised_price_columns") or ()}


def _part_empty(k: str, v: Any) -> bool:
    """A method's own field counts as absent when it is blank or only an empty frame of itself."""
    if _blank(v):
        return True
    if k == "id" and isinstance(v, dict):
        return _blank(v.get("levels"))
    if k == "embedding" and isinstance(v, dict):
        return all(_blank(v.get(x)) for x in ("model", "model_version", "store", "text", "sales_text"))
    return False


def _clean_id(raw: Any, errs: list[str], miss: list[str]) -> dict:
    out: dict[str, Any] = {"level": 0, "levels": []}
    if _blank(raw):
        miss.append("grouping.id.levels")
        return out
    if not isinstance(raw, dict):
        errs.append(WORDS["part"].format(where="grouping.id"))
        return out
    _unknown(errs, raw, ID_KEYS, "grouping.id")
    levels = raw.get("levels")
    if _blank(levels):
        miss.append("grouping.id.levels")
        levels = []
    elif not isinstance(levels, list):
        errs.append(WORDS["list"].format(where="grouping.id.levels"))
        levels = []
    most = _limit("id_levels_max")
    if len(levels) > most:
        errs.append(WORDS["too_many"].format(where="grouping.id.levels", n=most))
        levels = levels[:most]
    seen: set[tuple] = set()
    for i, lv in enumerate(levels):
        where = f"grouping.id.levels[{i}]"
        if not isinstance(lv, dict):
            errs.append(WORDS["part"].format(where=where))
            continue
        _unknown(errs, lv, LEVEL_KEYS, where)
        one = {"name": _text(errs, lv.get("name"), f"{where}.name", _limit("name_max")),
               "kind": _choice(errs, miss, lv.get("kind"), ID_KINDS, f"{where}.kind"),
               "menu_column": _col(errs, lv.get("menu_column"), f"{where}.menu_column"),
               "sales_column": _col(errs, lv.get("sales_column"), f"{where}.sales_column")}
        for k in ("name", "menu_column", "sales_column"):
            if not one[k] and _blank(lv.get(k)):
                miss.append(f"{where}.{k}")
        pair = (one["menu_column"], one["sales_column"])
        if all(pair) and pair in seen:
            errs.append(WORDS["duplicate"].format(where="grouping.id.levels", v=one["menu_column"]))
        seen.add(pair)
        out["levels"].append(one)
    lvl = raw.get("level", 0)
    n = _num(lvl) if lvl is not None else 0.0
    if n is None or not n.is_integer() or not 0 <= n < max(len(out["levels"]), 1):
        errs.append(WORDS["level"].format(v=lvl, n=max(len(out["levels"]) - 1, 0)))
        n = 0.0
    out["level"] = int(n)
    return out


def _clean_features(g: dict, errs: list[str], miss: list[str]) -> dict:
    out: dict[str, Any] = {"features": []}
    sales_by = _choice(errs, miss, g.get("sales_by"), SALES_BY_OF["features"], "grouping.sales_by")
    raw = g.get("features")
    if _blank(raw):
        miss.append("grouping.features")
        raw = []
    elif not isinstance(raw, list):
        errs.append(WORDS["list"].format(where="grouping.features"))
        raw = []
    most = _limit("features_max")
    if len(raw) > most:
        errs.append(WORDS["too_many"].format(where="grouping.features", n=most))
        raw = raw[:most]
    seen: set[str] = set()
    for i, f in enumerate(raw):
        where = f"grouping.features[{i}]"
        if not isinstance(f, dict):
            errs.append(WORDS["part"].format(where=where))
            continue
        _unknown(errs, f, FEATURE_KEYS, where)
        one: dict[str, Any] = {"menu_column": _col(errs, f.get("menu_column"), f"{where}.menu_column")}
        if not one["menu_column"] and _blank(f.get("menu_column")):
            miss.append(f"{where}.menu_column")
        elif one["menu_column"] in seen:
            errs.append(WORDS["duplicate"].format(where="grouping.features", v=one["menu_column"]))
        seen.add(one["menu_column"])
        sc = _col(errs, f.get("sales_column"), f"{where}.sales_column")
        if sc:
            one["sales_column"] = sc
        elif _blank(f.get("sales_column")) and sales_by == "features":
            miss.append(f"{where}.sales_column")
        typ = _choice(errs, miss, f.get("type"), FEATURE_TYPES, f"{where}.type")
        one["type"] = typ
        scale = _choice(errs, miss, f.get("scale"), SCALES.get(typ) or tuple(dict.fromkeys(
            s for v in SCALES.values() for s in v)), f"{where}.scale")
        one["scale"] = scale
        if scale == "exact":
            for k in ("tolerance", "weight"):
                if not _blank(f.get(k)):
                    errs.append(WORDS["exact_extra"].format(where=f"{where}.{k}", k=k))
        elif scale:
            for k in ("tolerance", "weight"):
                if _blank(f.get(k)):
                    miss.append(f"{where}.{k}")
                    continue
                n = _num(f.get(k))
                if n is None:
                    errs.append(WORDS["number"].format(where=f"{where}.{k}"))
                elif n <= 0:
                    errs.append(WORDS["positive"].format(where=f"{where}.{k}"))
                else:
                    one[k] = _plain(n)
        as_of = f.get("as_of")
        if not _blank(as_of):
            if as_of not in AS_OF:
                errs.append(WORDS["as_of"].format(where=f"{where}.as_of", v=as_of))
            elif typ == "number":
                one["as_of"] = as_of
        elif typ == "number" and _price_like(one["menu_column"], sc):
            miss.append(f"{where}.as_of")
        why = _text(errs, f.get("why"), f"{where}.why")
        if not why and _blank(f.get("why")):
            miss.append(f"{where}.why")
        elif why and len(why) < _limit("why_min"):
            errs.append(WORDS["why_short"].format(where=f"{where}.why", n=_limit("why_min")))
        one["why"] = why
        out["features"].append(one)
    if out["features"] and all(f.get("scale") for f in out["features"]) and \
            not any(f["scale"] != "exact" for f in out["features"]):
        errs.append(WORDS["no_tolerance"])
    out["combine"] = _choice(errs, miss, g.get("combine"), COMBINE, "grouping.combine")
    thr = None
    if _blank(g.get("threshold")):
        miss.append("grouping.threshold")
    else:
        thr = _num(g.get("threshold"))
        if thr is None or not 0 < thr <= 1:
            errs.append(WORDS["threshold"])
            thr = None
    out["threshold"] = _plain(thr) if thr is not None else None
    wid = None
    if _blank(g.get("widen_to")):
        miss.append("grouping.widen_to")
    else:
        wid = _num(g.get("widen_to"))
        if wid is None or not (thr if thr is not None else 0.0) <= wid <= 1 or wid <= 0:
            errs.append(WORDS["widen_to"].format(t=_plain(thr) if thr is not None else "not set"))
            wid = None
    out["widen_to"] = _plain(wid) if wid is not None else None
    out["sales_by"] = sales_by
    return out


def _clean_embedding(raw: Any, errs: list[str], miss: list[str]) -> dict:
    out: dict[str, Any] = {"model": "", "model_version": "", "dimensions": None, "store": "", "text": [],
                           "sales_text": [], "distance": "cosine", "threshold": None, "widen_to": None}
    if _blank(raw):
        miss.append("grouping.embedding")
        return out
    if not isinstance(raw, dict):
        errs.append(WORDS["part"].format(where="grouping.embedding"))
        return out
    _unknown(errs, raw, EMBEDDING_KEYS, "grouping.embedding")
    for k, n in (("model", _limit("name_max")), ("model_version", _limit("text_max"))):
        out[k] = _text(errs, raw.get(k), f"grouping.embedding.{k}", n)
        if not out[k] and _blank(raw.get(k)):
            miss.append(f"grouping.embedding.{k}")
    dims = raw.get("dimensions")
    if _blank(dims):
        miss.append("grouping.embedding.dimensions")
    else:
        n = _num(dims)
        lo, hi = EMBED_DIMS
        if n is None or not n.is_integer() or not lo <= n <= hi:
            errs.append(WORDS["dimensions"].format(lo=lo, hi=hi))
        else:
            out["dimensions"] = int(n)
    store = raw.get("store")
    if _blank(store):
        miss.append("grouping.embedding.store")
    elif not isinstance(store, str) or not STORE_RE.match(store.strip()):
        errs.append(WORDS["store"])
    else:
        out["store"] = store.strip()
    out["text"] = _cols(errs, raw.get("text"), "grouping.embedding.text", _limit("text_columns_max"))
    if not out["text"] and _blank(raw.get("text")):
        miss.append("grouping.embedding.text")
    out["sales_text"] = _cols(errs, raw.get("sales_text"), "grouping.embedding.sales_text",
                              _limit("text_columns_max"))
    if not _blank(raw.get("distance")) and raw.get("distance") != "cosine":
        errs.append(WORDS["distance"])
    thr = None
    if _blank(raw.get("threshold")):
        miss.append("grouping.embedding.threshold")
    else:
        thr = _num(raw.get("threshold"))
        if thr is None or not 0 < thr <= 1:
            errs.append(WORDS["emb_threshold"])
            thr = None
        else:
            out["threshold"] = _plain(thr)
    if not _blank(raw.get("widen_to")):
        wid = _num(raw.get("widen_to"))
        if wid is None or wid <= 0 or wid > 1 or (thr is not None and wid < thr):
            errs.append(WORDS["emb_widen_to"].format(t=_plain(thr) if thr is not None else "not set"))
        else:
            out["widen_to"] = _plain(wid)
    return out


def _clean_aggregate(raw: Any, errs: list[str], miss: list[str], required: bool) -> dict | None:
    if _blank(raw):
        if required:
            miss.append("grouping.aggregate")
        return None
    if not isinstance(raw, dict):
        errs.append(WORDS["part"].format(where="grouping.aggregate"))
        return None
    _unknown(errs, raw, AGG_KEYS, "grouping.aggregate")
    out: dict[str, Any] = {"rule": _choice(errs, miss, raw.get("rule"), AGG_RULES, "grouping.aggregate.rule"),
                           "price": _choice(errs, miss, raw.get("price"), AGG_PRICES, "grouping.aggregate.price"),
                           "max_options": None}
    mo = raw.get("max_options")
    if not _blank(mo):
        n = _num(mo)
        if n is None or not n.is_integer() or n < 2:
            errs.append(WORDS["max_options"])
        else:
            out["max_options"] = int(n)
    return out


def _clean_grouping(raw: Any, errs: list[str], miss: list[str]) -> dict:
    if _blank(raw):
        miss.append("grouping.method")
        return {"method": ""}
    if not isinstance(raw, dict):
        errs.append(WORDS["part"].format(where="grouping"))
        return {"method": ""}
    _unknown(errs, raw, GROUPING_KEYS, "grouping")
    method = _choice(errs, miss, raw.get("method"), METHODS, "grouping.method")
    out: dict[str, Any] = {"method": method}
    within = _cols(errs, raw.get("within"), "grouping.within", _limit("within_max"))
    if method == "single_unit":
        if within or not _blank(raw.get("within")):
            errs.append(WORDS["within_single"])
    elif method:
        out["within"] = within
    if method:
        owners: dict[str, list[str]] = {}
        for owner, fields in METHOD_FIELDS.items():
            for k in fields:
                owners.setdefault(k, []).append(owner)
        for k, ms in owners.items():
            if k not in METHOD_FIELDS[method] and not _part_empty(k, raw.get(k)):
                errs.append(WORDS["only_with"].format(k=k, methods=" or ".join(ms), method=method))
    if method == "product_id":
        out["id"] = _clean_id(raw.get("id"), errs, miss)
    elif method == "features":
        out.update(_clean_features(raw, errs, miss))
    elif method == "embedding":
        out["embedding"] = _clean_embedding(raw.get("embedding"), errs, miss)
        sb = raw.get("sales_by")
        if _blank(sb):
            out["sales_by"] = "member"
        elif sb not in SALES_BY_OF["embedding"]:
            errs.append(WORDS["choice"].format(where="grouping.sales_by",
                                               v=sb if isinstance(sb, (str, int, float)) else type(sb).__name__,
                                               ids=", ".join(SALES_BY_OF["embedding"])))
            out["sales_by"] = ""
        else:
            out["sales_by"] = sb
    agg = _clean_aggregate(raw.get("aggregate"), errs, miss, required=bool(method) and method != "single_unit")
    if agg is not None and method != "single_unit":
        out["aggregate"] = agg
    out["why"] = _text(errs, raw.get("why"), "grouping.why")
    if not out["why"] and _blank(raw.get("why")):
        miss.append("grouping.why")
    return out


def _clean_bundling(raw: Any, errs: list[str], miss: list[str]) -> dict:
    out: dict[str, Any] = {"mode": "", "units": "", "ratio": None, "note": ""}
    if _blank(raw):
        miss.append("bundling.mode")
        return out
    if not isinstance(raw, dict):
        errs.append(WORDS["part"].format(where="bundling"))
        return out
    _unknown(errs, raw, BUNDLING_KEYS, "bundling")
    mode = out["mode"] = _choice(errs, miss, raw.get("mode"), BUNDLING, "bundling.mode")
    out["note"] = _text(errs, raw.get("note"), "bundling.note")
    units = _text(errs, raw.get("units"), "bundling.units")
    if mode == "none":
        for k in ("units", "ratio"):
            if not _blank(raw.get(k)):
                errs.append(WORDS["bundle_none"].format(k=k))
        return out
    out["units"] = units
    if mode and not units and _blank(raw.get("units")):
        miss.append("bundling.units")
    if _blank(raw.get("ratio")):
        if mode:
            miss.append("bundling.ratio")
    else:
        n = _num(raw.get("ratio"))
        if n is None or n <= 1:
            errs.append(WORDS["ratio"])
        else:
            out["ratio"] = _plain(n)
    return out


def _clean_venues(raw: Any, errs: list[str], miss: list[str], method: str) -> list[dict]:
    if _blank(raw):
        miss.append("venues")
        return []
    if not isinstance(raw, list):
        errs.append(WORDS["list"].format(where="venues"))
        return []
    most = _limit("venues_max")
    if len(raw) > most:
        errs.append(WORDS["too_many"].format(where="venues", n=most))
        raw = raw[:most]
    out: list[dict] = []
    seen: set[tuple] = set()
    for i, v in enumerate(raw):
        where = f"venues[{i}]"
        if not isinstance(v, dict):
            errs.append(WORDS["part"].format(where=where))
            continue
        _unknown(errs, v, VENUE_KEYS, where)
        one: dict[str, Any] = {"venue": _text(errs, v.get("venue"), f"{where}.venue", _limit("name_max")),
                               "side": _choice(errs, miss, v.get("side"), SIDES, f"{where}.side"),
                               "id_column": _col(errs, v.get("id_column"), f"{where}.id_column"),
                               "item_id": _text(errs, v.get("item_id"), f"{where}.item_id"),
                               "maps": _text(errs, v.get("maps"), f"{where}.maps")}
        for k in ("venue", "id_column", "item_id", "maps"):
            if not one[k] and _blank(v.get(k)):
                miss.append(f"{where}.{k}")
        order = v.get("order")
        buys = one["side"] in ("buy", "both")
        if not _blank(order):
            if not buys and one["side"]:
                errs.append(WORDS["order_side"].format(where=f"{where}.order"))
            elif order not in ORDERS:
                errs.append(WORDS["choice"].format(where=f"{where}.order", v=order, ids=", ".join(ORDERS)))
            elif method in GROUPED:
                one["order"] = order
        elif buys and method in GROUPED:
            miss.append(f"{where}.order")
        pair = (one["venue"].casefold(), one["side"])
        if one["venue"] and one["side"] and pair in seen:
            errs.append(WORDS["duplicate"].format(where="venues", v=f"{one['venue']} ({one['side']})"))
        seen.add(pair)
        out.append(one)
    if not out and not errs:
        miss.append("venues")
    return out


def texts(li: dict | None) -> list[tuple[str, str]]:
    out: list[tuple[str, str]] = []
    if not isinstance(li, dict):
        return out
    g = li.get("grouping") if isinstance(li.get("grouping"), dict) else {}
    out.append(("line_items.grouping.why", g.get("why") or ""))
    idp = g.get("id") if isinstance(g.get("id"), dict) else {}
    rows = lambda v: [(i, x) for i, x in enumerate(v if isinstance(v, list) else []) if isinstance(x, dict)]
    for i, lv in rows(idp.get("levels")):
        out.append((f"line_items.grouping.id.levels[{i}].name", lv.get("name") or ""))
    for i, f in rows(g.get("features")):
        out.append((f"line_items.grouping.features[{i}].why", f.get("why") or ""))
    emb = g.get("embedding") if isinstance(g.get("embedding"), dict) else {}
    out += [(f"line_items.grouping.embedding.{k}", emb.get(k) or "") for k in ("model", "model_version", "store")]
    b = li.get("bundling") if isinstance(li.get("bundling"), dict) else {}
    out += [(f"line_items.bundling.{k}", b.get(k) or "") for k in ("units", "note")]
    for i, v in rows(li.get("venues")):
        out += [(f"line_items.venues[{i}].{k}", v.get(k) or "") for k in ("venue", "item_id", "maps")]
    out.append(("line_items.identifiable_note", li.get("identifiable_note") or ""))
    return [(w, t) for w, t in out if isinstance(t, str) and t]


def _secrets(errs: list[str], li: dict) -> None:
    try:
        from . import secretscan
        values = secretscan.own_values()
        for where, t in texts(li):
            if secretscan.refusal(t, where, values=values):
                errs.append(WORDS["secret"].format(where=where))
    except Exception:
        pass


def clean(raw: Any, *, app: bool = False) -> tuple[dict | None, dict]:
    rep = empty_report()
    try:
        return _clean(raw, rep, app)
    except Exception as e:
        rep["errors"].append(f"line_items: could not be read ({type(e).__name__})")
        return None, rep


def _clean(raw: Any, rep: dict, app: bool) -> tuple[dict | None, dict]:
    errs, miss = rep["errors"], rep["missing"]
    if isinstance(raw, (str, bytes)) and raw.strip():
        try:
            raw = json.loads(raw)
        except ValueError:
            errs.append(WORDS["object"])
            return None, rep
    if _blank(raw):
        return None, rep
    if not isinstance(raw, dict):
        errs.append(WORDS["object"])
        return None, rep
    v = raw.get("version", VERSION)
    if isinstance(v, bool) or not isinstance(v, (int, float)) or v != VERSION:
        errs.append(WORDS["version"].format(v=v))
        return None, rep
    _unknown(errs, raw, TOP_KEYS, "")
    out: dict[str, Any] = {"version": VERSION}
    g = out["grouping"] = _clean_grouping(raw.get("grouping"), errs, miss)
    out["bundling"] = _clean_bundling(raw.get("bundling"), errs, miss)
    out["venues"] = _clean_venues(raw.get("venues"), errs, miss, g.get("method") or "")
    out["identifiable"] = _choice(errs, miss, raw.get("identifiable"), IDENTIFIABLE, "identifiable")
    out["identifiable_note"] = _text(errs, raw.get("identifiable_note"), "identifiable_note")
    if out["identifiable"] in ("some_venues", "no") and not out["identifiable_note"] \
            and _blank(raw.get("identifiable_note")):
        miss.append("identifiable_note")
    if out["identifiable"] == "yes":
        bare = [x.get("venue") or f"venue {i + 1}" for i, x in enumerate(out["venues"]) if not x.get("id_column")]
        if bare:
            errs.append(WORDS["identifiable_yes"].format(venues=", ".join(bare)))
    if app and not _blank(raw.get("relaxed")):
        r = raw.get("relaxed")
        steps = _num(r.get("steps", 0)) if isinstance(r, dict) else None
        frm = (r.get("from") or "") if isinstance(r, dict) else None
        if steps is None or not steps.is_integer() or not 0 <= steps <= _limit("relaxed_steps_max") \
                or not isinstance(frm, str) or (frm and not FP_RE.match(frm)) \
                or any(k not in RELAXED_KEYS for k in r):
            errs.append(WORDS["relaxed"])
        elif steps or frm:
            out["relaxed"] = {"steps": int(steps), "from": frm}
    _secrets(errs, out)
    rep["missing"] = list(dict.fromkeys(miss))
    rep["errors"] = list(dict.fromkeys(errs))
    rep["status"] = "complete" if not rep["missing"] and not rep["errors"] else "draft"
    rep["missing_member"] = [m for m in rep["missing"] if owner_of(m) == "member"]
    rep["missing_agent"] = [m for m in rep["missing"] if owner_of(m) != "member"]
    rep["robot_fills"] = bool(not rep["errors"] and not rep["missing_member"] and rep["missing_agent"])
    return out, rep


def report(li: dict | None) -> dict:
    """The report of a stored (already clean) section."""
    return clean(li, app=True)[1]



def member_keys(li: Any) -> tuple[str, str]:
    li = li if isinstance(li, dict) else {}
    g = li.get("grouping") if isinstance(li.get("grouping"), dict) else {}
    bd = li.get("bundling") if isinstance(li.get("bundling"), dict) else {}
    m, mode = g.get("method"), bd.get("mode")
    return (m if isinstance(m, str) else "", mode if isinstance(mode, str) else "")


def carry(draft: Any, cur: Any) -> dict:
    try:
        d = draft if isinstance(draft, dict) else {}
        c = copy.deepcopy(cur) if isinstance(cur, dict) else {}
        method, mode = member_keys(d)
        cg = c.get("grouping") if isinstance(c.get("grouping"), dict) else {}
        cb = c.get("bundling") if isinstance(c.get("bundling"), dict) else {}
        g: dict[str, Any] = {"method": method}
        if method and method == cg.get("method"):
            g.update({k: v for k, v in cg.items() if k != "method"})
        elif method:
            if method != "single_unit" and cg.get("within"):
                g["within"] = cg["within"]
            if method in GROUPED and cg.get("method") in GROUPED and cg.get("aggregate"):
                g["aggregate"] = cg["aggregate"]
            own = set(METHOD_FIELDS.get(cg["method"], ())) if isinstance(cg.get("method"), str) else set()
            g.update({k: cg[k] for k in METHOD_FIELDS.get(method, ()) if k in cg and k not in own})
            if cg.get("why"):
                g["why"] = cg["why"]
        b: dict[str, Any] = {"mode": mode}
        if mode and mode == cb.get("mode"):
            b.update({k: v for k, v in cb.items() if k != "mode"})
        elif cb.get("note"):
            b["note"] = cb["note"]
        out: dict[str, Any] = {"version": d.get("version", VERSION), "grouping": g, "bundling": b}
        for k in ("venues", "identifiable", "identifiable_note"):
            if not _blank(c.get(k)):
                out[k] = c[k]
        return out
    except Exception:
        return copy.deepcopy(draft) if isinstance(draft, dict) else {}


def merge_agent(mine: Any, given: Any) -> dict:
    try:
        if isinstance(given, (str, bytes)) and given.strip():
            given = json.loads(given)
        out = copy.deepcopy(mine) if isinstance(mine, dict) else {}
        if not isinstance(given, dict):
            return out
        method, mode = member_keys(mine)
        for k, v in given.items():
            if k in ("grouping", "bundling") and isinstance(v, dict):
                part = dict(out.get(k) or {}) if isinstance(out.get(k), dict) else {}
                for kk, vv in v.items():
                    if kk in ("method", "mode"):
                        continue
                    if kk == "embedding" and isinstance(vv, dict) and isinstance(part.get(kk), dict):
                        part[kk] = {**copy.deepcopy(part[kk]), **copy.deepcopy(vv)}
                    else:
                        part[kk] = copy.deepcopy(vv)
                out[k] = part
            elif k != "relaxed":
                out[k] = copy.deepcopy(v)
        if method:
            out.setdefault("grouping", {})["method"] = method
        if mode:
            out.setdefault("bundling", {})["mode"] = mode
        return out
    except Exception:
        return copy.deepcopy(given) if isinstance(given, dict) else {}


_MISSING = object()
_PATH_RE = re.compile(r"[^.\[\]]+|\[\d+\]")


def _path(path: str) -> list:
    return [int(t[1:-1]) if t.startswith("[") else t for t in _PATH_RE.findall(str(path or ""))]


def _get(doc: Any, parts: list) -> Any:
    for p in parts:
        if isinstance(p, int):
            if not isinstance(doc, list) or not 0 <= p < len(doc):
                return _MISSING
            doc = doc[p]
        else:
            if not isinstance(doc, dict) or p not in doc:
                return _MISSING
            doc = doc[p]
    return doc


def _put(doc: Any, parts: list, value: Any) -> None:
    for i, p in enumerate(parts):
        last = i == len(parts) - 1
        if isinstance(p, int):
            if not isinstance(doc, list) or not 0 <= p < len(doc):
                return
            if last:
                doc[p] = value
                return
            doc = doc[p]
        else:
            if not isinstance(doc, dict):
                return
            if last:
                doc[p] = value
                return
            if not isinstance(doc.get(p), (dict, list)):
                doc[p] = [] if isinstance(parts[i + 1], int) else {}
            doc = doc[p]


def fill_base(old: Any, new: Any) -> Any:
    try:
        if not isinstance(old, dict) or not old or not isinstance(new, dict) or not new:
            return old
        miss = report(old).get("missing_agent") or []
        if not miss:
            return old
        out = copy.deepcopy(old)
        emb_draft = ((old.get("grouping") or {}).get("method") == "embedding"
                     and any(m == "grouping.embedding" or m.startswith("grouping.embedding.") for m in miss))
        for m in miss:
            parts = _path(m)
            if parts in (["grouping", "id", "levels"], ["grouping", "id"]):
                parts = ["grouping", "id"]
            elif emb_draft and parts[:2] == ["grouping", "embedding"]:
                parts = ["grouping", "embedding"]
            got = _get(new, parts)
            if got is not _MISSING:
                _put(out, parts, copy.deepcopy(got))
        if emb_draft:
            got = _get(new, ["grouping", "sales_by"])
            if got is not _MISSING:
                _put(out, ["grouping", "sales_by"], copy.deepcopy(got))
        return out
    except Exception:
        return old



def _canon(v: Any) -> Any:
    if isinstance(v, bool) or v is None:
        return v
    if isinstance(v, (int, float)):
        f = float(v)
        return _plain(f) if math.isfinite(f) else None
    if isinstance(v, dict):
        return {str(k): _canon(x) for k, x in v.items()}
    if isinstance(v, (list, tuple)):
        return [_canon(x) for x in v]
    return v


def level_in_force(li: dict | None) -> dict | None:
    """The id level a product-ID section groups by — None for another method or a section with no level."""
    g = (li or {}).get("grouping") or {}
    if g.get("method") != "product_id":
        return None
    idp = g.get("id") or {}
    levels = idp.get("levels") or []
    n = idp.get("level") or 0
    return levels[n] if isinstance(n, int) and 0 <= n < len(levels) else None


def _fp_payload(li: dict) -> dict:
    g = li.get("grouping") or {}
    lv = level_in_force(li)
    method = g.get("method") or ""
    feats = sorted(([f.get("menu_column") or "", f.get("sales_column") or "", f.get("type") or "",
                     f.get("scale") or "", f.get("tolerance"), f.get("weight"),
                     (f.get("as_of") or "") if f.get("type") == "number" else ""]
                    for f in g.get("features") or []), key=lambda x: json.dumps(x, sort_keys=True))
    emb = g.get("embedding") or None
    agg = (g.get("aggregate") or None) if method != "single_unit" else None
    b = li.get("bundling") or {}
    sales_by = g.get("sales_by") or ""
    if method == "embedding":
        sales_by = sales_by or "member"
        e = emb if isinstance(emb, dict) else {}
        emb_part = ({"algo": EMBED_ALGO, "model": e.get("model") or "", "model_version": e.get("model_version") or "",
                     "dimensions": e.get("dimensions"), "store": e.get("store") or "",
                     "text": list(e.get("text") or []),
                     "sales_text": (list(e.get("sales_text") or e.get("text") or [])
                                    if sales_by == "embedding" else []),
                     "distance": e.get("distance") or "cosine", "threshold": e.get("threshold")} if emb else None)
    else:
        emb_part = ({"model": emb.get("model") or "", "model_version": emb.get("model_version") or "",
                     "text": list(emb.get("text") or []), "distance": emb.get("distance") or "",
                     "threshold": emb.get("threshold")} if emb else None)
    return _canon({
        "algo": ALGO, "norm": NORM,
        "grouping": {
            "method": g.get("method") or "",
            "within": sorted(g.get("within") or []),
            "id": [lv.get("kind") or "", lv.get("menu_column") or "", lv.get("sales_column") or ""] if lv else None,
            "features": feats,
            "combine": g.get("combine") or "",
            "threshold": g.get("threshold"),
            "sales_by": sales_by,
            "embedding": emb_part,
            "aggregate": ({"rule": agg.get("rule") or "", "price": agg.get("price") or "",
                           "max_options": agg.get("max_options")} if agg else None),
        },
        "bundling": {"mode": b.get("mode") or "", "ratio": b.get("ratio")},
        "venues": sorted([str(v.get("venue") or "").strip().casefold(), v.get("side") or "",
                          v.get("id_column") or "", (v.get("order") or "") if method in GROUPED else ""]
                         for v in li.get("venues") or []),
    })


def fingerprint(li: dict | None) -> str:
    if not isinstance(li, dict) or not li:
        return ""
    try:
        text = json.dumps(_fp_payload(li), sort_keys=True, ensure_ascii=False, separators=(",", ":"))
    except Exception:
        return ""
    return hashlib.sha256(text.encode()).hexdigest()[:16]


def same(a: dict | None, b: dict | None) -> bool:
    """Equal rule ids (two missing sections are the same)."""
    return fingerprint(a) == fingerprint(b)


def _realised_band(li: dict) -> bool:
    g = li.get("grouping") or {}
    if g.get("method") != "features" or g.get("sales_by") != "features":
        return False
    return any(f.get("scale") != "exact" and _realised(f.get("sales_column") or "")
               and (f.get("as_of") == "decision" or _price_like(f.get("menu_column") or "", f.get("sales_column")))
               for f in g.get("features") or [])


def support(li: dict | None) -> dict:
    if not isinstance(li, dict) or not li:
        return {"level": "", "why": ""}
    reg = registry()
    g = li.get("grouping") or {}
    method = g.get("method") or ""
    m = _by_id(reg.get("methods")).get(method) or {}
    if m.get("level") == "unsupported":
        return {"level": "unsupported", "why": str(m.get("why") or "")}
    mode = (li.get("bundling") or {}).get("mode") or ""
    bm = _by_id(reg.get("bundling")).get(mode) or {}
    if bm.get("level") == "unsupported":
        return {"level": "unsupported", "why": str(bm.get("why") or "")}
    if not method:
        return {"level": "", "why": ""}
    if m.get("level") == "testing":
        return {"level": "testing", "why": str(m.get("why") or reg.get("testing_why") or "")}
    if _realised_band(li) or ((g.get("aggregate") or {}).get("rule") == "custom"):
        return {"level": "testing", "why": str(reg.get("testing_why") or "")}
    return {"level": "production", "why": ""}


def match_kind(li: dict | None) -> str:
    g = (li or {}).get("grouping") or {}
    method = g.get("method")
    reg = registry()
    if method == "product_id":
        lv = level_in_force(li) or {}
        return str((_by_id(reg.get("id_kinds")).get(lv.get("kind") or "") or {}).get("match_kind") or "")
    if method == "features":
        return str(reg.get("features_match_kind") or "group_features")
    if method == "embedding":
        return str(reg.get("embedding_match_kind") or "group_embedding")
    return "same_listing" if method == "single_unit" else ""


def _cmp(a: float, b: float) -> int:
    return (b > a) - (b < a)


def compare(old: dict | None, new: dict | None) -> str:
    try:
        return _compare(old, new)
    except Exception:
        return "other"


def _compare(old: dict | None, new: dict | None) -> str:
    if same(old, new):
        return "same"
    if not old or not new:
        return "other"
    go, gn = old.get("grouping") or {}, new.get("grouping") or {}
    mo, mn = go.get("method"), gn.get("method")
    if mo != mn:
        rank = {"single_unit": 0, "product_id": 1, "features": 2, "embedding": 2}
        if not mo or not mn or mo not in rank or mn not in rank or rank[mo] == rank[mn]:
            return "other"
        return "looser" if rank[mn] > rank[mo] else "tighter"
    signs: list[int] = []
    other = False
    wo, wn = set(go.get("within") or []), set(gn.get("within") or [])
    if wo != wn:
        if wn < wo:
            signs.append(1)
        elif wo < wn:
            signs.append(-1)
        else:
            other = True
    if mo == "product_id":
        lo, ln = level_in_force(old) or {}, level_in_force(new) or {}
        col = lambda lv: (lv.get("kind"), lv.get("menu_column"), lv.get("sales_column"))
        if col(lo) != col(ln):
            order = [col(x) for x in (go.get("id") or {}).get("levels") or []]
            order_n = [col(x) for x in (gn.get("id") or {}).get("levels") or []]
            if col(lo) in order_n and col(ln) in order_n:
                signs.append(_cmp(order_n.index(col(lo)), order_n.index(col(ln))))
            elif col(lo) in order and col(ln) in order:
                signs.append(_cmp(order.index(col(lo)), order.index(col(ln))))
            else:
                other = True
    elif mo == "features":
        fo = {f.get("menu_column"): f for f in go.get("features") or []}
        fn = {f.get("menu_column"): f for f in gn.get("features") or []}
        if set(fn) < set(fo):
            signs.append(1)
        elif set(fo) < set(fn):
            signs.append(-1)
        elif set(fo) != set(fn):
            other = True
        for k in set(fo) & set(fn):
            a, b = fo[k], fn[k]
            if (a.get("type"), a.get("sales_column") or "", a.get("as_of") or "") != \
                    (b.get("type"), b.get("sales_column") or "", b.get("as_of") or ""):
                other = True
            sa, sb = a.get("scale"), b.get("scale")
            if sa != sb:
                if sa == "exact":
                    signs.append(1)
                elif sb == "exact":
                    signs.append(-1)
                else:
                    other = True
            elif sa != "exact":
                if a.get("tolerance") != b.get("tolerance"):
                    signs.append(_cmp(float(a.get("tolerance") or 0), float(b.get("tolerance") or 0)))
                if a.get("weight") != b.get("weight"):
                    other = True
        if go.get("threshold") != gn.get("threshold"):
            signs.append(_cmp(float(go.get("threshold") or 0), float(gn.get("threshold") or 0)))
        if go.get("combine") != gn.get("combine") or go.get("sales_by") != gn.get("sales_by"):
            other = True
    po, pn = _fp_payload(old), _fp_payload(new)
    eo, en = po["grouping"]["embedding"], pn["grouping"]["embedding"]
    if mo == "embedding":
        to, tn = (eo or {}).get("threshold"), (en or {}).get("threshold")
        if to != tn:
            if _num(to) is None or _num(tn) is None:
                other = True
            else:
                signs.append(_cmp(float(to), float(tn)))
        eo = {k: v for k, v in (eo or {}).items() if k != "threshold"}
        en = {k: v for k, v in (en or {}).items() if k != "threshold"}
        if po["grouping"]["sales_by"] != pn["grouping"]["sales_by"]:
            other = True
    if po["grouping"]["aggregate"] != pn["grouping"]["aggregate"] or po["bundling"] != pn["bundling"] \
            or po["venues"] != pn["venues"] or eo != en:
        other = True
    signs = [s for s in signs if s]
    if other or not signs or (any(s > 0 for s in signs) and any(s < 0 for s in signs)):
        return "other"
    return "looser" if signs[0] > 0 else "tighter"


def bounds_compare(old: dict | None, new: dict | None) -> str:
    try:
        if not old or not new:
            return "same"
        go, gn = old.get("grouping") or {}, new.get("grouping") or {}
        method = go.get("method")
        if method != gn.get("method"):
            return "same"
        if method == "features":
            a = float(go.get("widen_to") or go.get("threshold") or 0)
            b = float(gn.get("widen_to") or gn.get("threshold") or 0)
            return ("same", "looser", "tighter")[_cmp(a, b)]
        if method == "embedding":
            eo, en = go.get("embedding") or {}, gn.get("embedding") or {}
            a = float(eo.get("widen_to") or eo.get("threshold") or 0)
            b = float(en.get("widen_to") or en.get("threshold") or 0)
            return ("same", "looser", "tighter")[_cmp(a, b)]
        if method == "product_id":
            col = lambda lv: (lv.get("kind"), lv.get("menu_column"), lv.get("sales_column"))

            def tail(g: dict) -> list:
                idp = g.get("id") or {}
                return [col(x) for x in (idp.get("levels") or [])[int(idp.get("level") or 0) + 1:]]
            to, tn = tail(go), tail(gn)
            if to == tn:
                return "same"
            if len(tn) > len(to) and tn[:len(to)] == to:
                return "looser"
            if len(tn) < len(to) and to[:len(tn)] == tn:
                return "tighter"
            return "other"
        return "same"
    except Exception:
        return "other"


def consent_compare(old: dict | None, new: dict | None) -> str:
    """`compare` for the doors that ask consent (an agent's commit, a robot's set): the rule itself, and — where the rule id is the same — its relax bounds (`bounds_compare`)."""
    way = compare(old, new)
    return bounds_compare(old, new) if way == "same" and old and new else way


def relaxed_steps(li: dict | None) -> int:
    try:
        return int(((li or {}).get("relaxed") or {}).get("steps") or 0)
    except (TypeError, ValueError):
        return 0


def with_relaxed(old: dict | None, new: dict) -> dict:
    """`new` carrying the app's own `relaxed` after one more relaxing step from `old`: steps + 1, `from` kept (the rule id before the first relaxation)."""
    out = copy.deepcopy(new)
    r = (old or {}).get("relaxed") or {}
    out["relaxed"] = {"steps": relaxed_steps(old) + 1, "from": r.get("from") or fingerprint(old)}
    return out


def relax_next(li: dict | None) -> dict | None:
    try:
        if not isinstance(li, dict) or not li:
            return None
        g = li.get("grouping") or {}
        method = g.get("method")
        if not method:
            return None
        if relaxed_steps(li) >= int(cal("relax_max_steps")):
            return None
        if method == "product_id":
            idp = g.get("id") or {}
            levels, n = idp.get("levels") or [], int(idp.get("level") or 0)
            if n + 1 < len(levels):
                to = copy.deepcopy(li)
                to["grouping"]["id"]["level"] = n + 1
                return {"kind": "coarser_id", "to": to,
                        "what": WORDS["what.coarser_id"].format(to=_level_name(levels[n + 1]),
                                                                frm=_level_name(levels[n]))}
        elif method == "features":
            thr, wid = _num(g.get("threshold")), _num(g.get("widen_to"))
            if thr is not None and wid is not None and thr < wid:
                nxt = min(wid, round(thr * (1.0 + float(cal("notch_grouping"))), 6))
                if nxt <= thr:
                    nxt = wid
                to = copy.deepcopy(li)
                to["grouping"]["threshold"] = _plain(nxt)
                return {"kind": "widen", "to": to,
                        "what": WORDS["what.widen"].format(to=_fmt(nxt), frm=_fmt(thr))}
        elif method == "embedding":
            e = g.get("embedding") if isinstance(g.get("embedding"), dict) else {}
            thr, wid = _num(e.get("threshold")), _num(e.get("widen_to"))
            if thr is not None and wid is not None and thr < wid:
                nxt = min(wid, round(thr * (1.0 + float(cal("notch_grouping"))), 6))
                if nxt <= thr:
                    nxt = wid
                to = copy.deepcopy(li)
                to["grouping"]["embedding"]["threshold"] = _plain(nxt)
                return {"kind": "widen", "to": to,
                        "what": WORDS["what.widen_embedding"].format(to=_fmt(nxt), frm=_fmt(thr))}
        return {"kind": "method", "to": None, "what": WORDS["what.method"].format(frm=summary(li) or method)}
    except Exception:
        return None



def _fmt(v: Any) -> str:
    n = _num(v)
    if n is None:
        return "—"
    return str(_plain(round(n, 9)))


def _level_name(lv: dict | None) -> str:
    lv = lv or {}
    return lv.get("name") or lv.get("menu_column") or "the id"


def _feature_words(f: dict) -> str:
    name = f.get("menu_column") or "?"
    if f.get("scale") == "exact":
        return f"{name} (equal)"
    tol = _num(f.get("tolerance"))
    if tol is None:
        return name
    if f.get("scale") == "relative":
        return f"{name} (within {_fmt(tol * 100)}%)"
    return f"{name} (within {_fmt(tol)})"


def _model_short(model: Any) -> str:
    return str(model or "").strip().rsplit("/", 1)[-1]


def _emb(g: dict) -> dict:
    return g.get("embedding") if isinstance(g.get("embedding"), dict) else {}


def summary(li: dict | None) -> str:
    if not isinstance(li, dict) or not li:
        return ""
    g = li.get("grouping") or {}
    method = g.get("method") or ""
    if method == "product_id":
        s = f"product ID on {_level_name(level_in_force(li))}"
    elif method == "features":
        names = ", ".join(f.get("menu_column") or "?" for f in g.get("features") or [])
        s = f"similar features ({names}; limit {_fmt(g.get('threshold'))})"
    elif method == "embedding":
        e = _emb(g)
        s = WORDS["emb.summary"].format(text=", ".join(e.get("text") or []) or "?", limit=_fmt(e.get("threshold")),
                                        model=_model_short(e.get("model")) or "?", dims=_fmt(e.get("dimensions")))
    elif method == "single_unit":
        s = "single units"
    else:
        s = "grouping not chosen"
    if g.get("within"):
        s += ", only within the same " + ", ".join(g["within"])
    mode = (li.get("bundling") or {}).get("mode") or ""
    if mode in ("bundle", "unbundle"):
        s += f"; {'bundled' if mode == 'bundle' else 'unbundled'} {_fmt((li.get('bundling') or {}).get('ratio'))} to 1"
    return s


def kit_module():
    """The shipped kit (data/grouping_kit/hcb_grouping.py) imported as a module — the app's read-only use of it (the formula text, the preview, the deep check)."""
    key = KIT_SRC.stat().st_mtime_ns
    with _lock:
        if _kcache["key"] == key and _kcache["mod"] is not None:
            return _kcache["mod"]
    spec = importlib.util.spec_from_file_location("hcb_grouping_app", KIT_SRC)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    with _lock:
        _kcache["key"], _kcache["mod"] = key, mod
    return mod


def formula_text(li: dict) -> str:
    """The generated formula of a feature or an embedding rule — the kit's own text (one description: what is shown is what the code does)."""
    try:
        if ((li or {}).get("grouping") or {}).get("method") not in ("features", "embedding"):
            return ""
        return str(kit_module().formula_text(li) or "")
    except Exception:
        return ""


def _grouping_words(li: dict) -> str:
    g = li.get("grouping") or {}
    method = g.get("method") or ""
    if method == "product_id":
        lv = level_in_force(li) or {}
        kind = _label("id_kinds", lv.get("kind") or "")
        s = f"product ID exact match on {_level_name(lv)}"
        if kind and kind != _level_name(lv):
            s += f" ({kind})"
        return s + f" — menu column `{lv.get('menu_column') or '?'}`, sales column `{lv.get('sales_column') or '?'}`"
    if method == "features":
        by = "the venue item a sale names" if g.get("sales_by") == "member" else "the same features"
        return (f"selected features match — {'; '.join(_feature_words(f) for f in g.get('features') or [])}; "
                f"same line up to {_fmt(g.get('threshold'))} (may be widened to {_fmt(g.get('widen_to'))}); "
                f"sales are matched by {by}")
    if method == "embedding":
        e = _emb(g)
        cols = lambda v: ", ".join(f"`{c}`" for c in v or []) or "?"
        by = WORDS["emb.by_member"] if (g.get("sales_by") or "member") == "member" else \
            WORDS["emb.by_text"].format(cols=cols(e.get("sales_text") or e.get("text")))
        wid = _num(e.get("widen_to"))
        return WORDS["emb.grouping"].format(
            text=cols(e.get("text")), limit=_fmt(e.get("threshold")),
            widen=WORDS["emb.widen"].format(to=_fmt(wid)) if wid is not None else "",
            model=e.get("model") or "?", dims=_fmt(e.get("dimensions")), store=e.get("store") or "?",
            pin=WORDS["emb.pin"].format(pin=e["model_version"]) if e.get("model_version") else "", by=by)
    if method == "single_unit":
        return "single unit bought and sold — every item is its own line"
    return "not chosen"


def _options_words(li: dict) -> str:
    agg = (li.get("grouping") or {}).get("aggregate")
    if not agg:
        return "one unit"
    s = (f"{_label('agg.rules', agg.get('rule') or '')}; one sale price per line "
         f"({_label('agg.prices', agg.get('price') or '')})")
    if agg.get("max_options"):
        s += f"; at most {agg['max_options']} options"
    return s


def _bundling_words(li: dict) -> str:
    b = li.get("bundling") or {}
    mode = b.get("mode") or ""
    if mode in ("bundle", "unbundle"):
        s = f"{'bundling' if mode == 'bundle' else 'unbundling'} — {b.get('units') or '?'}, {_fmt(b.get('ratio'))} per line"
    else:
        s = "none" if mode == "none" else "not chosen"
    return s + (f" ({b['note']})" if b.get("note") else "")


def _venue_words(v: dict) -> str:
    s = f"{v.get('venue') or '?'} ({v.get('side') or '?'}): {v.get('item_id') or '?'}, column `{v.get('id_column') or '?'}`"
    if v.get("maps"):
        s += f" — {v['maps']}"
    if v.get("order"):
        s += f" ({_label('orders', v['order'])})"
    return s


def _identifiable_words(li: dict) -> str:
    v = li.get("identifiable") or ""
    s = {"yes": "yes", "some_venues": "on some venues only", "no": "no"}.get(v, "not answered")
    return s + (f" — {li['identifiable_note']}" if li.get("identifiable_note") else "")


def _levels_words(li: dict) -> str:
    idp = ((li.get("grouping") or {}).get("id")) or {}
    levels, n = idp.get("levels") or [], idp.get("level") or 0
    if len(levels) < 2:
        return ""
    return "; ".join(_level_name(lv) + (" (in use)" if i == n else "") for i, lv in enumerate(levels))


def lines(li: dict | None, rep: dict | None = None) -> list[str]:
    if not isinstance(li, dict) or not li:
        return ["- " + WORDS["not_recorded"]]
    rep = rep if rep is not None else report(li)
    g = li.get("grouping") or {}
    out = [f"- Grouping: {_grouping_words(li)}"]
    lw = _levels_words(li)
    if lw:
        out.append(f"- Id levels on file, fine to coarse: {lw}")
    if g.get("method") != "single_unit":
        out.append(f"- Only within the same: {', '.join(g.get('within') or []) or '—'}")
    ft = formula_text(li)
    if ft:
        out.append("- Formula: " + ft.replace("\n", "\n  "))
    out.append(f"- One line's options: {_options_words(li)}")
    out.append(f"- Bundling: {_bundling_words(li)}")
    out.append("- Venues: " + (";\n  ".join(_venue_words(v) for v in li.get("venues") or []) or "none named"))
    out.append(f"- Identifiable on all venues: {_identifiable_words(li)}")
    out.append(f"- Rule id: {fingerprint(li)} — {WORDS['rule']}")
    if g.get("why"):
        out.append(f"- Why: {g['why']}")
    if (rep or {}).get("missing"):
        out.append("- " + WORDS["draft"].format(missing=", ".join(rep["missing"])))
    sup = support(li)
    if sup["level"] == "unsupported":
        out.append("- " + WORDS["unsupported"].format(why=sup["why"]))
    elif sup["level"] == "testing":
        out.append("- " + WORDS["testing"].format(why=sup["why"]))
    return out


def status_words(rep: dict | None, recorded: bool = True) -> str:
    if not recorded:
        return WORDS["status.none"]
    if (rep or {}).get("status") == "complete":
        return WORDS["status.complete"]
    if (rep or {}).get("robot_fills"):
        return WORDS["status.robot_fills"]
    return WORDS["status.draft"].format(missing=", ".join((rep or {}).get("missing") or []) or "a valid value")


def badge(li: dict | None, rep: dict | None = None) -> dict:
    if not isinstance(li, dict) or not li:
        return {"kind": "none", "words": WORDS["badge.none"]}
    rep = rep if rep is not None else report(li)
    if rep.get("errors"):
        return {"kind": "invalid", "words": WORDS["badge.invalid"]}
    if rep.get("missing_member"):
        names = ", ".join(WORDS.get(f"member.{m}", m) for m in rep["missing_member"])
        return {"kind": "choose", "words": WORDS["badge.choose"].format(missing=names)}
    lvl = support(li).get("level")
    if lvl == "unsupported":
        return {"kind": "unsupported", "words": WORDS["badge.unsupported"]}
    if rep.get("robot_fills"):
        return {"kind": "robot_fills", "words": WORDS["badge.robot_fills"]}
    if lvl == "testing":
        return {"kind": "testing", "words": WORDS["badge.testing"]}
    return {"kind": "recorded", "words": WORDS["badge.recorded"]}


def view(li: dict | None) -> dict:
    """The Instrument tab's block for a section (None: not recorded)."""
    if not isinstance(li, dict) or not li:
        return {"recorded": False, "status": "", "status_words": WORDS["status.none"], "missing": [], "errors": [],
                "missing_member": [], "missing_agent": [], "robot_fills": False, "badge": badge(None),
                "summary": "", "support": {"level": "", "why": ""}, "grouping": {}, "bundling": {}, "venues": [],
                "identifiable": "", "identifiable_note": "", "fingerprint": "", "formula": "",
                "relaxed": {"steps": 0, "from": ""}, "items": []}
    rep = report(li)
    g = li.get("grouping") or {}
    items = [{"label": "Grouping", "value": _grouping_words(li)}]
    lw = _levels_words(li)
    if lw:
        items.append({"label": "Id levels, fine to coarse", "value": lw})
    if g.get("method") != "single_unit":
        items.append({"label": "Only within the same", "value": ", ".join(g.get("within") or []) or "—"})
    ft = formula_text(li)
    if ft:
        items.append({"label": "Formula", "value": ft})
    items += [{"label": "One line's options", "value": _options_words(li)},
              {"label": "Bundling", "value": _bundling_words(li)},
              {"label": "Venues", "value": "; ".join(_venue_words(v) for v in li.get("venues") or []) or "none named"},
              {"label": "Identifiable on all venues", "value": _identifiable_words(li)},
              {"label": "Rule id", "value": fingerprint(li)}]
    if g.get("why"):
        items.append({"label": "Why", "value": g["why"]})
    r = li.get("relaxed") or {}
    return {"recorded": True, "status": rep["status"], "status_words": status_words(rep), "missing": rep["missing"],
            "errors": rep["errors"], "missing_member": rep["missing_member"], "missing_agent": rep["missing_agent"],
            "robot_fills": rep["robot_fills"], "badge": badge(li, rep), "summary": summary(li), "support": support(li),
            "grouping": copy.deepcopy(g), "bundling": copy.deepcopy(li.get("bundling") or {}),
            "venues": copy.deepcopy(li.get("venues") or []), "identifiable": li.get("identifiable") or "",
            "identifiable_note": li.get("identifiable_note") or "", "fingerprint": fingerprint(li), "formula": ft,
            "relaxed": {"steps": relaxed_steps(li), "from": r.get("from") or ""}, "items": items}


def registry_view() -> dict:
    reg = registry()
    keep = ("version", "questions", "methods", "bundling", "id_kinds", "combine", "feature_types", "feature_scales",
            "as_of", "sales_by", "aggregate", "sides", "orders", "identifiable", "limits", "refused_columns", "forms",
            "testing_why", "embedding_defaults", "example", "example_features", "example_embedding")
    out = {k: copy.deepcopy(reg[k]) for k in keep if k in reg}
    out["kit"] = KIT_FILE
    out["config_file"] = CONFIG_FILE
    return out



def _sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _atomic(dest: pathlib.Path, data: bytes) -> None:
    dest.parent.mkdir(parents=True, exist_ok=True)
    tmp = dest.with_name(f".{dest.name}.{os.getpid()}-{threading.get_ident()}.tmp")
    try:
        tmp.write_bytes(data)
        os.replace(tmp, dest)
    finally:
        try:
            tmp.unlink()
        except OSError:
            pass


EMBED_CALIBRATION = ("unembedded_max",)


def kit_config(section: dict, seq: int) -> dict:
    """What data/line_items.config.json holds: the section, its rule id, the instrument version's number and the calibration values the kit reads (the embedding-only ones for an embedding rule only)."""
    c = calibration()
    names = registry().get("kit_calibration") or ()
    emb = ((section or {}).get("grouping") or {}).get("method") == "embedding"
    return {**copy.deepcopy(section), "fingerprint": fingerprint(section), "instrument_seq": int(seq or 0),
            "calibration": {k: c[k] for k in names if k in c and (emb or k not in EMBED_CALIBRATION)}}


def _refresh_kit(b: dict, folder: pathlib.Path) -> bool:
    """tools/hcb_grouping.py: written when missing, replaced while it is still a copy the app wrote (the hash in the business's meta) — a copy edited in the folder stays (execution.refresh_kit's rule)."""
    dest = folder / KIT_FILE
    data = KIT_SRC.read_bytes()
    new = _sha(data)
    bb = db.business(b["id"]) or b
    rec = ((bb.get("meta") or {}).get(KIT_META)) or ""
    if dest.parent.is_symlink():
        return False
    if dest.exists() or dest.is_symlink():
        if dest.is_symlink() or not dest.is_file():
            return False
        cur = _sha(dest.read_bytes())
        if cur == new:
            if rec != new:
                db.merge_meta(b["id"], **{KIT_META: new})
            return False
        if cur != rec:
            return False
    _atomic(dest, data)
    db.merge_meta(b["id"], **{KIT_META: new})
    return True


def write_kit(b: dict) -> bool:
    """tools/hcb_grouping.py for a business that may have NO line-items section — the kit's `record_reference` (the key its prices and labels are built by: grouping_check's reference review) needs no config."""
    try:
        folder = pathlib.Path(b["folder"])
        if not folder.is_dir():
            return False
        return _refresh_kit(b, folder)
    except Exception as e:
        _log.warning("line items: %s could not be written for %s (%s)", KIT_FILE, (b or {}).get("id"), e)
        return False


def _sync_text_kit(b: dict, section: dict) -> bool:
    """An embedding rule reads its vectors through the text kit: text/hcb_text.py is written (text_features' refresh_kit — a copy the robot edited stays)."""
    try:
        if ((section.get("grouping") or {}).get("method")) != "embedding":
            return False
        from . import text_features
        return bool(text_features.refresh_kit(b, create=True))
    except Exception as e:
        _log.warning("line items: the text kit could not be written for %s (%s)", (b or {}).get("id"), e)
        return False


def sync_kit(b: dict, section: dict | None, seq: int) -> bool:
    try:
        folder = pathlib.Path(b["folder"])
        if not folder.is_dir():
            return False
        cfg = folder / CONFIG_FILE
        if cfg.parent.is_symlink():
            return False
        if not section:
            if cfg.is_file() and not cfg.is_symlink():
                cfg.unlink()
                return True
            return False
        wrote = False
        try:
            wrote = _refresh_kit(b, folder)
        except Exception as e:
            _log.warning("line items: %s could not be written for %s (%s)", KIT_FILE, b.get("id"), e)
        wrote = _sync_text_kit(b, section) or wrote
        if cfg.is_symlink() or (cfg.exists() and not cfg.is_file()):
            return wrote
        data = (json.dumps(kit_config(section, seq), indent=1, ensure_ascii=False) + "\n").encode()
        if not cfg.exists() or cfg.read_bytes() != data:
            _atomic(cfg, data)
            wrote = True
        return wrote
    except Exception as e:
        _log.warning("line items: the kit files could not be written for %s (%s)", (b or {}).get("id"), e)
        return False


def read_manifest(folder: Any) -> dict | None:
    """data/line_items.manifest.json parsed — None when it is missing, not a regular file or not a JSON object."""
    try:
        p = pathlib.Path(folder) / MANIFEST_FILE
        if p.is_symlink() or not p.is_file() or p.stat().st_size > 64 << 20:
            return None
        doc = json.loads(p.read_text(encoding="utf-8"))
        return doc if isinstance(doc, dict) else None
    except Exception:
        return None


def members_path(folder: Any, fp: str, table: str) -> pathlib.Path | None:
    """The members file of a table built under the rule id `fp` — data/line_members/<fp>/<table>.parquet, else .csv.gz — or None when there is none."""
    try:
        if not isinstance(fp, str) or not FP_RE.match(fp) or table not in TABLES:
            return None
        base = pathlib.Path(folder) / MEMBERS_DIR / fp
        for suffix in MEMBER_SUFFIXES:
            p = base / f"{table}{suffix}"
            if p.is_file() and not p.is_symlink():
                return p
        return None
    except Exception:
        return None


def anchors_path(folder: Any) -> pathlib.Path | None:
    """The persistent anchors file of a feature or an embedding rule (data/line_anchors.parquet, else .csv.gz) — None when none."""
    try:
        for suffix in MEMBER_SUFFIXES:
            p = pathlib.Path(folder) / f"{ANCHORS_STEM}{suffix}"
            if p.is_file() and not p.is_symlink():
                return p
        return None
    except Exception:
        return None
