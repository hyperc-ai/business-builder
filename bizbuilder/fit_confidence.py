from __future__ import annotations

import contextlib
import json
import math
from pathlib import Path
import sqlite3
import time


class Changed(ValueError):
    """The prepared request must be discarded and planned again."""


def number(v) -> float:
    if (type(v) not in (float, int) or not -1 <= v <= 1 or round(v, 2) != v):
        raise ValueError("Invalid model confidence. Check the Risk tab before fitting.")
    return float(v)


def _object(raw) -> dict:
    if raw in (None, ""):
        return {}
    value = json.loads(raw) if isinstance(raw, str) else raw
    if not isinstance(value, dict):
        raise ValueError("Cannot read the Risk settings. Check the Risk tab before fitting.")
    return value


def resolve(b: dict, default: float, now: float | None = None) -> dict:
    brief = _object(b.get("risk_brief"))
    if brief and brief.get("seq") and "cc" not in brief:
        raise ValueError("Missing confidence in the Risk record.")
    cc = brief.get("cc")
    source, at, until = "risk", brief.get("at"), None
    if cc is None:
        temp = _object(_object(b.get("meta")).get("fit_selectivity"))
        until = float(temp.get("until") or 0)
        if not math.isfinite(until):
            raise ValueError("Invalid temporary Risk expiry.")
        if until > (time.time() if now is None else now):
            source, cc, at = "meta", temp.get("cc"), temp.get("at")
        else:
            source, cc, at, until = "default", default, 0, None
    at, seq = float(at or 0), brief.get("seq", 0)
    if not math.isfinite(at) or type(seq) is not int or seq < 0:
        raise ValueError("Invalid Risk revision.")
    return {"cc": number(cc), "source": source, "at": at, "until": until, "revision": seq}


def check(body: dict, expected: dict) -> None:
    if number(body.get("confidence_correction")) != expected["cc"]:
        raise ValueError("P34 confidence differs from Risk. Request blocked.")


@contextlib.contextmanager
def sending(guard: dict, body: dict):
    """Fence concurrent Risk edits through the first HTTP bytes only, never the reply."""
    check(body, guard["expected"])
    bid = guard["business_id"]
    with contextlib.closing(sqlite3.connect(Path(guard["db"]).resolve().as_uri() + "?mode=rw",
                                           uri=True, timeout=5)) as conn:
        conn.execute("BEGIN IMMEDIATE")
        row = conn.execute("SELECT risk_brief,meta FROM businesses WHERE id=?", (bid,)).fetchone()
        if not row:
            raise ValueError("Missing business for the Risk check.")
        b = {"risk_brief": row[0], "meta": row[1]}
        active = resolve(b, guard["default"])
        version = conn.execute("SELECT seq,levers FROM risk_versions WHERE business_id=? ORDER BY id DESC LIMIT 1",
                               (bid,)).fetchone()
        saved = _object(version[1]).get("confidence") if version else None
        if ((version[0] if version else 0) != active["revision"] or
                (number(saved) if saved is not None else None) != _object(row[0]).get("cc")):
            raise ValueError("Inconsistent Risk record. Request blocked.")
        if active != guard["expected"]:
            raise Changed("Risk changed before upload. Rebuild the request using the active confidence.")
        yield
