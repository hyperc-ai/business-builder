from __future__ import annotations

import math
from typing import Any

PARAMETER = "inventory_holding_weeks_before_writeoff"


def weeks_of(b: dict | None) -> int | None:
    """The horizon, in the menus' T, the business's requests declare: floor(latest_exit_T) + 1 of its reference timing — None without one (or when its meta cannot be read: nothing is declared, as before)."""
    try:
        from . import applicability
        ref = applicability.timing_ref(b or {})
    except Exception:
        return None
    if not ref:
        return None
    try:
        latest = float(ref.get("latest_exit_T"))
    except (TypeError, ValueError):
        return None
    if not math.isfinite(latest) or latest < 0:
        return None
    return int(math.floor(latest)) + 1


def market_type(horizon: int | None) -> dict:
    """A request's `market_type` for `horizon` — {} for none (the key is then left out of the body)."""
    return {"parameters": {PARAMETER: int(horizon)}} if horizon else {}


def left_out(report: Any) -> dict | None:
    if not isinstance(report, dict) or not report.get("menus_dropped_unsettled"):
        return None
    try:
        return {"menus": int(report["menus_dropped_unsettled"]),
                "rows": int(report.get("menus_rows_dropped_unsettled") or 0),
                "sales_rows": int(report.get("sales_rows_not_counted_unsettled") or 0)}
    except (TypeError, ValueError):
        return None


def note(left: dict, horizon: int | None) -> str:
    h = f" (T + {horizon} > 0)" if horizon else ""
    return (f"P34 left out {left['menus']} historical menu{'s' if left['menus'] != 1 else ''} ({left['rows']} rows) "
            f"whose write-off is still ahead{h}: no outcome of them is final yet, so this fit does not use them; each "
            "enters a later fit once it is written off. Keep building them as they are — never drop, relabel or "
            "trim them for this")
