"""Fixed formats the robots must write in, and their validators."""
from __future__ import annotations

import datetime as _dt
from typing import Any

PARAMS: list[tuple[str, str, str]] = [
    ("decision_cadence", "Decision cadence",
     "How often a new menu is decided and a trade can be placed (e.g. weekly; every m15 session)."),
    ("t_unit", "T unit", "What one step of T means in the menus/sales tables (week, day, session)."),
    ("horizon", "Time horizon (sell-through window)",
     "How long a position may sell before its outcome is closed, in T units, and which event starts the clock."),
    ("writeoff", "Write-off at the horizon",
     "What happens to units unsold at the horizon: full write-off, a % write-off (state its base), or liquidation."),
    ("salvage_value", "Residual / salvage value",
     "What the leftover is worth, as cash or as an accounting valuation; 0 for a full write-off."),
    ("unit_fee", "Fees per ORDERED unit (unit_fee)",
     "Charged once on every unit ordered, at order time (P34 Sales.unit_fee). Not for per-sold-unit commissions."),
    ("sales_commission", "Commissions on sales", "Per SOLD unit: rate and basis, stated in the description."),
    ("holding_cost", "Holding cost", "Per unit in stock per T step (P34 Sales.unit_holding_cost)."),
    ("order_limits", "Order limits", "Max quantity per key, MOQ, pack sizes, per-cycle unit cap."),
    ("budget_per_cycle", "Capital per cycle", "How much money one cycle may commit."),
    ("currency", "Currency", "Currency of every money column."),
    ("profit_formula", "Realized-profit formula",
     "profit = net sale proceeds through cutoff - purchase cost - fees - holding + residual - disposal."),
]
PARAM_KEYS = [p[0] for p in PARAMS]
PARAM_LABELS = {p[0]: p[1] for p in PARAMS}

ERRORS_MAX = 50
ECHO_MAX = 80


def cap_errors(errs: list[str], most: int = ERRORS_MAX) -> list[str]:
    """The first `most` errors, then one line that says how many more there are."""
    return errs if len(errs) <= most else errs[:most] + [f"… and {len(errs) - most:,} more"]


TASK_TITLE_MAX = 1_000
TASK_TEXT_MAX = 20_000


def task_text_errors(title_key: str, title: str, text_key: str, text: str) -> list[str]:
    """The errors of a task's title and its longer text against TASK_TITLE_MAX / TASK_TEXT_MAX, one line each."""
    errs = []
    if len(title) > TASK_TITLE_MAX:
        errs.append(f"{title_key}: at most {TASK_TITLE_MAX:,} characters ({len(title):,} given) — put the details in "
                    f"the {text_key}")
    if len(text) > TASK_TEXT_MAX:
        errs.append(f"{text_key}: at most {TASK_TEXT_MAX:,} characters ({len(text):,} given) — point to a file in the "
                    "business folder instead")
    return errs


def clip(text: str, most: int = ECHO_MAX) -> str:
    """`text` cut to `most` characters (… marks the cut)."""
    return text if len(text) <= most else text[:most] + "…"


def short(v: Any, most: int = ECHO_MAX) -> str:
    """repr(v) for an error message, cut to `most` characters: one huge value never makes a huge answer."""
    return clip(repr(v), most)

PHASES = ("discovery", "setting_up", "collecting", "ready", "paused", "blocked")
SOURCE_KINDS = ("api", "scrape", "file", "manual", "datagw", "simulated", "browser", "partner")
SOURCE_KINDS = (*SOURCE_KINDS, "ugs")
SOURCE_STATES = ("planned", "pending", "ok", "failed", "needs_credentials", "disabled")

