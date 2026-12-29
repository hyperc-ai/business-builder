from __future__ import annotations

import csv
import hashlib
import os
import pathlib
import re
import threading
import time
from typing import Any

from fastapi import APIRouter, Body, HTTPException, Request

from . import caller, db, events, heap, p34, safety, schemas
from . import workflow_schema

router = APIRouter()

LIVE = ("open", "pending", "stale")
DONE = ("settled", "cancelled", "closed")
LIVE_TRADES = ("committed", "open", "cancel_requested")
SOURCE_KINDS = ("app", "file", "table", "api", "page", "manual")
SOURCE_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.:-]{0,47}$")
SECOND_SNAPSHOT_S = 20 * 60
MASS_CLOSE_SHARE, MASS_CLOSE_MIN = 0.5, 3
BATCH = 65536
EXCLUDED_MAX = 500
KEYS_MAX = 200_000
WARNINGS_MAX = 50
IDENTITY_DETAIL = ("account_id", "market_position_id", "position_id", "order_id", "venue_item_id")
ITEM_IDS_DETAIL = "venue_item_ids"
ITEM_IDS_MAX = 500
OWN_DETAIL = ("market_id", "reported_id", "first_seen_at", "released_at", "released_by", "hold_note", "reheld_at", "not_from",
              "missing_since", "qty_down_at")
POS_WORDS = {"open": "open", "pending": "pending", "stale": "no update lately", "settled": "settled",
             "cancelled": "cancelled", "closed": "closed"}
RELEASE_CONFIRM = "Release “{key}”? Only when you no longer hold it — the robot may put it in the next cart."
EMPTY = {"label": "No positions",
         "text": "Placed portfolios are tracked here; their items stay out of new carts while held."}



def _day(ts: float | None) -> str:
    if not ts:
        return "an unknown day"
    t = time.localtime(float(ts))
    return f"{t.tm_mday} {time.strftime('%b', t)}"


def _ago(ts: float | None, now: float | None = None) -> str:
    if not ts:
        return "never"
    s = max(0.0, (now or time.time()) - float(ts))
    if s < 90:
        return "just now"
    if s < 5400:
        return f"{int(s // 60)} min ago"
    if s < 2 * 86400:
        return f"{int(round(s / 3600))} h ago"
    return f"{int(s // 86400)} days ago"


def _num(v: Any) -> str:
    try:
        return f"{float(v):g}"
    except (TypeError, ValueError):
        return str(v)


def money(v: Any) -> str:
    try:
        f = float(v)
    except (TypeError, ValueError):
        return "—"
    sign, f = ("-" if f < 0 else ""), abs(f)
    return f"{sign}${f:,.0f}" if f == int(f) else f"{sign}${f:,.2f}"


def _int(v: Any) -> int | None:
    if v is None or isinstance(v, bool):
        return None
    if isinstance(v, int):
        return v
    if isinstance(v, float):
        return int(v) if v.is_integer() else None
    s = str(v).strip().lstrip("#")
    return int(s) if s.isdigit() else None


def _ts(v: Any) -> float | None:
    from .cleanup import parse_ts
    return parse_ts(v)


def _iso(ts: float | None) -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(float(ts))) if ts else ""


def _biz(bid: str) -> dict:
    b = db.business(bid)
    if not b:
        raise HTTPException(404, "unknown business")
    return b


def scope(b: dict, col: str = "business_id") -> tuple[str, tuple]:
    if (db.get_setting("holds_scope", "market") or "market") == "business":
        return f"{col}=?", (b["id"],)
    return f"{col} IN (SELECT id FROM businesses WHERE market_id=?)", (b["market_id"],)


def _scope_ids(b: dict) -> set[str]:
    cond, args = scope(b, "id")
    return {r["id"] for r in db.q(f"SELECT id FROM businesses WHERE {cond}", args)}


def _lines(t: dict) -> list[dict]:
    v = t.get("lines")
    v = db.jload(v, []) if isinstance(v, str) else v
    return [ln for ln in (v or []) if isinstance(ln, dict)]


def _meta(row: dict) -> dict:
    v = row.get("meta")
    v = db.jload(v, {}) if isinstance(v, str) else v
    return v if isinstance(v, dict) else {}


def _detail(row: dict | None) -> dict:
    v = (row or {}).get("detail")
    v = db.jload(v, {}) if isinstance(v, str) else v
    return v if isinstance(v, dict) else {}


def order_keys(p: dict | None) -> set[str]:
    """The line keys a position WITHOUT a key says it covers: a monitor that reports one row per ORDER (not per line) lists the order's line keys in `detail.keys`."""
    ks = _detail(p).get("keys")
    return {str(k) for k in ks if k not in (None, "") and isinstance(k, (str, int)) and not isinstance(k, bool)} \
        if isinstance(ks, list) else set()


def display_id(p: dict) -> str:
    """The id the market itself uses (a cross-business id carries a prefix in the table)."""
    return str(_detail(p).get("market_id") or p["id"])



def _pid(bid: str, raw: str, source: str | None = None, account: str = "", reserved: dict | None = None) -> str:
    """The table id of a reported position."""
    if source is not None:
        from . import position_accounting as pa
        suffix = hashlib.sha256(f"{source}\0{account}".encode()).hexdigest()[:16]
        scoped = f"{bid}:{suffix}:{raw}"
        signature = (bid, source, account, raw)

        def compatible(candidate):
            if reserved is not None and candidate in reserved:
                return reserved[candidate] == signature
            old = db.q1("SELECT * FROM positions WHERE id=?", (candidate,))
            return not old or (old["business_id"] == bid and old.get("source") == source and pa.reported_id(old) == raw and
                               not (pa.account_id(old) and account and pa.account_id(old) != account))

        if db.q1("SELECT 1 FROM positions WHERE id=?", (scoped,)) and compatible(scoped):
            candidate = scoped
        else:
            candidate = _pid(bid, raw)
            if not compatible(candidate):
                candidate = scoped
                salt = 0
                while not compatible(candidate):
                    salt += 1
                    candidate = f"{scoped}:{salt}"
        if reserved is not None:
            reserved[candidate] = signature
        return candidate
    pref = f"{bid[-6:]}:{raw}"
    owner = db.q1("SELECT business_id FROM positions WHERE id=?", (pref,))
    if owner and owner["business_id"] != bid:
        return f"{bid}:{raw}"
    if owner:
        return pref
    row = db.q1("SELECT business_id FROM positions WHERE id=?", (raw,))
    return pref if row and row["business_id"] != bid else raw


def _row_errors(p: Any) -> list[str]:
    if not isinstance(p, dict):
        return schemas.validate_position(p)
    errs = schemas.validate_position({**p, "status": "settled"} if p.get("status") == "closed" else p)
    if errs and p.get("status") not in ("open", "settled", "cancelled", "pending", "closed"):
        errs = [e if not e.startswith("status:") else "status: one of open|pending|settled|cancelled|closed"
                for e in errs]
    if p.get("trade_id") not in (None, "") and _int(p.get("trade_id")) is None:
        errs.append("trade_id: a portfolio number, e.g. 7")
    if p.get("detail") is not None and not isinstance(p.get("detail"), dict):
        errs.append("detail: an object")
    if isinstance(p.get("detail"), dict):
        for field in IDENTITY_DETAIL:
            v = p["detail"].get(field)
            if v is not None and (not isinstance(v, (str, int)) or isinstance(v, bool) or len(str(v)) > 256):
                errs.append(f"detail.{field}: text or integer, up to 256 characters")
        ids = p["detail"].get(ITEM_IDS_DETAIL)
        if ids is not None and (not isinstance(ids, list) or len(ids) > ITEM_IDS_MAX or not all(
                isinstance(v, (str, int)) and not isinstance(v, bool) and len(str(v)) <= 256 for v in ids)):
            errs.append(f"detail.{ITEM_IDS_DETAIL}: a list of up to {ITEM_IDS_MAX} item ids (text or integer, up to "
                        "256 characters each)")
    if p.get("source") not in (None, "") and not SOURCE_RE.match(str(p.get("source"))):
        errs.append("source: a short name (letters, digits, - _ . :), e.g. market_api")
    return errs


def _live_trades(b: dict) -> list[dict]:
    """Placed portfolios in scope, newest first, with their line keys and the keys the member placed (for linking a position by its key)."""
    cond, args = scope(b)
    out = []
    for t in db.q(f"SELECT id, business_id, lines, meta, created_at FROM trades WHERE {cond} AND status IN (?,?,?) "
                  "ORDER BY id DESC", (*args, *LIVE_TRADES)):
        lines = _lines(t)
        keys = {str(ln.get("key")) for ln in lines if ln.get("key") not in (None, "")}
        meta = _meta(t)
        placed = {str(k) for k in meta["placed_keys"]} & keys if isinstance(meta.get("placed_keys"), list) else keys
        out.append({"id": t["id"], "business_id": t["business_id"], "lines": lines, "keys": keys, "placed": placed,
                    "created_at": float(t["created_at"] or 0)})
    return out


LINK_SLACK_S = 86400


def _trade(tid: int, tcache: dict) -> dict | None:
    if tid not in tcache:
        r = db.q1("SELECT id, business_id, lines FROM trades WHERE id=?", (tid,))
        if r:
            lines = _lines(r)
            r = {"id": r["id"], "business_id": r["business_id"], "lines": lines,
                 "keys": {str(ln.get("key")) for ln in lines if ln.get("key") not in (None, "")}}
        tcache[tid] = r
    return tcache[tid]


