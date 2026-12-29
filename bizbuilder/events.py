"""The thinking stream."""
from __future__ import annotations

import json
from typing import Any, Callable

from . import db

MAX_TEXT = 20_000

_listeners: list[Callable[[str, str, str | None], None]] = []


def add_listener(fn: Callable[[str, str, str | None], None]) -> None:
    """Call `fn(kind, text, business_id)` after every emit() has stored its row."""
    if callable(fn) and fn not in _listeners:
        _listeners.append(fn)


def _no_cart_links(s: str) -> str:
    if "bu_" in s or "browser-use.com" in s:
        from . import cloud_browser
        s = cloud_browser.redact(s, limit=None)
    if "://" not in s:
        return s
    from . import sizing
    return sizing.mask_cart_links(s)


def _no_mail_codes(s: str, business_id: str | None) -> str:
    if not s or not business_id:
        return s
    try:
        from . import vault
        return vault.redact_business(s, business_id)
    except Exception:
        return s


def _data_no_mail_codes(s: str, business_id: str | None) -> str:
    if not s or not business_id:
        return s
    try:
        from . import vault
        if not vault.business_codes(business_id):
            return s
        return json.dumps(vault.redact_business(json.loads(s), business_id))
    except Exception:
        return s


def _no_birth_dates(s: str, run_id: str | None, as_json: bool = False) -> str:
    if not s or not run_id:
        return s
    try:
        from . import identity
        if not as_json:
            return identity.redact_run(s, run_id)
        if not identity.birth_values():
            return s
        return json.dumps(identity.redact_run(json.loads(s), run_id))
    except Exception:
        return s


def emit(kind: str, text: str = "", *, run_id: str | None = None,
         business_id: str | None = None, data: Any = None) -> int:
    if text and len(text) > MAX_TEXT:
        text = text[:MAX_TEXT] + f"\n… [{len(text) - MAX_TEXT} more characters]"
    stored = _no_birth_dates(_no_mail_codes(_no_cart_links(text or ""), business_id), run_id)
    eid = db.insert("events", {
        "run_id": run_id, "business_id": business_id, "ts": db.now(), "kind": kind,
        "text": stored,
        "data": _no_birth_dates(_data_no_mail_codes(_no_cart_links(json.dumps(data, default=str)), business_id), run_id,
                                as_json=True) if data is not None else None,
    })
    if run_id and kind != "state":
        db.x("UPDATE runs SET last_event_at=? WHERE id=?", (db.now(), run_id))
    for fn in tuple(_listeners):
        try:
            fn(kind, stored, business_id)
        except Exception:
            pass
    return eid


def state(business_id: str | None, what: str, **extra: Any) -> None:
    """Tell open UIs that panel `what` of a business changed."""
    emit("state", what, business_id=business_id, data=extra or None)


def system(business_id: str | None, text: str, run_id: str | None = None) -> None:
    emit("system", text, run_id=run_id, business_id=business_id)


def since(after_id: int, business_id: str | None = None, run_id: str | None = None,
          limit: int = 500) -> list[dict]:
    sql = "SELECT * FROM events WHERE id>?"
    args: list[Any] = [after_id]
    if run_id:
        sql += " AND run_id=?"
        args.append(run_id)
    elif business_id:
        sql += " AND (business_id=? OR business_id IS NULL)"
        args.append(business_id)
    sql += " ORDER BY id LIMIT ?"
    args.append(limit)
    rows = db.q(sql, args)
    for r in rows:
        r["data"] = db.jload(r["data"])
    return rows


def last_id() -> int:
    r = db.q1("SELECT MAX(id) AS m FROM events")
    return int(r["m"] or 0) if r else 0