DATA_STATUS_EXAMPLE: dict[str, Any] = {
    "summary": "History for 40 sessions collected from the public market API; current menu refreshes every session.",
    "phase": "collecting",
    "menus": {"historical_menus": 40, "historical_rows": 66000, "labeled_rows": 1200,
              "first_T": -40, "last_T": -1, "first_date": "2026-09-30T10:00:00Z",
              "last_date": "2026-10-01T09:45:00Z", "last_history_update": "2026-10-01T10:00:05Z"},
    "current_menu": {"rows": 64350, "keys": 1650, "updated_at": "2026-10-01T10:00:05Z",
                     "valid_until": "2026-10-01T10:15:00Z"},
    "sales": {"rows": 5200, "keys": 900, "first_date": "2026-09-30T10:15:00Z", "last_date": "2026-10-01T09:59:00Z"},
    "keys": {"historical": 66000, "with_sales": 900},
    "features": {"count": 6, "names": ["reviews_90d", "set_size", "list_price"],
                 "from": "2026-09-30T10:00:00Z", "to": "2026-10-01T10:00:00Z"},
    "sources": [{"name": "t5market history API", "kind": "api", "url": "https://t5market.com/api/v1/markets/m15/history",
                 "status": "ok", "rows": 66000, "last_run": "2026-10-01T10:00:05Z",
                 "next_run": "2026-10-01T10:15:05Z", "error": None, "notes": ""}],
    "collectors": [{"name": "history", "schedule": "every 15m", "last_exit": 0}],
    "issues": [],
    "next_steps": ["Collect 60 more sessions to pass the 100-observed-rows floor per quantity."],
}


def _is_ts(v: Any) -> bool:
    if v is None:
        return True
    if isinstance(v, (int, float)):
        return True
    if not isinstance(v, str):
        return False
    try:
        _dt.datetime.fromisoformat(v.replace("Z", "+00:00"))
        return True
    except ValueError:
        return False


def _num(errors: list[str], path: str, v: Any, allow_none: bool = True) -> None:
    if v is None and allow_none:
        return
    if isinstance(v, bool) or not isinstance(v, (int, float)):
        errors.append(f"{path}: expected a number, got {type(v).__name__} {v!r}")


def validate_data_status(doc: Any) -> list[str]:
    """Return the list of problems; empty means accepted."""
    errors: list[str] = []
    if not isinstance(doc, dict):
        return ["the status must be a JSON object (see `hcb status schema`)"]
    allowed = set(DATA_STATUS_EXAMPLE) | {"market", "updated_at", "funnel", "readiness"}
    for k in doc:
        if k not in allowed:
            errors.append(f"unknown top-level field {k!r}; allowed: {sorted(allowed)}")
    if not isinstance(doc.get("summary"), str) or not doc.get("summary", "").strip():
        errors.append("summary: required, a non-empty plain-English sentence for the user")
    if doc.get("phase") not in PHASES:
        errors.append(f"phase: required, one of {list(PHASES)}")
    sections = {
        "menus": {"historical_menus": "n", "historical_rows": "n", "labeled_rows": "n", "first_T": "n",
                  "last_T": "n", "first_date": "t", "last_date": "t", "last_history_update": "t"},
        "current_menu": {"rows": "n", "keys": "n", "updated_at": "t", "valid_until": "t"},
        "sales": {"rows": "n", "keys": "n", "first_date": "t", "last_date": "t"},
        "keys": {"historical": "n", "with_sales": "n"},
        "features": {"count": "n", "names": "l", "from": "t", "to": "t"},
    }
    for sec, fields in sections.items():
        v = doc.get(sec)
        if v is None:
            errors.append(f"{sec}: required object (use zeros/nulls when nothing is collected yet)")
            continue
        if not isinstance(v, dict):
            errors.append(f"{sec}: expected an object")
            continue
        for f, kind in fields.items():
            if f not in v:
                errors.append(f"{sec}.{f}: missing (null is allowed when unknown)")
                continue
            if kind == "n":
                _num(errors, f"{sec}.{f}", v[f])
            elif kind == "t" and not _is_ts(v[f]):
                errors.append(f"{sec}.{f}: expected an ISO-8601 timestamp or null, got {v[f]!r}")
            elif kind == "l" and not (isinstance(v[f], list) and all(isinstance(s, str) for s in v[f])):
                errors.append(f"{sec}.{f}: expected a list of strings")
        for f in v:
            if f not in fields:
                errors.append(f"{sec}.{f}: unknown field; allowed: {sorted(fields)}")
    srcs = doc.get("sources")
    if not isinstance(srcs, list):
        errors.append("sources: required list (may be empty)")
    else:
        for i, s in enumerate(srcs):
            p = f"sources[{i}]"
            if not isinstance(s, dict):
                errors.append(f"{p}: expected an object")
                continue
            if not s.get("name"):
                errors.append(f"{p}.name: required")
            if s.get("kind") not in SOURCE_KINDS:
                errors.append(f"{p}.kind: one of {list(SOURCE_KINDS)}")
            if s.get("status") not in SOURCE_STATES:
                errors.append(f"{p}.status: one of {list(SOURCE_STATES)}")
            _num(errors, f"{p}.rows", s.get("rows"))
            for t in ("last_run", "next_run"):
                if not _is_ts(s.get(t)):
                    errors.append(f"{p}.{t}: ISO-8601 or null")
    for lst in ("issues", "next_steps"):
        v = doc.get(lst, [])
        if not (isinstance(v, list) and all(isinstance(s, str) for s in v)):
            errors.append(f"{lst}: expected a list of strings")
    if "collectors" in doc and not isinstance(doc["collectors"], list):
        errors.append("collectors: expected a list")
    if "funnel" in doc:
        errors += validate_funnel(doc["funnel"], prefix="funnel.")
    return errors