def _link(p: dict, raw: str, key: str, tid: int | None, detail: dict, in_scope: set, live: list,
          warnings: list, opened: float | None = None, quiet: bool = False,
          tcache: dict | None = None) -> tuple[str, int | None]:
    not_from = {_int(x) for x in detail.get("not_from") or []}
    tcache = {t["id"]: t for t in live} if tcache is None else tcache
    if tid is not None:
        t = _trade(tid, tcache)
        if not t or t["business_id"] not in in_scope:
            warnings.append(f"position {raw}: portfolio #{tid} is not a portfolio of this business — not linked")
            tid = None
        elif tid in not_from:
            warnings.append(f"position {raw}: the member said it is not from portfolio #{tid} — not linked")
            tid = None
        elif key:
            keys = t["keys"]
            if keys and key not in keys:
                warnings.append(f"position {raw}: item “{key}” is not a line of portfolio #{tid} — linked by its "
                                "number, but the portfolio settles only when each of its lines is reported with "
                                "that line's key")
    if tid is None and key:
        done = p.get("status") not in ("open", "pending")
        fits = [t for t in live if key in t["keys"] and t["id"] not in not_from
                and (opened is None or opened >= t["created_at"] - LINK_SLACK_S)]
        hit = next((t for t in fits if key in t["placed"]), None) or next(iter(fits), None)
        if hit and done and opened is None:
            if not quiet:
                warnings.append(f"position {raw} (item “{key}”) is {p.get('status')} and has no `trade_id` or "
                                f"`opened_at` — not linked to portfolio #{hit['id']} (it may be an older holding); "
                                "report its trade_id when it is from that portfolio")
            hit = None
        tid = hit["id"] if hit else None
        if tid is None and not done:
            warnings.append(f"position {raw} (item “{key}”): no placed portfolio has this item — recorded "
                            f"unlinked; it keeps “{key}” out of new carts while open")
    if tid is not None and not key:
        lines = (_trade(tid, tcache) or {}).get("lines") or []
        keys = list(dict.fromkeys(str(ln.get("key")) for ln in lines if ln.get("key") not in (None, "")))
        if len(keys) == 1:
            key = keys[0]
        else:
            for k in (detail.get("key"), detail.get("offer_key")):
                if k not in (None, "") and str(k) in keys:
                    key = str(k)
                    break
        if not key and p.get("status") in ("open", "pending"):
            warnings.append(f"position {raw} (portfolio #{tid}): no `key` — report the menu key so it keeps its "
                            "item out of new carts")
        elif not key and len(keys) > 1 and not quiet and not order_keys({"detail": detail}) & set(keys):
            warnings.append(f"position {raw} (portfolio #{tid}) is {p.get('status')} with no `key` — it cannot say "
                            f"which of the portfolio's {len(keys)} lines it closed, so they stay held: report each "
                            "line's `key`, or list the lines of an order in `detail.keys`")
    if tid is None and not key and p.get("status") in ("open", "pending"):
        warnings.append(f"position {raw}: no `key` and no `trade_id` — recorded, but it holds no item and moves no "
                        "portfolio")
    return key, tid


def _account_rows(b: dict, rows: list[dict], source: str) -> list[dict]:
    from . import position_accounting as pa
    observed_accounts: dict[tuple, set] = {}
    for p in db.q("SELECT id, detail, source FROM positions WHERE business_id=?", (b["id"],)):
        if a := pa.account_id(p):
            observed_accounts.setdefault((p["source"], pa.reported_id(p)), set()).add(a)
    for p in rows:
        if a := pa.account_id(p):
            observed_accounts.setdefault((str(p.get("source") or source), str(p["id"])), set()).add(a)
    normalized = []
    seen = set()
    for i, p in enumerate(rows):
        known = observed_accounts.get((str(p.get("source") or source), str(p["id"])), set())
        if not pa.account_id(p) and len(known) > 1:
            raise HTTPException(422, {"errors": [f"position {p['id']}: detail.account_id is required — this source "
                                                "reports that ID on more than one account"]})
        if not pa.account_id(p) and len(known) == 1:
            p = {**p, "detail": {**(p.get("detail") or {}), "account_id": next(iter(known))}}
        identity = (str(p.get("source") or source), pa.account_id(p), str(p["id"]))
        if identity in seen:
            raise HTTPException(422, {"errors": [f"[{i}] id: {p['id']} occurs twice for the same source/account"]})
        seen.add(identity)
        normalized.append(p)
    return normalized


def upsert(b: dict, rows: list, *, source: str = "hcb", complete: bool = False, allow_empty: bool = False,
           allow_mass_close: bool = False, note: str = "") -> dict:
    rows = rows if isinstance(rows, list) else ([] if rows is None else [rows])
    source = str(source or "hcb").strip()
    note = str(note or "").strip()[:500]
    errs = [] if SOURCE_RE.match(source) else ["source: a short name (letters, digits, - _ . :), e.g. market_api"]
    from . import position_accounting as pa
    seen: dict[tuple, int] = {}
    for i, p in enumerate(rows):
        errs += [f"[{i}] {e}" for e in _row_errors(p)]
        if not isinstance(p, dict):
            continue
        rs = str(p.get("source") or source).strip()
        if complete and rs != source:
            errs.append(f"[{i}] source: a complete snapshot covers ONE source ({source}); this row says {rs} — send "
                        "it in its own upsert")
        if p.get("id") not in (None, ""):
            raw = str(p["id"])
            observation = (rs, pa.account_id(p), raw)
            if observation in seen:
                errs.append(f"[{i}] id: {raw} also appears at [{seen[observation]}] — send each position once")
            seen.setdefault(observation, i)
    if errs:
        raise HTTPException(422, {"errors": errs})
    if not rows and not complete:
        return {"ok": True, "upserted": 0, "closed": 0, "missing": 0, "open": None, "warnings": []}
    now = time.time()
    bid = b["id"]
    warnings: list[str] = []
    touched: set[int] = set()
    closed_ids: list[str] = []
    reheld: list[str] = []
    own: list[tuple[dict, dict | None]] = []
    missing = 0
    in_scope = _scope_ids(b)
    live = _live_trades(b)
    tcache = {t["id"]: t for t in live}
    with db._write_lock:
        rows = _account_rows(b, rows, source)
        src_open = db.q("SELECT * FROM positions WHERE business_id=? AND source=? AND status IN (?,?,?) "
                        "AND gone_at IS NULL", (bid, source, *LIVE)) if complete else []
        reserved: dict = {}
        pids = [_pid(bid, str(p["id"]), str(p.get("source") or source), pa.account_id(p), reserved) for p in rows]
        pid_set = set(pids)
        gone = [r for r in src_open if r["id"] not in pid_set]
        if complete:
            refusals, needs_note = [], False
            if not rows and src_open:
                if not allow_empty:
                    refusals.append(f"this snapshot of {source} is empty, but {len(src_open)} of its positions are "
                                    f"open ({', '.join(display_id(r) for r in src_open[:5])}"
                                    f"{' …' if len(src_open) > 5 else ''}) — if every one of them really is gone, "
                                    "send it again with --allow-empty --note '<why>'")
                needs_note = True
            elif len(gone) >= MASS_CLOSE_MIN and len(gone) > MASS_CLOSE_SHARE * len(src_open):
                if not allow_mass_close:
                    refusals.append(f"this snapshot of {source} leaves out {len(gone)} of its {len(src_open)} open "
                                    f"positions ({', '.join(display_id(r) for r in gone[:5])}"
                                    f"{' …' if len(gone) > 5 else ''}) — a partial read? If they really closed, "
                                    "send it again with --allow-mass-close --note '<why>'")
                needs_note = True
            if not refusals and needs_note and not note:
                refusals.append("note: say why so many positions are gone (it is recorded with the closing)")
            if refusals:
                raise HTTPException(422, {"errors": refusals})
        for p, pid in zip(rows, pids):
            raw = str(p["id"])
            old = db.q1("SELECT * FROM positions WHERE id=?", (pid,))
            od = _detail(old)
            detail = dict(p["detail"]) if isinstance(p.get("detail"), dict) else dict(od)
            for k in OWN_DETAIL:
                if k in od:
                    detail[k] = od[k]
                else:
                    detail.pop(k, None)
            detail.pop("missing_since", None)
            for identity_field in (*IDENTITY_DETAIL, ITEM_IDS_DETAIL):
                if identity_field not in detail and identity_field in od:
                    detail[identity_field] = od[identity_field]
            if pid != raw:
                detail["market_id"] = raw
            detail["reported_id"] = raw
            try:
                if old and "qty" in p and p["qty"] is not None and old.get("qty") is not None and \
                        float(p["qty"]) < float(old["qty"]) - 1e-9:
                    detail["qty_down_at"] = now
            except (TypeError, ValueError):
                pass
            detail.setdefault("first_seen_at", now)
            key = str(p["key"]).strip() if p.get("key") not in (None, "") else str((old or {}).get("key") or "")
            tid = _int(p.get("trade_id")) if p.get("trade_id") not in (None, "") else (old or {}).get("trade_id")
            opened = _ts(p["opened_at"] if p.get("opened_at") not in (None, "") else (old or {}).get("opened_at"))
            key, tid = _link(p, raw, key, tid, detail, in_scope, live, warnings, opened,
                             quiet=bool(old) and old["status"] not in LIVE, tcache=tcache)
            if _another_lot(old, key, detail):
                detail.pop("qty_down_at", None)
            hold = (old or {}).get("hold") or ""
            if hold == "released" and p["status"] in ("open", "pending") and float(od.get("released_at") or 0) < now:
                hold = ""
                detail["reheld_at"] = now
                reheld.append(raw)
                warnings.append(f"Position {raw} is open again — its item is held again")
            if old and old.get("gone_at") and p["status"] in ("open", "pending"):
                warnings.append(f"Position {raw} is back in {source}'s report — open again")

            def val(f: str, p=p, old=old):
                return p.get(f) if f in p else (old or {}).get(f)
            db.x("INSERT INTO positions(id,business_id,trade_id,market_ref,status,qty,cost_basis,pnl_so_far,"
                 "realized_pnl,opened_at,settles_at,detail,updated_at,key,source,hold,last_seen_at,gone_at) "
                 "VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,NULL) ON CONFLICT(id) DO UPDATE SET "
                 "trade_id=excluded.trade_id, market_ref=excluded.market_ref, status=excluded.status, qty=excluded.qty, "
                 "cost_basis=excluded.cost_basis, pnl_so_far=excluded.pnl_so_far, realized_pnl=excluded.realized_pnl, "
                 "opened_at=excluded.opened_at, settles_at=excluded.settles_at, detail=excluded.detail, "
                 "updated_at=excluded.updated_at, key=excluded.key, source=excluded.source, hold=excluded.hold, "
                 "last_seen_at=excluded.last_seen_at, gone_at=NULL",
                 (pid, bid, tid, str(val("market_ref") or ""), p["status"], val("qty"), val("cost_basis"),
                  val("pnl_so_far"), val("realized_pnl"), val("opened_at"), val("settles_at"), db.jdump(detail), now,
                  key, str(p.get("source") or source), hold, now))
            for t in (tid, (old or {}).get("trade_id")):
                if t is not None:
                    touched.add(int(t))
            if tid is not None:
                own.append(_own_event(pid, tid, key, p, old, detail, val("qty"), now))
        for r in gone:
            d = _detail(r)
            since = d.get("missing_since")
            if since is None:
                d["missing_since"] = now
                db.x("UPDATE positions SET detail=? WHERE id=?", (db.jdump(d), r["id"]))
                missing += 1
            elif now - float(since) >= SECOND_SNAPSHOT_S:
                d["closed_by"] = f"missing from two complete snapshots of {source}" + (f" ({note})" if note else "")
                db.x("UPDATE positions SET status='closed', gone_at=?, updated_at=?, detail=? WHERE id=?",
                     (now, now, db.jdump(d), r["id"]))
                closed_ids.append(display_id(r))
                if r["trade_id"] is not None:
                    touched.add(int(r["trade_id"]))
                    own.append(({"id": r["id"], "trade_id": r["trade_id"], "key": r.get("key") or "",
                                 "qty": r.get("qty"), "status": "closed", "detail": d},
                                {"units": r.get("qty"), "at": now, "closed": True, "gone": True}))
            else:
                missing += 1
        for s in {str(p.get("source") or source) for p in rows} | ({source} if complete else set()):
            _ensure_source(b, s)
            n_open = db.q1("SELECT COUNT(*) n FROM positions WHERE business_id=? AND source=? AND status IN (?,?,?) "
                           "AND gone_at IS NULL", (bid, s, *LIVE))["n"]
            full = complete and s == source
            db.x("UPDATE position_sources SET last_checked_at=?, open_count=?, updated_at=?"
                 + (", last_complete_at=?" if full else "") + (", note=?" if note and s == source else "")
                 + " WHERE business_id=? AND name=?",
                 (now, n_open, now, *((now,) if full else ()), *((note,) if note and s == source else ()), bid, s))
    if closed_ids:
        events.emit("supervisor", f"{len(closed_ids)} position{'s' if len(closed_ids) != 1 else ''} of {source} "
                                  f"closed — missing from two complete snapshots 20+ min apart: "
                                  f"{', '.join(closed_ids[:10])}{' …' if len(closed_ids) > 10 else ''}"
                                  + (f" ({note})" if note else ""), business_id=bid)
    for raw in reheld:
        events.emit("supervisor", f"position {raw} was reported open again after its item was released — the item "
                                  "is held again", business_id=bid)
    if closed_ids or any(isinstance(p, dict) and p.get("status") not in LIVE for p in rows):
        try:
            from . import execution
            execution.withdraw_closed(db.business(bid) or b)
        except Exception as e:
            events.emit("error", f"the exit price items did not follow the position report: {e}", business_id=bid)
    _own_follow(b, own)
    if touched:
        try:
            from . import portfolio
            portfolio.on_positions(b, sorted(touched))
        except Exception as e:
            events.emit("error", f"portfolios did not follow the position report: {e}", business_id=bid)
    refresh_files(db.business(bid) or b)
    events.state(bid, "positions")
    events.state(bid, "trades")
    n_open = db.q1("SELECT COUNT(*) n FROM positions WHERE business_id=? AND source=? AND status IN (?,?,?) "
                   "AND gone_at IS NULL", (bid, source, *LIVE))["n"]
    if len(warnings) > WARNINGS_MAX:
        warnings = warnings[:WARNINGS_MAX] + [f"… and {len(warnings) - WARNINGS_MAX} more"]
    return {"ok": True, "upserted": len(rows), "closed": len(closed_ids), "missing": missing, "open": n_open,
            "warnings": warnings}


def _another_lot(old: dict | None, key: str, detail: dict) -> bool:
    """The id the market reports stands for other goods than before: a page that numbers its rows gave them new numbers."""
    if not old or not key or not old.get("key") or str(old["key"]) == key:
        return False
    from . import own_lines
    was = {i["venue_item_id"] for i in own_lines.reported_items({"detail": _detail(old)})}
    is_ = {i["venue_item_id"] for i in own_lines.reported_items({"detail": detail})}
    return bool(was and is_) and not was & is_


def _own_event(pid: str, tid: int, key: str, p: dict, old: dict | None, detail: dict, qty: Any,
               now: float) -> tuple[dict, dict | None]:
    pos = {"id": pid, "trade_id": tid, "key": key, "qty": qty, "status": p.get("status"), "detail": detail}
    old = None if _another_lot(old, key, detail) else old
    sale: dict | None = None
    try:
        was = float(old["qty"]) if old and old.get("qty") is not None else None
        is_ = float(qty) if qty is not None else None
        live_before = bool(old) and old.get("status") in LIVE
        if p.get("status") in ("settled", "closed") and (live_before or not old):
            sale = {"units": was if old and was is not None else is_, "at": now, "closed": True}
        elif p.get("status") == "cancelled" and (live_before or not old):
            sale = {"units": 0, "at": now, "closed": True}
        elif was is not None and is_ is not None and is_ < was - 1e-9 and p.get("status") in LIVE:
            sale = {"units": was - is_, "at": now}
    except (TypeError, ValueError):
        sale = None
    try:
        sale = _own_sale_facts(sale, p, old, detail, now)
    except Exception:
        pass
    return pos, sale


def _own_sale_facts(sale: dict | None, p: dict, old: dict | None, detail: dict, now: float) -> dict | None:
    if p.get("status") == "cancelled":
        return sale
    raw = detail.get("fills") if isinstance(detail.get("fills"), list) else []
    one = detail.get("sale") if isinstance(detail.get("sale"), dict) else None
    fills = [dict(e) for e in [*raw, *([one] if one else [])][:200] if isinstance(e, dict)
             and (e.get("fill_id") or e.get("order_id")) not in (None, "")]
    if sale is None:
        return {"units": 0, "at": now, "fills": fills} if fills else None
    if fills:
        sale["fills"] = fills
    if not sale.get("units"):
        return sale
    if detail.get("venue") not in (None, ""):
        sale["venue"] = str(detail["venue"])[:200]
    if one and (one.get("fill_id") or one.get("order_id")) in (None, ""):
        for k in ("price", "venue", "at"):
            if one.get(k) not in (None, ""):
                sale[k] = one[k]
    if sale.get("price") in (None, ""):
        try:
            u = float(sale["units"])
            was = float(old["qty"]) if old and old.get("qty") is not None else float(p.get("qty") or u)
            basis = (old or {}).get("cost_basis") if (old or {}).get("cost_basis") is not None else p.get("cost_basis")
            gained = float(p["realized_pnl"]) - float((old or {}).get("realized_pnl") or 0.0)
            if u > 0 and was > 0 and basis is not None:
                sale["price"] = round(float(basis) / was + gained / u, 6)
                sale["price_basis"] = "derived"
        except (KeyError, TypeError, ValueError):
            pass
    return sale


def _own_follow(b: dict, own: list[tuple[dict, dict | None]]) -> None:
    """After a report is recorded: the venue item ids it carried and the sales it shows go to the own trade record (own_lines.confirm / sold)."""
    todo = [(pos, sale) for pos, sale in own
            if sale is not None or any(pos["detail"].get(f) for f in ("venue_item_id", ITEM_IDS_DETAIL, "items"))]
    if not todo:
        return
    try:
        from . import own_lines
        for pos, sale in todo:
            own_lines.confirm(b, pos)
            if sale is not None:
                own_lines.sold(b, pos, sale)
    except Exception as e:
        events.emit("error", f"the own trade record did not follow the position report: {e}", business_id=b["id"])


def _ensure_source(b: dict, name: str) -> None:
    """A source a report names before anyone registered it (kept, so the member sees where positions come from)."""
    if db.q1("SELECT 1 FROM position_sources WHERE business_id=? AND name=?", (b["id"], name)):
        return
    manual = name == "manual"
    now = time.time()
    db.x("INSERT OR IGNORE INTO position_sources(business_id,name,kind,location,about,created_at,updated_at) "
         "VALUES(?,?,?,?,?,?,?)",
         (b["id"], name, "manual" if manual else "app", "",
          "what you reported yourself" if manual else "registered by its first report", now, now))


def add_source(b: dict, *, name: str, kind: str, location: str = "", about: str = "") -> dict:
    errs = []
    name = name.strip() if isinstance(name, str) else ""
    kind = kind.strip() if isinstance(kind, str) else ""
    if not SOURCE_RE.match(name):
        errs.append("name: a short name (letters, digits, - _ . :, up to 48 characters), e.g. market_api")
    if kind not in SOURCE_KINDS:
        errs.append(f"kind: one of {' | '.join(SOURCE_KINDS)}")
    errs += [f"{f}: text" for f, v in (("location", location), ("about", about)) if v is not None
             and not isinstance(v, str)]
    location = location.strip() if isinstance(location, str) else ""
    about = about.strip() if isinstance(about, str) else ""
    if len(location) > 500:
        errs.append("location: up to 500 characters (a URL, a path in the business folder, a table name)")
    if len(about) > 2000:
        errs.append("about: up to 2000 characters")
    if errs:
        raise HTTPException(422, {"errors": errs})
    now = time.time()
    with db._write_lock:
        old = db.q1("SELECT * FROM position_sources WHERE business_id=? AND name=?", (b["id"], name))
        if old and (old["kind"], old["location"], old["about"]) == (kind, location, about):
            return {**old, "stored": "unchanged"}
        db.x("INSERT INTO position_sources(business_id,name,kind,location,about,created_at,updated_at) "
             "VALUES(?,?,?,?,?,?,?) ON CONFLICT(business_id,name) DO UPDATE SET kind=excluded.kind, "
             "location=excluded.location, about=excluded.about, updated_at=excluded.updated_at",
             (b["id"], name, kind, location, about, now, now))
        row = db.q1("SELECT * FROM position_sources WHERE business_id=? AND name=?", (b["id"], name))
    events.emit("supervisor", f"position source “{name}” ({kind}) {'updated' if old else 'registered'}"
                + (f": {location}" if location else ""), business_id=b["id"])
    try:
        write_files(b, csv_too=False)
    except Exception as e:
        events.emit("error", f"POSITIONS.md was not rewritten: {e}", business_id=b["id"])
    events.state(b["id"], "positions")
    return {**row, "stored": "updated" if old else "added"}