def validate_funnel(doc: Any, prefix: str = "") -> list[str]:
    errors: list[str] = []
    if not isinstance(doc, dict):
        return [f"{prefix or 'funnel'}: expected an object"]
    for k in ("universe", "prefiltered", "scored", "selected"):
        _num(errors, prefix + k, doc.get(k))
    reasons = doc.get("reasons", {})
    if not isinstance(reasons, dict) or not all(isinstance(v, (int, float)) for v in reasons.values()):
        errors.append(prefix + "reasons: expected {reason: count}")
    return errors


def validate_trade_lines(lines: Any) -> list[str]:
    errors: list[str] = []
    if not isinstance(lines, list) or not lines:
        return ["lines: a non-empty list of {key, qty, unit_cost, ...}"]
    for i, ln in enumerate(lines):
        if not isinstance(ln, dict):
            errors.append(f"lines[{i}]: expected an object")
            continue
        if ln.get("key") in (None, ""):
            errors.append(f"lines[{i}].key: required")
        _num(errors, f"lines[{i}].qty", ln.get("qty"), allow_none=False)
        for f in ("unit_cost", "expected_profit", "unit_price"):
            _num(errors, f"lines[{i}].{f}", ln.get(f))
        if ln.get("identity") is not None:
            errors += validate_line_identity(ln["identity"], f"lines[{i}].identity")
    return errors


IDENTITY_FIELDS = ("venue", "line", "items", "rule_id")
IDENTITY_ITEM_FIELDS = ("venue_item_id", "units", "unit_cost", "title", "url", "rank")
IDENTITY_ITEMS_MAX = 500