def _rules() -> tuple[float, float]:
    from . import cleanup
    return float(cleanup.setting("order_hold_days")), float(cleanup.setting("stale_position_days"))


def _since(p: dict) -> float:
    return float(_ts(p.get("opened_at")) or _detail(p).get("first_seen_at") or p.get("last_seen_at")
                 or p.get("updated_at") or 0)


def _sibling(b: dict, h: dict) -> str:
    return f" by “{h['business_name']}” (same market account)" if h["business_id"] != b["id"] else ""


def _position_hold(b: dict, p: dict, checked: dict, now: float, stale_days: float) -> dict:
    since = _since(p)
    last = checked.get((p["business_id"], p["source"])) or p.get("last_seen_at") or p.get("updated_at")
    unconfirmed = bool(not last or now - float(last) > stale_days * 86400)
    disp = display_id(p)
    parts = ([f"qty {_num(p['qty'])}"] if p.get("qty") is not None else []) + \
        ([f"from {p['source']}"] if p.get("source") else []) + (["no update lately"] if p["status"] == "stale" else [])
    state = "pending" if p["status"] == "pending" else "open"
    h = {"key": str(p["key"]), "why": "position", "position_id": p["id"], "trade_id": p.get("trade_id"),
         "business_id": p["business_id"], "business_name": p.get("business_name") or "", "since": since or None,
         "qty": p.get("qty"), "source": p.get("source") or "", "unconfirmed": unconfirmed,
         "status": p["status"], "display_id": disp}
    label = f"Held — position {disp} {state} since {_day(since)}" + (f" ({', '.join(parts)})" if parts else "")
    label += _sibling(b, h)
    if unconfirmed and p.get("source") == "manual":
        label += f" — reported by hand {_ago(last, now)}; still held?"
    elif unconfirmed:
        label += f" — {p.get('source') or 'its source'} not checked for {_num(stale_days)}+ days"
    h["label"] = label
    h["release_confirm"] = RELEASE_CONFIRM.format(key=h["key"])
    return h


ORDER_SEEN = {"": "not yet seen at the market", "lines": "this line not reported yet",
              "keyless": "reported without saying which lines"}


def _order_hold(b: dict, t: dict, ln: dict, since: float, unconfirmed: bool, old: bool, now: float,
                reported: str = "") -> dict:
    tid = t["id"]
    seen = ORDER_SEEN.get(reported, ORDER_SEEN[""])
    h = {"key": str(ln["key"]), "why": "order", "position_id": None, "trade_id": tid, "business_id": t["business_id"],
         "business_name": t.get("business_name") or "", "since": since, "qty": ln.get("qty"), "source": "",
         "unconfirmed": unconfirmed, "status": t["status"], "seen": seen}
    if old:
        label = (f"Old order — still held? Portfolio #{tid} was placed {_day(since)} and nothing has reported this "
                 "item since")
    elif t["status"] == "cancel_requested":
        label = f"Held — in portfolio #{tid}, being cancelled ({seen})"
    else:
        label = f"Held — in placed portfolio #{tid} ({seen})"
    label += _sibling(b, h)
    if unconfirmed and not old:
        label += f" — nobody confirmed it for {int((now - since) // 86400)} days"
    h["label"] = label
    h["release_confirm"] = RELEASE_CONFIRM.format(key=h["key"])
    return h


def old_order(t: dict, reported: bool, now: float | None = None, order_days: float | None = None) -> bool:
    """A placed portfolio past its order hold: no position of it was ever reported, nobody is cancelling it, and it was placed longer than `order_hold_days` ago."""
    if reported or t.get("status") == "cancel_requested":
        return False
    now = now or time.time()
    order_days = _rules()[0] if order_days is None else order_days
    return now - float(t.get("committed_at") or t.get("created_at") or now) > order_days * 86400


def holds(b: dict, now: float | None = None) -> tuple[dict, list]:
    """(held {key: hold}, old orders [hold]) for business b."""
    now = now or time.time()
    order_days, stale_days = _rules()
    cond, args = scope(b, "p.business_id")
    pos = db.q(f"SELECT p.id, p.business_id, p.trade_id, p.key, p.status, p.qty, p.source, p.opened_at, p.detail, "
               f"p.last_seen_at, p.updated_at, b.name business_name FROM positions p JOIN businesses b "
               f"ON b.id=p.business_id WHERE {cond} AND p.key!='' AND p.status IN (?,?,?) AND p.gone_at IS NULL "
               "AND p.hold!='released'", (*args, *LIVE))
    out: dict[str, dict] = {}
    if pos:
        scond, sargs = scope(b)
        checked = {(r["business_id"], r["name"]): r["last_checked_at"]
                   for r in db.q(f"SELECT business_id, name, last_checked_at FROM position_sources WHERE {scond}",
                                 sargs)}
        for p in sorted(pos, key=lambda r: (r["business_id"] != b["id"], _since(r), r["id"])):
            if str(p["key"]) not in out:
                out[str(p["key"])] = _position_hold(b, p, checked, now, stale_days)
    tcond, targs = scope(b, "t.business_id")
    trades = db.q(f"SELECT t.id, t.business_id, t.status, t.lines, t.meta, t.committed_at, t.created_at, "
                  f"t.monitor_mode, b.name business_name FROM trades t JOIN businesses b ON b.id=t.business_id "
                  f"WHERE {tcond} AND t.status IN (?,?,?) ORDER BY t.id DESC", (*targs, *LIVE_TRADES))
    old: list[dict] = []
    if not trades:
        return out, old
    marks = ",".join("?" for _ in trades)
    tids = tuple(t["id"] for t in trades)
    done = {(r["trade_id"], str(r["key"])) for r in db.q(
        f"SELECT trade_id, key FROM positions WHERE trade_id IN ({marks}) AND key!='' AND (status IN (?,?,?) "
        "OR gone_at IS NOT NULL OR hold='released')", (*tids, *DONE))}
    reported = {r["trade_id"]: "keyless" if r["keyless"] else "lines" for r in db.q(
        f"SELECT trade_id, MAX(key='') keyless FROM positions WHERE trade_id IN ({marks}) GROUP BY trade_id", tids)}
    if "keyless" in reported.values():
        for r in db.q(f"SELECT trade_id, detail FROM positions WHERE trade_id IN ({marks}) AND key='' AND "
                      "(status IN (?,?,?) OR gone_at IS NOT NULL)", (*tids, *DONE)):
            done |= {(r["trade_id"], k) for k in order_keys(r)}
    for t in trades:
        meta = _meta(t)
        released = {str(k) for k in meta.get("released_keys") or []}
        placed = {str(k) for k in meta["placed_keys"]} if isinstance(meta.get("placed_keys"), list) else None
        pq = meta["placed_qty"] if isinstance(meta.get("placed_qty"), dict) else {}
        since = float(t["committed_at"] or t["created_at"] or now)
        is_old = old_order(t, t["id"] in reported, now, order_days)
        unconfirmed = now - since > stale_days * 86400 and (t.get("monitor_mode") or "") in ("manual", "asking")
        seen: set[str] = set()
        for ln in _lines(t):
            k = str(ln.get("key") if ln.get("key") is not None else "")
            if not k or k in seen or k in released or (placed is not None and k not in placed) or (t["id"], k) in done:
                continue
            seen.add(k)
            at = {**ln, "qty": pq.get(k, ln.get("qty"))}
            if is_old:
                old.append(_order_hold(b, t, at, since, True, True, now))
            elif k not in out:
                out[k] = _order_hold(b, t, at, since, unconfirmed, False, now, reported.get(t["id"], ""))
    return out, old


def held(b: dict) -> dict:
    """{key: hold} — every item that may not go into a cart of business b right now."""
    return holds(b)[0]


def _units(v: Any) -> float | None:
    """A hold's quantity: a finite number above 0, else None (unknown — the caller holds the whole line)."""
    if v is None or isinstance(v, bool):
        return None
    try:
        f = float(v)
    except (TypeError, ValueError):
        return None
    return f if f == f and f not in (float("inf"), float("-inf")) and f > 0 else None


def _item_ids(p: dict) -> list[str]:
    """The venue item ids a position report named (detail.items / venue_item_ids / venue_item_id)."""
    d = _detail(p)
    out = [str(i.get("venue_item_id")) for i in d.get("items") or [] if isinstance(i, dict)
           and i.get("venue_item_id") not in (None, "")] if isinstance(d.get("items"), list) else []
    if not out and isinstance(d.get(ITEM_IDS_DETAIL), list):
        out = [str(i) for i in d[ITEM_IDS_DETAIL] if i not in (None, "") and not isinstance(i, bool)]
    if not out and d.get("venue_item_id") not in (None, ""):
        out = [str(d["venue_item_id"])]
    return list(dict.fromkeys(out))[:ITEM_IDS_MAX]


def all_holds(b: dict, now: float | None = None, *, exclude_trade: int | None = None) -> list[dict]:
    """EVERY hold of business b's scope, each with its `units` — what held_net.py counts a proposal against."""
    now = now or time.time()
    order_days, stale_days = _rules()
    cond, args = scope(b, "p.business_id")
    pos = db.q(f"SELECT p.id, p.business_id, p.trade_id, p.key, p.status, p.qty, p.source, p.opened_at, p.detail, "
               f"p.last_seen_at, p.updated_at, b.name business_name FROM positions p JOIN businesses b "
               f"ON b.id=p.business_id WHERE {cond} AND p.key!='' AND p.status IN (?,?,?) AND p.gone_at IS NULL "
               "AND p.hold!='released'", (*args, *LIVE))
    out: list[dict] = []
    live_q: dict[tuple, float | None] = {}
    if pos:
        scond, sargs = scope(b)
        checked = {(r["business_id"], r["name"]): r["last_checked_at"]
                   for r in db.q(f"SELECT business_id, name, last_checked_at FROM position_sources WHERE {scond}",
                                 sargs)}
        from . import position_accounting as pa
        once: set[tuple] = set()
        for p in sorted(pos, key=lambda r: (r["business_id"] != b["id"], _since(r), r["id"])):
            if exclude_trade is not None and p.get("trade_id") == exclude_trade:
                continue
            same = (p.get("source") or "", pa.account_id(p), pa.reported_id(p), str(p["key"]))
            if same in once:
                continue
            once.add(same)
            h = _position_hold(b, p, checked, now, stale_days)
            h.update(units=_units(p.get("qty")), item_ids=_item_ids(p))
            out.append(h)
            if p.get("trade_id") not in (None, ""):
                tk = (p["trade_id"], str(p["key"]))
                was = live_q.get(tk, 0.0)
                live_q[tk] = None if was is None or h["units"] is None else was + h["units"]
    tcond, targs = scope(b, "t.business_id")
    trades = [t for t in db.q(f"SELECT t.id, t.business_id, t.status, t.lines, t.meta, t.committed_at, t.created_at, "
                              f"t.monitor_mode, b.name business_name FROM trades t JOIN businesses b ON "
                              f"b.id=t.business_id WHERE {tcond} AND t.status IN (?,?,?) ORDER BY t.id DESC",
                              (*targs, *LIVE_TRADES)) if t["id"] != exclude_trade]
    if not trades:
        return out
    marks = ",".join("?" for _ in trades)
    tids = tuple(t["id"] for t in trades)
    done = {(r["trade_id"], str(r["key"])) for r in db.q(
        f"SELECT trade_id, key FROM positions WHERE trade_id IN ({marks}) AND key!='' AND (status IN (?,?,?) "
        "OR gone_at IS NOT NULL OR hold='released')", (*tids, *DONE))}
    reported = {r["trade_id"]: "keyless" if r["keyless"] else "lines" for r in db.q(
        f"SELECT trade_id, MAX(key='') keyless FROM positions WHERE trade_id IN ({marks}) GROUP BY trade_id", tids)}
    if "keyless" in reported.values():
        for r in db.q(f"SELECT trade_id, detail FROM positions WHERE trade_id IN ({marks}) AND key='' AND "
                      "(status IN (?,?,?) OR gone_at IS NOT NULL)", (*tids, *DONE)):
            done |= {(r["trade_id"], k) for k in order_keys(r)}
    sold = _sold_units(tids)
    for t in trades:
        meta = _meta(t)
        released = {str(k) for k in meta.get("released_keys") or []}
        placed = {str(k) for k in meta["placed_keys"]} if isinstance(meta.get("placed_keys"), list) else None
        pq = meta["placed_qty"] if isinstance(meta.get("placed_qty"), dict) else {}
        since = float(t["committed_at"] or t["created_at"] or now)
        if old_order(t, t["id"] in reported, now, order_days):
            continue
        unconfirmed = now - since > stale_days * 86400 and (t.get("monitor_mode") or "") in ("manual", "asking")
        seen: set[str] = set()
        for ln in _lines(t):
            k = str(ln.get("key") if ln.get("key") is not None else "")
            if not k or k in seen or k in released or (placed is not None and k not in placed) or (t["id"], k) in done:
                continue
            seen.add(k)
            at = {**ln, "qty": pq.get(k, ln.get("qty"))}
            q = _units(at["qty"])
            tk = (t["id"], k)
            if tk in live_q:
                if q is None or live_q[tk] is None:
                    continue
                q = q - sold.get(tk, 0.0) - float(live_q[tk])
                if q <= 1e-9:
                    continue
            elif q is not None and sold.get(tk):
                q = q - sold[tk]
                if q <= 1e-9:
                    continue
            h = _order_hold(b, t, at, since, unconfirmed, False, now, reported.get(t["id"], ""))
            h.update(units=q, item_ids=[])
            out.append(h)
    return out


def _sold_units(tids: tuple) -> dict[tuple, float]:
    out: dict[tuple, float] = {}
    if not tids:
        return out
    try:
        marks = ",".join("?" for _ in tids)
        rows = db.q(f"SELECT trade_id, key, trade_keys, sold FROM placed_lines WHERE trade_id IN ({marks}) AND "
                    "withdrawn_at IS NULL", tids)
    except Exception:
        return out
    for r in rows:
        units = 0.0
        for e in db.jload(r.get("sold"), []) or []:
            if isinstance(e, dict) and e.get("kind") != "gone":
                u = _units(e.get("units"))
                units += u or 0.0
        if units <= 0:
            continue
        keys = {str(k) for k in (db.jload(r.get("trade_keys"), []) or [])} or {str(r["key"])}
        for k in keys:
            out[(r["trade_id"], k)] = out.get((r["trade_id"], k), 0.0) + units / len(keys)
    return out


def held_signature(b: dict) -> tuple:
    """Two aggregates that change whenever a hold can change (a report, a release, a portfolio placed or ended): the menu's exclusions are recomputed only when this changes."""
    cond, args = scope(b)
    p = db.q1(f"SELECT COUNT(*) n, MAX(updated_at) m, SUM(hold='released') r FROM positions WHERE {cond}", args)
    t = db.q1(f"SELECT COUNT(*) n, MAX(updated_at) m FROM trades WHERE {cond} AND status IN (?,?,?)",
              (*args, *LIVE_TRADES))
    return (p["n"], p["m"], p["r"] or 0, t["n"], t["m"], cond.startswith("business_id=?"))


def _reason(b: dict, h: dict) -> str:
    """The short why of a hold, for the robot's refusal text."""
    if h["why"] == "position":
        state = "pending" if h.get("status") == "pending" else "open"
        r = f"position {h.get('display_id') or h['position_id']} {state} since {_day(h['since'])}"
        r += f", qty {_num(h['qty'])}" if h.get("qty") is not None else ""
    else:
        r = f"in placed portfolio #{h['trade_id']}, {h.get('seen') or ORDER_SEEN['']}"
    return r + (f", by “{h['business_name']}”" if h["business_id"] != b["id"] else "")


def check_lines(b: dict, lines: list) -> list[str]:
    """One sentence per proposed line whose item is held (trade propose refuses them all at once)."""
    h = held(b)
    out = []
    for i, ln in enumerate(lines or []):
        k = str(ln.get("key")) if isinstance(ln, dict) and ln.get("key") not in (None, "") else ""
        if k and k in h:
            out.append(f"line {i + 1}: “{k}” is held ({_reason(b, h[k])}) — drop it from the proposal AND from the "
                       "market's cart if you already added it; if nothing is left, end with "
                       "`hcb menu no-trade --reason …`")
    return out


def excluded_for(b: dict, keys: Any) -> list[dict]:
    h = held(b)
    out, seen = [], set()
    for k in keys or []:
        k = str(k)
        if k in h and k not in seen:
            seen.add(k)
            out.append(h[k])
            if len(out) >= 200:
                break
    return out


def release(b: dict, key: str, *, who: str, note: str = "") -> dict:
    """The member says an item is no longer held: every position in scope with that key stops holding it and every placed portfolio holding it lists it in `released_keys`."""
    errs = []
    if key is not None and (isinstance(key, bool) or not isinstance(key, (str, int))):
        errs.append("key: the item's key as text")
        key = ""
    if note is not None and not isinstance(note, str):
        errs.append("note: text")
        note = ""
    key, note = str(key if key is not None else "").strip(), str(note or "").strip()
    if not key and not errs:
        errs.append("key: the item to release")
    if len(key) > 500:
        errs.append("key: up to 500 characters")
    if len(note) > 1000:
        errs.append("note: up to 1000 characters")
    if errs:
        raise HTTPException(422, {"errors": errs})
    now = time.time()
    cond, args = scope(b)
    with db._write_lock:
        pos = db.q(f"SELECT id, business_id, detail FROM positions WHERE {cond} AND key=? AND hold!='released' "
                   "AND status IN (?,?,?) AND gone_at IS NULL", (*args, key, *LIVE))
        for p in pos:
            d = {**_detail(p), "released_at": now, "released_by": who, "hold_note": note}
            db.x("UPDATE positions SET hold='released', detail=? WHERE id=?", (db.jdump(d), p["id"]))
        hit = []
        for t in db.q(f"SELECT id, business_id, lines, meta FROM trades WHERE {cond} AND status IN (?,?,?)",
                      (*args, *LIVE_TRADES)):
            if key not in {str(ln.get("key")) for ln in _lines(t)}:
                continue
            meta = _meta(t)
            rk = [str(k) for k in meta.get("released_keys") or []]
            if key in rk:
                continue
            meta["released_keys"] = rk + [key]
            db.x("UPDATE trades SET meta=?, updated_at=? WHERE id=?", (db.jdump(meta), now, t["id"]))
            hit.append(t)
    if not pos and not hit:
        raise HTTPException(409, f"“{key}” is not held — nothing to release")
    what = [f"position {display_id(p)}" for p in pos] + [f"portfolio #{t['id']}" for t in hit]
    events.emit("supervisor", f"{who} released “{key}” ({', '.join(what)}) — it may go into the next cart"
                + (f": {note}" if note else ""), business_id=b["id"])
    try:
        from . import menus
        menus.refresh_exclusions(b, force=True)
    except Exception as e:
        events.emit("error", f"menu exclusions were not refreshed after a release: {e}", business_id=b["id"])
    refresh_files(b)
    for bid in {b["id"]} | {p["business_id"] for p in pos} | {t["business_id"] for t in hit}:
        for panel in ("positions", "menus", "portfolios", "trades"):
            events.state(bid, panel)
    return {"ok": True, "key": key, "positions": [p["id"] for p in pos], "portfolios": [t["id"] for t in hit],
            "text": f"“{key}” released — the robot may put it in the next cart."}



def exclusions(folder: Any, held_keys: set, *, keep: Any = None) -> dict:
    held_s = {str(k) for k in held_keys or ()}
    out = {"rows": None, "keys": None, "excluded_keys": [], "excluded_rows": 0, "at": time.time()}
    path = p34.table_path(folder, "current_menu") if folder else None
    if path is None or path.suffix not in (".parquet", ".csv"):
        return out
    try:
        try:
            return _scan_menu(path, held_s, dict(out), measure=True, keep=keep)
        except Exception:
            pass
        try:
            return _scan_menu(path, held_s, out, measure=False, keep=keep)
        except Exception as e:
            out["error"] = f"current menu unreadable: {str(e)[:200]}"
            return out
    finally:
        heap.trim()