def validate_line_identity(ident: Any, prefix: str = "identity") -> list[str]:
    """`identity` of a trade line, shape only: {venue, line, items: [{venue_item_id, units, unit_cost, title, url}]} — the venue items an order of the line's quantity buys, the cheapest first."""
    if not isinstance(ident, dict):
        return [f"{prefix}: an object {{venue, line, items: [{{venue_item_id, units, unit_cost, title, url}}]}}"]
    errors = [f"{prefix}.{f}: unknown field (allowed: {', '.join(IDENTITY_FIELDS)})" for f in ident
              if f not in IDENTITY_FIELDS]
    for f, cap in (("venue", 200), ("line", 2048), ("rule_id", 64)):
        v = ident.get(f)
        if v is not None and (not isinstance(v, str) or len(v) > cap):
            errors.append(f"{prefix}.{f}: text, up to {cap} characters")
    items = ident.get("items")
    if items is None:
        return errors
    if not isinstance(items, list):
        return errors + [f"{prefix}.items: a list of {{venue_item_id, units, unit_cost, title, url}}"]
    if len(items) > IDENTITY_ITEMS_MAX:
        errors.append(f"{prefix}.items: at most {IDENTITY_ITEMS_MAX} items")
    seen: set[str] = set()
    for j, it in enumerate(items[:IDENTITY_ITEMS_MAX]):
        at = f"{prefix}.items[{j}]"
        if not isinstance(it, dict):
            errors.append(f"{at}: an object {{venue_item_id, units, unit_cost, title, url}}")
            continue
        errors += [f"{at}.{f}: unknown field (allowed: {', '.join(IDENTITY_ITEM_FIELDS[:5])})" for f in it
                   if f not in IDENTITY_ITEM_FIELDS]
        iid = it.get("venue_item_id")
        if iid in (None, "") or isinstance(iid, (bool, float)) or not isinstance(iid, (str, int)) \
                or len(str(iid)) > 512 or not str(iid).strip():
            errors.append(f"{at}.venue_item_id: required — the venue's own id of the item (text, up to 512 characters)")
        elif str(iid).strip() in seen:
            errors.append(f"{at}.venue_item_id: “{clip(str(iid))}” is listed twice")
        else:
            seen.add(str(iid).strip())
        for f in ("units", "unit_cost", "rank"):
            _num(errors, f"{at}.{f}", it.get(f))
        u = it.get("units")
        if isinstance(u, (int, float)) and not isinstance(u, bool) and not u > 0:
            errors.append(f"{at}.units: more than 0")
        for f, cap in (("title", 300), ("url", 2000)):
            v = it.get(f)
            if v is not None and (not isinstance(v, str) or len(v) > cap):
                errors.append(f"{at}.{f}: text, up to {cap} characters")
    return errors


POSITION_FIELDS = ("id", "status", "qty", "cost_basis", "pnl_so_far", "realized_pnl",
                   "opened_at", "settles_at", "market_ref", "trade_id", "detail",
                   "key",
                   "source")
POSITION_STATUSES = ("open", "pending", "settled", "cancelled", "closed")


def validate_position(p: Any) -> list[str]:
    errors: list[str] = []
    if not isinstance(p, dict):
        return ["position: expected an object"]
    if not p.get("id"):
        errors.append("id: required (the market's own position id, or your stable id)")
    if p.get("status") not in POSITION_STATUSES:
        errors.append("status: one of " + "|".join(POSITION_STATUSES))
    for f in ("qty", "cost_basis", "pnl_so_far", "realized_pnl"):
        _num(errors, f, p.get(f))
    for f in ("key", "source"):
        if p.get(f) is not None and not isinstance(p.get(f), (str, int)):
            errors.append(f"{f}: a string")
    for f in p:
        if f not in POSITION_FIELDS:
            errors.append(f"{f}: unknown field; allowed {list(POSITION_FIELDS)}")
    return errors


EXCLUDE_KINDS = {
    "wrong_product": "not the item the history matched it to — recorded as a data defect the next labels report "
                     "must correct",
    "gone": "sold out, delisted or no longer offered when re-checked",
    "price_moved": "the live price is not the menu's",
    "cost_unknown": "a cost (shipping, a fee) could not be found",
    "unprofitable": "no longer profitable at the live price",
    "unverified": "it could not be checked in time",
    "other": "any other reason — say it in `reason`",
}
EXCLUDE_FIELDS = ("key", "reason", "kind", "item", "title", "matched_as")
EXCLUDE_TEXT_MAX = 300
EXCLUDE_WORDS = {
    "identity": ("excluded[{i}].item: required for wrong_product (or `title`) — the market's own listing id, the same "
                 "on every menu; with the menu key alone, which changes every menu, the same listing opens a new data "
                 "defect at every checkout"),
}