VALUE_COLS = ("qty", "unit_cost", "unit_price", "unit_fee")


def _scan_menu(path: pathlib.Path, held_s: set[str], out: dict, *, measure: bool, keep: Any = None) -> dict:
    found: set[str] = set()
    distinct: KeyTable | None = KeyTable({})
    rows = hit_rows = 0
    acc: list = [None]
    vcols: list[str] = []
    if path.suffix == ".parquet":
        import pyarrow as pa
        import pyarrow.compute as pc
        import pyarrow.parquet as pq
        pf = pq.ParquetFile(path, pre_buffer=False)
        names = pf.schema_arrow.names
        if "key" not in names:
            out["rows"] = pf.metadata.num_rows
            return out
        vcols = [c for c in VALUE_COLS if c in names] if measure else []
        values = pa.array(sorted(held_s), type=pa.string())
        if keep is not None:
            keep.start(vcols)
        for batch in pf.iter_batches(columns=["key", *vcols], batch_size=BATCH):
            col = batch.column(batch.schema.get_field_index("key"))
            if not (pa.types.is_string(col.type) or pa.types.is_large_string(col.type)):
                col = pc.cast(col, pa.string())
            rows += len(col)
            if keep is not None:
                keep.batch(col, {c: batch.column(batch.schema.get_field_index(c)) for c in vcols})
            if held_s:
                hit = pc.filter(col, pc.is_in(col, value_set=values))
                hit_rows += len(hit)
                found.update(v for v in pc.unique(hit).to_pylist() if v is not None)
            if distinct is not None:
                distinct.add_keys(pc.unique(col))
                if len(distinct) > KEYS_MAX:
                    distinct = None
            if vcols:
                _value_batch(acc, col.to_pandas(), {c: batch.column(batch.schema.get_field_index(c)).to_pandas()
                                                    for c in vcols})
    else:
        import pandas as pd
        import pyarrow as pa
        header = pd.read_csv(path, nrows=0).columns
        if "key" not in header:
            return out
        vcols = [c for c in VALUE_COLS if c in header] if measure else []
        if keep is not None:
            keep.start(vcols)
        for chunk in pd.read_csv(path, usecols=["key", *vcols], dtype=str, chunksize=BATCH, na_filter=False):
            s = chunk["key"]
            rows += len(s)
            if keep is not None:
                keep.batch(s, {c: chunk[c] for c in vcols})
            if held_s:
                m = s.isin(held_s)
                hit_rows += int(m.sum())
                found.update(str(v) for v in s[m].unique())
            if distinct is not None:
                distinct.add_keys(pa.array(s.unique(), type=pa.string()))
                if len(distinct) > KEYS_MAX:
                    distinct = None
            if vcols:
                _value_batch(acc, s, {c: chunk[c] for c in vcols})
    out.update(rows=rows, keys=len(distinct) if distinct is not None else None,
               excluded_keys=sorted(found)[:EXCLUDED_MAX], excluded_rows=hit_rows)
    if measure:
        out.update(_value_totals(acc[0].frame() if isinstance(acc[0], KeyTable) else acc[0]))
    return out


def _value_batch(acc: list, keys: Any, cols: dict) -> None:
    """Fold one batch into the per-key table (a KeyTable): per key, its largest qty × unit_cost, qty × unit_price and qty among the rows whose numbers are valid."""
    if acc[0] is False or "qty" not in cols:
        return
    import numpy as np
    import pandas as pd

    def num(c: str, positive: bool) -> pd.Series:
        v = pd.to_numeric(pd.Series(cols[c]).reset_index(drop=True), errors="coerce").astype(float)
        ok = np.isfinite(v) & ((v > 0) if positive else (v >= 0))
        return v.where(ok)
    q = num("qty", True)
    frame = {"key": pd.Series(keys).reset_index(drop=True), "units": q}
    for c, name in (("unit_cost", "value"), ("unit_price", "value_price")):
        if c in cols:
            frame[name] = q * num(c, False)
    df = pd.DataFrame(frame)
    df = df[df["key"].notna() & (df["key"] != "")]
    g = df.groupby("key", sort=False).max()
    if acc[0] is None:
        acc[0] = KeyTable(dict.fromkeys(g.columns, "max"))
    acc[0].add(g)
    if len(acc[0]) > KEYS_MAX:
        acc[0] = False


class KeyTable:

    def __init__(self, how: dict):
        self.how = how
        self.keys: Any = None
        self.cols: dict = {}
        self.head: Any = None

    def __len__(self) -> int:
        return 0 if self.keys is None else len(self.keys)

    def _place(self, ka: Any) -> Any:
        """Each of the distinct keys `ka`'s row (numpy; -1: new) — the new ones added after the others, in order."""
        import numpy as np
        import pyarrow as pa
        import pyarrow.compute as pc
        if self.keys is None or not len(self.keys):
            self.keys = ka
            return np.full(len(ka), -1)
        if ka.type != self.keys.type:
            ka = ka.cast(self.keys.type)
        at = pc.fill_null(pc.index_in(ka, value_set=self.keys), -1).to_numpy(zero_copy_only=False)
        if (at < 0).any():
            self.keys = pa.concat_arrays([self.keys, ka.filter(pa.array(at < 0))])
        return at

    def add_keys(self, ka: Any) -> None:
        import pyarrow as pa
        import pyarrow.compute as pc
        if isinstance(ka, pa.ChunkedArray):
            ka = ka.combine_chunks()
        self._place(ka.filter(pc.fill_null(pc.not_equal(ka, ""), False)))

    def add(self, g: Any) -> None:
        """A batch's group-by (index: key, one row each; the columns of `how`)."""
        import numpy as np
        import pyarrow as pa
        if self.head is None:
            self.head = g.iloc[:0]
            self.cols = {c: g[c].to_numpy()[:0] for c in g.columns}
        at = self._place(pa.array(g.index))
        old, new = at >= 0, at < 0
        for c in self.head.columns:
            v = g[c].to_numpy()
            if old.any():
                s, nv = at[old], v[old]
                cur = self.cols[c][s]
                how = self.how[c]
                self.cols[c][s] = cur + nv if how == "sum" else \
                    np.where(((nv < cur) if how == "min" else (nv > cur)) | np.isnan(cur), nv, cur)
            if new.any():
                self.cols[c] = np.concatenate([self.cols[c], v[new]])

    def frame(self) -> Any:
        """The table as a DataFrame indexed by key (None when nothing was added)."""
        import pandas as pd
        if self.head is None:
            return None
        idx = self.head.index
        keys = pd.Index(pd.array(self.keys, dtype=idx.dtype), dtype=idx.dtype, name=idx.name)
        return pd.DataFrame({c: self.cols[c] for c in self.head.columns}, index=keys)


def _value_totals(table: Any) -> dict:
    """{value, value_price, units} from the per-key table: each a sum over the keys that have one, rounded (money to cents); None when the column is missing, empty or the table was dropped."""
    out: dict[str, Any] = {"value": None, "value_price": None, "units": None}
    if table is None or table is False:
        return out
    for name in out:
        if name in table.columns and table[name].notna().any():
            v = float(table[name].sum())
            out[name] = (int(v) if v == int(v) else round(v, 4)) if name == "units" else round(v, 2)
    return out



def _write(path: pathlib.Path, text: str) -> None:
    """Atomic replace through a temporary file of this thread's own (two reports may rewrite one file at once)."""
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.{os.getpid()}.{threading.get_ident()}.tmp")
    try:
        tmp.write_text(text)
        os.replace(tmp, path)
    finally:
        tmp.unlink(missing_ok=True)


def _cell(v: Any) -> str:
    if isinstance(v, (int, float)) and not isinstance(v, bool):
        return _num(v)
    return "—" if v is None or v == "" else str(v).replace("|", "/").replace("\n", " ")


SCOPE_FILES_MAX = 20
LIVE_ROWS_MD = 300
_files_digest: dict[str, str] = {}


def refresh_files(b: dict) -> None:
    cond, args = scope(b, "id")
    try:
        others = [r["id"] for r in db.q(f"SELECT id FROM businesses WHERE {cond} AND id!=? ORDER BY started DESC, "
                                        f"updated_at DESC LIMIT {SCOPE_FILES_MAX}", (*args, b["id"]))]
    except Exception:
        others = []
    for x in [b, *(db.business(i) for i in others)]:
        if not x:
            continue
        try:
            write_files(x) if x is b else write_files(x, csv_too=False, only_if_changed=True)
        except Exception as e:
            events.emit("error", f"POSITIONS.md was not rewritten: {e}", business_id=x["id"])


def _holds_digest(gated: dict, old: list) -> str:
    return hashlib.sha1(repr((sorted((k, h["why"], h["business_id"], h["label"]) for k, h in gated.items()),
                              [(h["key"], h["label"]) for h in old])).encode()).hexdigest()


def _write_csv(b: dict, path: pathlib.Path) -> None:
    """ledger/positions.csv, streamed from a cursor (never every position, nor their detail, in memory)."""
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.{os.getpid()}.{threading.get_ident()}.tmp")
    cur = db.connect().execute(
        "SELECT p.key, p.trade_id, m.seq menu_seq, p.qty, p.opened_at, p.gone_at, p.source, p.status "
        "FROM positions p LEFT JOIN trades t ON t.id=p.trade_id LEFT JOIN menus m ON m.id=t.menu_id "
        "WHERE p.business_id=? ORDER BY p.updated_at DESC", (b["id"],))
    try:
        with tmp.open("w", newline="") as f:
            w = csv.writer(f)
            w.writerow(["key", "trade_id", "menu_seq", "qty", "opened_at", "gone_at", "source", "status"])
            for r in cur:
                w.writerow([r["key"], "" if r["trade_id"] is None else r["trade_id"],
                            "" if r["menu_seq"] is None else r["menu_seq"], "" if r["qty"] is None else _num(r["qty"]),
                            r["opened_at"] or "", _iso(r["gone_at"]), r["source"], r["status"]])
        os.replace(tmp, path)
    finally:
        cur.close()
        tmp.unlink(missing_ok=True)


def write_files(b: dict, *, csv_too: bool = True, only_if_changed: bool = False) -> None:
    now = time.time()
    gated, old = holds(b, now)
    stored = db.q1("SELECT CASE WHEN json_valid(meta) THEN json_extract(meta, '$.held_count') END n FROM businesses "
                   "WHERE id=?", (b["id"],))
    if stored and stored["n"] != len(gated):
        db.x("UPDATE businesses SET meta=json_set(CASE WHEN json_valid(meta) THEN meta ELSE '{}' END, "
             "'$.held_count', ?) WHERE id=?", (len(gated), b["id"]))
    folder = pathlib.Path(b["folder"])
    if not folder.is_dir():
        return
    digest = _holds_digest(gated, old)
    if only_if_changed and _files_digest.get(b["id"]) == digest and (folder / "POSITIONS.md").exists():
        return
    srcs = db.q("SELECT * FROM position_sources WHERE business_id=? ORDER BY name", (b["id"],))
    n_live = db.q1("SELECT COUNT(*) n FROM positions WHERE business_id=? AND status IN (?,?,?) AND gone_at IS NULL",
                   (b["id"], *LIVE))["n"]
    live = db.q("SELECT id, key, trade_id, qty, opened_at, status, cost_basis, pnl_so_far, settles_at, last_seen_at, "
                "detail, hold, source FROM positions WHERE business_id=? AND status IN (?,?,?) AND gone_at IS NULL "
                f"ORDER BY updated_at DESC LIMIT {LIVE_ROWS_MD}", (b["id"], *LIVE)) if n_live else []
    if csv_too:
        _write_csv(b, folder / "ledger" / "positions.csv")
        try:
            from . import own_lines
            own_lines.write_csv(b, folder / "ledger" / own_lines.CSV_NAME)
        except Exception as e:
            events.emit("error", f"ledger/placed_lines.csv was not written: {e}", business_id=b["id"])
    md = ["# Positions and held items", "",
          "<!-- written by the app (ledger.write_files) — do not edit; report positions with `hcb position upsert` -->",
          f"As of {time.strftime('%Y-%m-%d %H:%M UTC', time.gmtime(now))}.", "",
          "## The gate", "",
          "An item listed under **Held items** is HELD: never order it again. Propose P34's quantities — `hcb trade "
          "propose` resolves each line to the line it is on (its key, or the grouping's line), counts the units "
          "every open position and placed portfolio of that line holds, and stores only the rest (its expected "
          "profit scaled in proportion; a line with nothing left is left out as already held). Build the market's "
          "cart for the STORED quantities: propose first, then `hcb trade cart`. If nothing is left, end with `hcb "
          "menu no-trade --reason …`. A hold ends when the position is reported "
          "settled/cancelled/closed, when two complete snapshots of its source (20+ minutes apart) no longer list "
          "it, or when the member releases it. A placed portfolio holds its items until its positions are "
          "reported — so report every position WITH its `key` and `trade_id`.", "",
          "## Where positions live (sources)", ""]
    if srcs:
        md += ["| name | kind | location | last checked | open | about |", "|---|---|---|---|---|---|"]
        md += [f"| {s['name']} | {s['kind']} | {_cell(s['location'])} | {_ago(s['last_checked_at'], now)} | "
               f"{_cell(s['open_count'])} | {_cell((s['about'] or '')[:200])} |" for s in srcs]
    else:
        md.append("No sources yet — register one: `hcb position source add --name market_api --kind api "
                  "--location <url or file> --about '<what it lists>'`.")
    md += ["", f"## Held items ({len(gated)})", ""]
    md += [f"- `{k}` — {h['label']}" for k, h in list(gated.items())[:300]] or ["Nothing is held."]
    if len(gated) > 300:
        md.append(f"- … and {len(gated) - 300} more (`hcb context` lists them)")
    if old:
        md += ["", f"## Old orders — still held? ({len(old)}, NOT gated)", "",
               "Placed longer ago than the order-hold window and never reported: check them at the market and report "
               "their positions (or say so in your summary).", ""]
        md += [f"- `{h['key']}` — {h['label']}" for h in old[:100]]
    md += ["", f"## Open positions of this business ({n_live})", ""]
    if live:
        md += ["| id | key | status | qty | cost basis | P&L so far | source | portfolio | opened | settles | last seen |",
               "|---|---|---|---|---|---|---|---|---|---|---|"]
        for r in live:
            d = _detail(r)
            st = r["status"] + (" (missing from the last snapshot)" if d.get("missing_since") else "") + \
                (" (released)" if r["hold"] == "released" else "")
            md.append(f"| {d.get('market_id') or r['id']} | {_cell(r['key'])} | {st} | {_cell(r['qty'])} | "
                      f"{_cell(r['cost_basis'])} | {_cell(r['pnl_so_far'])} | {r['source']} | "
                      f"{'#' + str(r['trade_id']) if r['trade_id'] is not None else '—'} | {_cell(r['opened_at'])} | "
                      f"{_cell(r['settles_at'])} | {_ago(r['last_seen_at'], now)} |")
    else:
        md.append("None.")
    if n_live > len(live):
        md.append(f"- … and {n_live - len(live)} more (`hcb position list`)")
    md += ["", "## Report positions", "",
           "`hcb position upsert --source <name> --json '[{\"id\": \"<market id>\", \"key\": \"<menu key>\", "
           "\"trade_id\": 7, \"status\": \"open\", \"qty\": 3}]'` — add `--complete` when the payload is the "
           "source's FULL list (positions it no longer lists are then closed after a second complete snapshot). "
           "`ledger/positions.csv` keeps every position with its key, portfolio and menu (for a future P34 replay; "
           "never submit it).", ""]
    _write(folder / "POSITIONS.md", "\n".join(md))
    _files_digest[b["id"]] = digest



def status_label(p: dict) -> str:
    if p.get("gone_at"):
        return f"closed — gone from {p.get('source') or 'its source'}'s report"
    word = POS_WORDS.get(p["status"], p["status"])
    if p["status"] in LIVE and _detail(p).get("missing_since"):
        word += " — missing from the last report"
    return word


def position_item(p: dict, held_map: dict | None = None, now: float | None = None) -> dict:
    """One position as the member reads it (the Positions tab and a portfolio's own positions)."""
    h = (held_map or {}).get(str(p.get("key") or "")) if p.get("key") else None
    live = p["status"] in LIVE and not p.get("gone_at") and p.get("hold") != "released"
    is_held = bool(h and live and h["why"] == "position")
    if p.get("hold") == "released":
        hold_label = f"Released {_ago(_detail(p).get('released_at'), now)} — no longer keeps its item out of carts"
    elif is_held:
        hold_label = h["label"] if h["position_id"] == p["id"] else f"Its item is held — {h['label']}"
    elif live and not p.get("key"):
        hold_label = "No item key reported — it holds nothing"
    else:
        hold_label = ""
    return {"id": p["id"], "market_id": display_id(p), "business_id": p["business_id"],
            "business_name": p.get("business_name") or "", "key": p.get("key") or "", "status": p["status"],
            "status_label": status_label(p), "qty": p.get("qty"), "cost_basis": p.get("cost_basis"),
            "pnl_so_far": p.get("pnl_so_far"), "realized_pnl": p.get("realized_pnl"), "source": p.get("source") or "",
            "trade_id": p.get("trade_id"),
            "portfolio_label": f"Portfolio #{p['trade_id']}" if p.get("trade_id") is not None else "",
            "opened_at": p.get("opened_at"), "settles_at": p.get("settles_at"), "last_seen_at": p.get("last_seen_at"),
            "last_seen_label": _ago(p.get("last_seen_at") or p.get("updated_at"), now), "gone_at": p.get("gone_at"),
            "held": is_held, "hold_label": hold_label}


def _source_item(s: dict, stale_days: float, now: float) -> dict:
    return {"name": s["name"], "kind": s["kind"], "location": s["location"], "about": s["about"],
            "business_id": s["business_id"], "last_checked_at": s["last_checked_at"],
            "last_checked_label": (("you reported " if s["kind"] == "manual" else "") + _ago(s["last_checked_at"], now))
            if s["last_checked_at"] else "never checked",
            "last_complete_at": s["last_complete_at"], "open_count": s["open_count"],
            "unconfirmed": bool(not s["last_checked_at"] or now - float(s["last_checked_at"]) > stale_days * 86400)}


def delete_refusal(b: dict) -> str | None:
    if (db.get_setting("holds_scope", "market") or "market") == "business":
        return None
    sibs = db.q("SELECT name FROM businesses WHERE market_id=? AND id!=? AND status!='archived' ORDER BY "
                "(family_id!='' AND family_id=?) DESC, started DESC, updated_at DESC",
                (b["market_id"], b["id"], b.get("family_id") or b["id"]))
    if not sibs:
        return None
    n_pos = db.q1("SELECT COUNT(*) n FROM positions WHERE business_id=? AND key!='' AND status IN (?,?,?) AND "
                  "gone_at IS NULL AND hold!='released'", (b["id"], *LIVE))["n"]
    n_tr = db.q1("SELECT COUNT(*) n FROM trades WHERE business_id=? AND status IN (?,?,?)",
                 (b["id"], *LIVE_TRADES))["n"]
    if not n_pos and not n_tr:
        return None
    what = " and ".join(([f"{n_pos} open position{'s' if n_pos != 1 else ''}"] if n_pos else [])
                        + ([f"{n_tr} placed portfolio{'s' if n_tr != 1 else ''}"] if n_tr else []))
    names = ", ".join(f"“{x['name']}”" for x in sibs[:2]) + (f" and {len(sibs) - 2} more" if len(sibs) > 2 else "")
    return (f"“{b['name']}” still holds items on the market account it shares with {names}: {what}. They keep "
            "those items out of the other businesses' carts — deleted, the others could buy them again. Close, "
            "cancel or release them first (its Portfolios and Positions tabs).")


def recheck_refusal(b: dict) -> str | None:
    """Why the robot cannot re-check the positions now (None = it can)."""
    ok, why = safety.allow("run", b)
    if not ok:
        return f"Robots cannot run now: {why}"
    from . import orchestrator
    if any(r["role"] == "positions" for r in orchestrator.active_runs(b["id"], ("subtask", "publish"))):
        return "A robot is already re-checking the positions"
    return None