def validate_excluded(raw: Any, *, robot: bool = False) -> list[str]:
    if raw in (None, ""):
        return []
    if not isinstance(raw, list):
        return ["excluded: a list of {key, reason} — the selected rows you left out of the cart, and why"]
    errors: list[str] = []
    if len(raw) > 500:
        errors.append(f"excluded: at most 500 rows, got {len(raw)}")
    kinds = " | ".join(EXCLUDE_KINDS)
    explain = False
    for i, e in enumerate(raw[:500]):
        if not isinstance(e, dict):
            errors.append(f"excluded[{i}]: expected an object {{key, reason}}")
            continue
        if e.get("key") in (None, "") or isinstance(e.get("key"), (bool, dict, list)):
            errors.append(f"excluded[{i}].key: required (the menu key you left out)")
        if not isinstance(e.get("reason"), str) or not e["reason"].strip():
            errors.append(f"excluded[{i}].reason: why it is not in the cart, in a few words")
        elif len(e["reason"]) > EXCLUDE_TEXT_MAX:
            errors.append(f"excluded[{i}].reason: at most {EXCLUDE_TEXT_MAX} characters")
        kind = e.get("kind")
        if kind in (None, ""):
            if robot:
                errors.append(f"excluded[{i}].kind: required — why you left it out: {kinds}")
                explain = True
        elif not isinstance(kind, str) or kind not in EXCLUDE_KINDS:
            errors.append(f"excluded[{i}].kind: one of {kinds}")
            explain = True
        for f in ("item", "title", "matched_as"):
            v = e.get(f)
            if v is None:
                continue
            if not isinstance(v, (str, int)) or isinstance(v, bool):
                errors.append(f"excluded[{i}].{f}: text")
            elif len(str(v)) > EXCLUDE_TEXT_MAX:
                errors.append(f"excluded[{i}].{f}: at most {EXCLUDE_TEXT_MAX} characters")
        m = e.get("matched_as")
        if kind == "wrong_product" and (not isinstance(m, (str, int)) or isinstance(m, bool) or not str(m).strip()):
            errors.append(f"excluded[{i}].matched_as: required for wrong_product — what the history valued this "
                          "listing as (the product it was matched to)")
        if kind == "wrong_product" and robot and not any(
                isinstance(e.get(f), (str, int)) and not isinstance(e.get(f), bool) and str(e[f]).strip()
                for f in ("item", "title")):
            errors.append(EXCLUDE_WORDS["identity"].format(i=i))
        for f in e:
            if f not in EXCLUDE_FIELDS:
                errors.append(f"excluded[{i}].{f}: unknown field; allowed {', '.join(EXCLUDE_FIELDS)}")
    if explain:
        errors.append("excluded[].kind: " + "; ".join(f"{k} = {v}" for k, v in EXCLUDE_KINDS.items()))
    return errors


def validate_confidence(v: Any, path: str = "confidence_correction") -> list[str]:
    if v in (None, ""):
        return []
    if isinstance(v, bool) or not isinstance(v, (int, float)) or v != v or not -1 <= v <= 1:
        return [f"{path}: omit this field or supply the exact Risk tab setting (-1 to 1)"]
    return []


BUNDLE_REQUIRED = ("market.json", "business_description.md")
BUNDLE_MARKET_FIELDS = ("id", "name", "short", "level_claimed", "menu", "data_sources")


def validate_market_manifest(m: Any) -> list[str]:
    errors: list[str] = []
    if not isinstance(m, dict):
        return ["market.json: expected an object"]
    for f in BUNDLE_MARKET_FIELDS:
        if f not in m or m[f] in (None, ""):
            errors.append(f"market.json.{f}: required")
    lvl = m.get("level_claimed")
    if not (isinstance(lvl, int) and 0 <= lvl <= 5):
        errors.append("market.json.level_claimed: integer 0..5 (see the level table)")
    if m.get("id") and not str(m["id"]).replace("-", "").isalnum():
        errors.append("market.json.id: lowercase letters, digits and dashes")
    return errors


PROJECTION_BASES = ("predicted", "shadow", "realized", "market", "none")
PROJECTION_CONFIDENCE = ("low", "medium", "high")
PROJECTION_TRENDS = ("up", "flat", "down", "unknown")
PROJECTION_CAPITAL_BASES = ("full", "budget")
PROJECTION_REALIZATION = ("none", "shadow", "realized")
PROJECTION_MAX_BYTES = 32 * 1024
PROJECTION_NEEDS = ("horizon_hours", "menus_per_day", "selection_rate", "profit_per_portfolio",
                    "capital_per_portfolio", "capital_basis", "fees")

PROJECTION_EXAMPLE: dict[str, Any] = {
    "summary": "P34's picks for this market look strong but untested: nothing was placed or tracked yet, the "
               "member's portfolio budget funds only part of each pick, and 5 more confidence points remove 95 % of "
               "P34's prediction — so the low case is far below the mid.",
    "market_label": "Example market — used collectibles",
    "basis": "predicted",
    "confidence": "low",
    "confidence_why": "no placed or tracked portfolio yet; 5 more confidence points remove 95 % of P34's prediction",
    "trend": {"direction": "up", "why": "P34's picks grew from $1.0k to $2.5k a menu this week (3 fits)"},
    "horizon_hours": 336,
    "menus_per_day": 1,
    "selection_rate": {"low": 0.5, "mid": 0.8, "high": 1.0},
    "profit_per_portfolio": {"low": 4, "mid": 40, "high": 90},
    "capital_per_portfolio": {"mid": 400},
    "capital_basis": "budget",
    "fees": {"included": True, "words": "the market's 2–10 % sale fee and its funding fee, assumed from the description"},
    "capacity": {"capital": 30000, "why": "about 40 liquid items a day at these prices"},
    "realization": {"factor": None, "coverage": "no placed or tracked portfolio yet", "source": "none"},
    "assumptions": ["the member keeps the current portfolio budget", "P34's in-budget picks earn its average return"],
    "caveats": ["sale fees are assumed, not verified", "competition for the same listings is not known"],
    "sources": ["fits 0a1b2c3d, 1b2c3d4e, 2c3d4e5f", "data/raw/example/history"],
    "same_deals_as": ["biz_example01"],
    "inputs_sig": "9f2c41d0",
}


def _finite(v: Any) -> bool:
    """A real number: not a bool, not NaN or ±inf (json allows NaN, and Starlette refuses to answer with one)."""
    import math
    return isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v)


def _proj_text(errors: list[str], doc: dict, path: str, v: Any, lo: int, hi: int, *, required: bool) -> None:
    if v is None and not required:
        return
    if not isinstance(v, str):
        errors.append(f"{path}: a text of {lo}–{hi} characters, got {short(v)}")
    elif not lo <= len(v.strip()) <= hi:
        errors.append(f"{path}: {lo}–{hi} characters ({len(v.strip()):,} given)")


def _proj_number(errors: list[str], path: str, v: Any, ok, rule: str) -> bool:
    if not _finite(v):
        errors.append(f"{path}: a real number (not NaN, infinity, true/false or text), got {short(v)}")
        return False
    if not ok(v):
        errors.append(f"{path}: {rule}, got {v:g}")
        return False
    return True


def _proj_range(errors: list[str], doc: dict, key: str, need: tuple[str, ...], ok, rule: str) -> None:
    v = doc.get(key)
    if not isinstance(v, dict):
        errors.append(f"{key}: an object {{{', '.join(need)}{'' if len(need) == 3 else ', low and high optional'}}}, "
                      f"got {short(v)}")
        return
    bad = [k for k in v if k not in ("low", "mid", "high")]
    if bad:
        errors.append(f"{key}: unknown keys {short(bad)} — only low, mid and high")
    vals = {}
    for k in ("low", "mid", "high"):
        if k not in v or v[k] is None:
            if k in need:
                errors.append(f"{key}.{k}: required")
            continue
        if _proj_number(errors, f"{key}.{k}", v[k], ok, rule):
            vals[k] = float(v[k])
    for a, c in (("low", "mid"), ("mid", "high"), ("low", "high")):
        if a in vals and c in vals and vals[a] > vals[c] and not (a == "low" and c == "high" and "mid" in vals):
            errors.append(f"{key}: {a} {vals[a]:g} is above {c} {vals[c]:g}")