def _groups() -> list[dict]:
    """One business per holds scope that has positions or placed portfolios (the install-wide view)."""
    ids = {r["business_id"] for r in db.q("SELECT DISTINCT business_id FROM positions")} | \
        {r["business_id"] for r in db.q("SELECT DISTINCT business_id FROM trades WHERE status IN (?,?,?)", LIVE_TRADES)}
    by_market = (db.get_setting("holds_scope", "market") or "market") != "business"
    out, seen = [], set()
    for bid in sorted(ids):
        b = db.business(bid)
        if not b:
            continue
        k = b["market_id"] if by_market else bid
        if k not in seen:
            seen.add(k)
            out.append(b)
    return out


def view(bid: str | None = None) -> dict:
    """The Positions tab of one business, or the install-wide Positions page (bid None)."""
    now = time.time()
    _, stale_days = _rules()
    b = _biz(bid) if bid else None
    from . import position_accounting as pa
    rows = pa.for_business(bid) if bid else pa.snapshot()
    tot = pa.totals(rows)
    rows.sort(key=lambda p: (0 if p["status"] in LIVE and not p.get("gone_at") else 1,
                             -float(p.get("updated_at") or 0), str(p["id"])))
    if b:
        gated, old = holds(b, now)
        hold_list = list(gated.values())
        srcs = db.q("SELECT * FROM position_sources WHERE business_id=? ORDER BY name", (bid,))
    else:
        hold_list, old = [], []
        for g in _groups():
            gh, go = holds(g, now)
            hold_list += list(gh.values())
            old += go
        gated = {}
        for h in hold_list:
            gated.setdefault(h["key"], h)
        srcs = db.q("SELECT * FROM position_sources ORDER BY business_id, name")
    positions = [position_item(p, gated, now) for p in rows[:1000]]
    n_open, pnl, n = int(tot["open"] or 0), float(tot["pnl"] or 0), int(tot["n"] or 0)
    unconfirmed = [h for h in hold_list if h["unconfirmed"]]
    sources = [_source_item(s, stale_days, now) for s in srcs]
    has = bool(n or hold_list or old)
    label = f"{n_open} open · {len(hold_list)} held" if has else EMPTY["label"]
    bits = []
    if sources:
        bits.append(f"From {len(sources)} source{'s' if len(sources) != 1 else ''}")
    if n:
        bits.append(f"P&L so far {money(pnl)}")
    if unconfirmed:
        bits.append(f"{len(unconfirmed)} held item{'s' if len(unconfirmed) != 1 else ''} nobody confirmed lately")
    if old:
        bits.append(f"{len(old)} old order{'s' if len(old) != 1 else ''} — still held?")
    text = " · ".join(bits) + ("." if bits else "")
    if hold_list:
        text += " Held items stay out of new carts until a monitor reports them gone or you release them."
    if not has:
        text = EMPTY["text"]
    actions = []
    if b:
        actions.append({"op": "recheck", "label": "Ask the robot to re-check every source",
                        "tip": "A robot reads every place where positions live and reports them; nothing is bought or "
                               "sold.", "refusal": recheck_refusal(b)})
    from . import shadow
    return {"business_id": bid, "positions": positions, "sources": sources, "holds": hold_list, "old_orders": old,
            "unconfirmed": unconfirmed, "totals": {"open": n_open, "pnl": pnl, "held_keys": len(hold_list)},
            "label": label, "text": text.strip(), "empty": None if has else dict(EMPTY), "actions": actions,
            "unplaced": shadow.positions_view(bid)}


def _setting(raw: Any, key: str) -> float:
    """A cleanup setting from its raw settings-table value, clamped like cleanup.setting (no query of its own)."""
    from . import cleanup
    default, lo, hi, _ = cleanup.SETTINGS[key]
    try:
        v = float(db.jload(raw, default)) if raw is not None else float(default)
    except (TypeError, ValueError):
        v = float(default)
    return min(max(v, lo), hi) if v == v else float(default)


def lane(b: dict) -> dict:
    """The Positions lane: distinct attributed positions, source health and conservative account holds."""
    lane_ = {"id": "positions", "title": "Positions", "tab": "positions", "state": "idle", "label": "", "text": "",
             "numbers": []}
    p = db.q1("SELECT COUNT(*) n, SUM(status IN ('open','pending','stale') AND gone_at IS NULL) open, "
              "SUM(status IN ('open','pending','stale') AND gone_at IS NULL AND detail LIKE '%missing_since%') missing, "
              "(SELECT COUNT(*) FROM position_sources WHERE business_id=?) sources, "
              "(SELECT MIN(COALESCE(last_checked_at, 0)) FROM position_sources WHERE business_id=? "
              "AND kind!='manual') oldest, "
              "(SELECT value FROM settings WHERE key='holds_scope') scope, "
              "(SELECT value FROM settings WHERE key='stale_position_days') stale "
              "FROM positions WHERE business_id=?", (b["id"],) * 3)
    if (db.jload(p["scope"], "market") or "market") == "business":
        cond, args = "business_id=?", (b["id"],)
    else:
        cond, args = "business_id IN (SELECT id FROM businesses WHERE market_id=?)", (b["market_id"],)
    n_held = db.q1(f"SELECT COUNT(DISTINCT key) n FROM positions WHERE {cond} AND key!='' AND status IN (?,?,?) "
                   "AND gone_at IS NULL AND hold!='released'", (*args, *LIVE))["n"]
    held_n = max(int(n_held or 0), int((b.get("meta") or {}).get("held_count") or 0))
    from . import position_accounting as pa
    own = [r for r in pa.for_business(b["id"]) if r["business_id"] == b["id"]]
    counts = pa.totals(own)
    n, n_open = counts["n"], counts["open"]
    missing = sum(r["status"] in LIVE and not r.get("gone_at") and bool(pa.detail(r).get("missing_since")) for r in own)
    n_src = int(p["sources"] or 0)
    if not n and not held_n:
        from . import menus
        if not menus.operating(b):
            return {**lane_, "state": "off", "label": "starts after setup", "text": EMPTY["text"]}
        return {**lane_, "label": "No positions yet", "text": EMPTY["text"]}
    stale = p["oldest"] is not None and \
        time.time() - float(p["oldest"]) > _setting(p["stale"], "stale_position_days") * 86400
    lane_["label"] = f"{n_open} open · {held_n} held"
    lane_["numbers"] = [{"label": "open", "value": str(n_open)}, {"label": "held", "value": str(held_n)},
                        {"label": "sources", "value": str(n_src)}]
    if missing:
        lane_.update(state="attention", text=f"{missing} missing from the last report — closed if the next one "
                                              "misses them too")
    elif stale:
        lane_.update(state="attention", text="A source was not checked lately — ask the robot to re-check")
    else:
        lane_.update(state="ok" if n_open else "idle",
                     text="Held items stay out of new carts" if held_n else "Nothing held")
    return lane_



@router.get("/api/businesses/{bid}/positions")
def get_positions(bid: str):
    _biz(bid)
    return view(bid)


@router.get("/api/positions")
def get_all_positions():
    return view(None)


@router.post("/api/businesses/{bid}/holds/release")
def post_release(bid: str, request: Request, body: dict = Body(default={})):
    b = _biz(bid)
    body = body if isinstance(body, dict) else {}
    return release(b, body.get("key"), who=caller.label(request), note=body.get("note") or "")


RECHECK_PROMPT = """The member asked you to re-check every position of this business. POSITIONS.md lists the places
where positions live (sources), the open positions and the held items.

{sources}
{unconfirmed}
1. For each source: read its FULL current list of positions/orders and report it with
   `hcb position upsert --source <name> --complete --json '[…]'` — every position WITH its `key` (the menu key) and
   `trade_id` (the portfolio number). Positions it no longer lists are closed after a second complete snapshot.
   {login}
2. A source you cannot read now: say so in your summary — never invent or guess positions.
3. A new place where positions live: `hcb position source add --name … --kind app|file|table|api|page --location …`.
4. Never place, pay or cancel anything."""


@router.post("/api/businesses/{bid}/positions/recheck")
def post_recheck(bid: str):
    b = _biz(bid)
    refusal = recheck_refusal(b)
    if refusal:
        raise HTTPException(409, refusal)
    from . import orchestrator, prompts
    srcs = db.q("SELECT name, kind, location, last_checked_at FROM position_sources WHERE business_id=? ORDER BY name",
                (bid,))
    gated, old = holds(b)
    unc = [h for h in gated.values() if h["unconfirmed"]] + old
    text = RECHECK_PROMPT.format(
        sources=("Sources: " + "; ".join(f"{s['name']} ({s['kind']}{', ' + s['location'] if s['location'] else ''}, "
                                         f"checked {_ago(s['last_checked_at'])})" for s in srcs[:30]) + ".")
        if srcs else "No source is registered yet — find where this market shows your positions and register it.",
        unconfirmed=("Held items nobody confirmed lately — check each one at the market:\n"
                     + "\n".join(f"- `{h['key']}`: {h['label']}" for h in unc[:30]) + "\n") if unc else "",
        login=prompts.POSITIONS_LOGIN)
    rid = orchestrator.queue_subtask(b, "positions", "Re-check positions", prompts.action_prompt(text, None))
    if not rid:
        raise HTTPException(409, "A robot is already re-checking the positions")
    events.emit("supervisor", "the member asked a robot to re-check every position source", business_id=bid)
    return {"ok": True, "run_id": rid}



def _cmd_position_source_add(ctx: dict, body: dict) -> dict:
    from .agent_api import Bad, _b, _emit
    b = _b(ctx)
    try:
        row = add_source(b, name=body.get("name"), kind=body.get("kind"), location=body.get("location") or "",
                         about=body.get("about") or "")
    except HTTPException as e:
        raise Bad(e.detail["errors"]) from None
    if row["stored"] != "unchanged":
        _emit(ctx, "tool", f"position source {row['stored']}: {row['name']} ({row['kind']})")
    return {"ok": True, "stored": row["stored"],
            "source": {k: row[k] for k in ("name", "kind", "location", "about", "last_checked_at", "open_count")}}


def register_agent_commands() -> None:
    """The robots' `hcb …` commands of this module."""
    from .agent_api import handler
    handler("position_source_add")(_cmd_position_source_add)