def _proj_list(errors: list[str], path: str, v: Any, lo_n: int, hi_n: int, most: int, *, required: bool) -> None:
    if v is None and not required:
        return
    if not isinstance(v, list):
        errors.append(f"{path}: a list of {lo_n}–{hi_n} texts, got {short(v)}")
        return
    if not lo_n <= len(v) <= hi_n:
        errors.append(f"{path}: {lo_n}–{hi_n} items ({len(v)} given)")
    for i, item in enumerate(v[:ERRORS_MAX + 10]):
        if not isinstance(item, str) or not 1 <= len(item.strip()) <= most:
            errors.append(f"{path}[{i}]: a text of 1–{most} characters, got {clip(repr(item))}")


def validate_projection(doc: Any) -> list[str]:
    """Every problem of a projection report at once (empty: accepted); the handler adds its database checks."""
    import json
    if not isinstance(doc, dict):
        return ["the report must be a JSON object (see `hcb projection schema`)"]
    errors: list[str] = []
    try:
        size = len(json.dumps(doc))
    except (TypeError, ValueError):
        size = 0
        errors.append("the report must be plain JSON")
    if size > PROJECTION_MAX_BYTES:
        errors.append(f"the report is {size:,} bytes — at most {PROJECTION_MAX_BYTES:,}: shorten the texts")
    allowed = set(PROJECTION_EXAMPLE)
    unknown = [k for k in doc if k not in allowed]
    if unknown:
        errors.append(f"unknown fields {short(unknown)}; allowed: {sorted(allowed)}")
    _proj_text(errors, doc, "summary", doc.get("summary"), 1, 300, required=True)
    _proj_text(errors, doc, "market_label", doc.get("market_label"), 1, 60, required=True)
    basis = doc.get("basis")
    if basis not in PROJECTION_BASES:
        errors.append(f"basis: one of {', '.join(PROJECTION_BASES)}, got {short(basis)}")
    if doc.get("confidence") not in PROJECTION_CONFIDENCE:
        errors.append(f"confidence: one of {', '.join(PROJECTION_CONFIDENCE)}, got {short(doc.get('confidence'))}")
    _proj_text(errors, doc, "confidence_why", doc.get("confidence_why"), 1, 240, required=True)
    tr = doc.get("trend")
    if not isinstance(tr, dict):
        errors.append(f"trend: an object {{direction, why}}, got {short(tr)}")
    else:
        if tr.get("direction") not in PROJECTION_TRENDS:
            errors.append(f"trend.direction: one of {', '.join(PROJECTION_TRENDS)}, got {short(tr.get('direction'))}")
        _proj_text(errors, doc, "trend.why", tr.get("why"), 1, 240, required=True)
        if [k for k in tr if k not in ("direction", "why")]:
            errors.append("trend: only direction and why")
    _proj_list(errors, "assumptions", doc.get("assumptions"), 1, 8, 240, required=True)
    _proj_list(errors, "caveats", doc.get("caveats"), 1, 8, 240, required=True)
    none = basis == "none"
    for k in PROJECTION_NEEDS:
        if doc.get(k) is None and not none:
            errors.append(f"{k}: required unless basis is none")
    if doc.get("horizon_hours") is not None:
        _proj_number(errors, "horizon_hours", doc["horizon_hours"], lambda x: 0 < x <= 8760, "above 0 and at most 8760")
    if doc.get("menus_per_day") is not None:
        _proj_number(errors, "menus_per_day", doc["menus_per_day"], lambda x: 0 <= x <= 1440, "from 0 to 1440")
    if doc.get("selection_rate") is not None:
        _proj_range(errors, doc, "selection_rate", ("low", "mid", "high"), lambda x: 0 <= x <= 1, "from 0 to 1")
    if doc.get("profit_per_portfolio") is not None:
        _proj_range(errors, doc, "profit_per_portfolio", ("low", "mid", "high"), lambda x: abs(x) <= 1e9,
                    "at most 1e9 either way")
    if doc.get("capital_per_portfolio") is not None:
        _proj_range(errors, doc, "capital_per_portfolio", ("mid",), lambda x: 0 < x <= 1e10, "above 0 and at most 1e10")
    if doc.get("capital_basis") is not None and doc["capital_basis"] not in PROJECTION_CAPITAL_BASES:
        errors.append(f"capital_basis: full or budget, got {short(doc['capital_basis'])}")
    fees = doc.get("fees")
    if fees is not None:
        if not isinstance(fees, dict) or not isinstance(fees.get("included"), bool):
            errors.append(f"fees: an object {{included: true|false, words}}, got {short(fees)}")
        else:
            _proj_text(errors, doc, "fees.words", fees.get("words"), 1, 200, required=True)
            _proj_keys(errors, "fees", fees, ("included", "words"))
    cap = doc.get("capacity")
    if cap is not None:
        if not isinstance(cap, dict):
            errors.append(f"capacity: an object {{capital, why}}, got {short(cap)}")
        else:
            if cap.get("capital") is not None:
                _proj_number(errors, "capacity.capital", cap["capital"], lambda x: 0 < x <= 1e10,
                             "above 0 and at most 1e10 (or null)")
            _proj_text(errors, doc, "capacity.why", cap.get("why"), 1, 240, required=True)
            _proj_keys(errors, "capacity", cap, ("capital", "why"))
    rz = doc.get("realization")
    if rz is not None:
        if not isinstance(rz, dict):
            errors.append(f"realization: an object {{factor, coverage, source}}, got {short(rz)}")
        else:
            if rz.get("factor") is not None:
                _proj_number(errors, "realization.factor", rz["factor"], lambda x: -5 <= x <= 5, "from -5 to 5 (or null)")
            if rz.get("coverage") is not None and (not isinstance(rz["coverage"], str) or len(rz["coverage"]) > 160):
                errors.append(f"realization.coverage: a text of at most 160 characters, got {clip(repr(rz['coverage']))}")
            if rz.get("source") not in (None, *PROJECTION_REALIZATION):
                errors.append(f"realization.source: one of {', '.join(PROJECTION_REALIZATION)}, got {short(rz['source'])}")
            _proj_keys(errors, "realization", rz, ("factor", "coverage", "source"))
    _proj_list(errors, "sources", doc.get("sources"), 0, 8, 160, required=False)
    sda = doc.get("same_deals_as")
    if sda is not None:
        if not isinstance(sda, list) or len(sda) > 10 or not all(isinstance(x, str) and 0 < len(x) <= 40 for x in sda):
            errors.append(f"same_deals_as: at most 10 business ids, got {short(sda)}")
    if doc.get("inputs_sig") is not None and (not isinstance(doc["inputs_sig"], str) or len(doc["inputs_sig"]) > 40):
        errors.append(f"inputs_sig: the inputs' sig (at most 40 characters), got {short(doc['inputs_sig'])}")
    for path in _nonfinite(doc):
        if not any(e.startswith(path + ":") for e in errors):
            errors.append(f"{path}: a real number (not NaN or infinity) — the report must be plain JSON")
    return errors


def _proj_keys(errors: list[str], key: str, v: dict, allowed: tuple[str, ...]) -> None:
    bad = [k for k in v if k not in allowed]
    if bad:
        errors.append(f"{key}: unknown keys {short(bad)} — only {', '.join(allowed[:-1])} and {allowed[-1]}")


def _nonfinite(v: Any, path: str = "") -> list[str]:
    """The paths of every NaN or ±infinity in a report (`capacity.capital`, `assumptions[2]`)."""
    import math
    if isinstance(v, float) and not math.isfinite(v):
        return [path or "the report"]
    if isinstance(v, dict):
        return [p for k, x in v.items() for p in _nonfinite(x, f"{path}.{k}" if path else str(k))]
    if isinstance(v, list):
        return [p for i, x in enumerate(v) for p in _nonfinite(x, f"{path}[{i}]")]
    return []
