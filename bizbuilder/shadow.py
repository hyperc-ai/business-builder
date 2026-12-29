from __future__ import annotations

import calendar
import collections
import datetime as dt
import hashlib
import ipaddress
import math
import os
import pathlib
import re
import secrets
import socket
import threading
import time
import traceback
import urllib.parse
from typing import Any, Callable

from fastapi import APIRouter, Body, HTTPException, Request

from . import (account, caller, codex_runner, config, db, events, flags, history, ledger, markets, orchestrator,
               portfolio_confidence, safety, scheduler_scripts, secretscan, vault, workflow_schema)

router = APIRouter()

db.register_schema("""
CREATE TABLE IF NOT EXISTS shadow_business (
  business_id TEXT PRIMARY KEY,
  per_day INTEGER NOT NULL DEFAULT 1,
  per_day_by TEXT NOT NULL DEFAULT '', per_day_at REAL,
  picked_through TEXT,
  engine TEXT NOT NULL DEFAULT '',
  engine_at REAL,
  base_url TEXT NOT NULL DEFAULT '',
  base_how TEXT NOT NULL DEFAULT '',
  base_verified_at REAL, probe_at REAL, probe_error TEXT NOT NULL DEFAULT '',
  probe_tries INTEGER NOT NULL DEFAULT 0,
  net_errors INTEGER NOT NULL DEFAULT 0, net_error TEXT NOT NULL DEFAULT '', net_error_since REAL,
  monitor_id INTEGER,
  script_seen_at REAL,
  script_failures INTEGER NOT NULL DEFAULT 0,
  script_error TEXT NOT NULL DEFAULT '',
  last_due_at REAL, last_due_ids TEXT NOT NULL DEFAULT '[]',
  last_report_at REAL, last_report_errors TEXT NOT NULL DEFAULT '[]',
  robot_run_id TEXT, robot_kind TEXT NOT NULL DEFAULT '', robot_at REAL,
  robot_judged INTEGER NOT NULL DEFAULT 1, robot_attempts INTEGER NOT NULL DEFAULT 0,
  robot_held TEXT NOT NULL DEFAULT '',
  updated_at REAL NOT NULL);

CREATE TABLE IF NOT EXISTS shadow_tracks (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  business_id TEXT NOT NULL, trade_id INTEGER NOT NULL,
  variant TEXT NOT NULL DEFAULT 'main',
  origin TEXT NOT NULL,
  picked_by TEXT NOT NULL DEFAULT '',
  day TEXT NOT NULL DEFAULT '',
  ended_at REAL,
  status TEXT NOT NULL DEFAULT 'waiting',
  engine TEXT NOT NULL DEFAULT '',
  predicted REAL, capital REAL, n_lines INTEGER NOT NULL DEFAULT 0,
  predicted_by TEXT NOT NULL DEFAULT 'p34',
  value REAL, low REAL, high REAL, predicted_known REAL,
  n_known INTEGER NOT NULL DEFAULT 0,
  n_part INTEGER NOT NULL DEFAULT 0,
  n_unknowable INTEGER NOT NULL DEFAULT 0, n_waiting INTEGER NOT NULL DEFAULT 0,
  knowable_at REAL,
  totals TEXT NOT NULL DEFAULT '{}',
  detail TEXT NOT NULL DEFAULT '{}',
  changed_at REAL,
  stopped_at REAL, stopped_by TEXT NOT NULL DEFAULT '',
  created_at REAL NOT NULL, updated_at REAL NOT NULL,
  UNIQUE(trade_id, variant));
CREATE INDEX IF NOT EXISTS shadow_tracks_business ON shadow_tracks(business_id, status);
CREATE INDEX IF NOT EXISTS shadow_tracks_changed ON shadow_tracks(business_id, changed_at);
CREATE INDEX IF NOT EXISTS shadow_tracks_trade ON shadow_tracks(trade_id);

CREATE TABLE IF NOT EXISTS shadow_lines (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  track_id INTEGER NOT NULL, business_id TEXT NOT NULL,
  key TEXT NOT NULL, qty REAL NOT NULL,
  qty_full REAL,
  title TEXT NOT NULL DEFAULT '', url TEXT NOT NULL DEFAULT '',
  unit_cost REAL, unit_price REAL, predicted REAL,
  predicted_basis TEXT NOT NULL DEFAULT 'p34',
  n INTEGER NOT NULL DEFAULT 1,
  UNIQUE(track_id, key));
CREATE INDEX IF NOT EXISTS shadow_lines_deal ON shadow_lines(business_id, key, qty);

CREATE TABLE IF NOT EXISTS shadow_estimates (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  business_id TEXT NOT NULL, key TEXT NOT NULL, qty REAL NOT NULL,
  status TEXT NOT NULL DEFAULT 'waiting',
  basis TEXT NOT NULL DEFAULT '',
  engine TEXT NOT NULL DEFAULT '',
  why TEXT NOT NULL DEFAULT '',
  value REAL, low REAL, high REAL,
  known_qty REAL, known_value REAL,
  knowable_at REAL, next_check_at REAL,
  caveats TEXT NOT NULL DEFAULT '[]', source TEXT NOT NULL DEFAULT '', note TEXT NOT NULL DEFAULT '',
  detail TEXT NOT NULL DEFAULT '{}',
  misses INTEGER NOT NULL DEFAULT 0,
  checked_at REAL, final_at REAL, created_at REAL NOT NULL, updated_at REAL NOT NULL,
  UNIQUE(business_id, key, qty));
CREATE INDEX IF NOT EXISTS shadow_estimates_due ON shadow_estimates(business_id, status, next_check_at);
""")
db.ensure_column("shadow_business", "login_names", "TEXT NOT NULL DEFAULT '[]'")
db.ensure_column("shadow_business", "pass_at", "REAL")
db.ensure_column("shadow_business", "pass_since", "REAL")
db.ensure_column("shadow_estimates", "pending_since", "REAL")
db.ensure_column("shadow_business", "coverage_repair_at", "REAL")

TABLES = ("shadow_business", "shadow_tracks", "shadow_lines", "shadow_estimates")
workflow_schema.BUSINESS_TABLES = (*workflow_schema.BUSINESS_TABLES,
                                   *(t for t in TABLES if t not in workflow_schema.BUSINESS_TABLES))

PER_DAY_DEFAULT, PER_DAY_MAX = 1, 5
GRACE_S = 600
BACKFILL_DAYS = 7
ACTIVE_MAX = 50
PASS_EVERY_S = 300
PASS_GAP_S = 1800
FIRST_PASS_S = 600
ENGINE_EVERY_S = 600
HTTP_PER_PASS = 20
QUEUE_MAX_S = 12 * 3600
KNOWABLE_MAX_DAYS = 45
ESTIMATOR_COST = (0.10, 0.50)
LIST_MAX, TAB_MAX, LINES_MAX, DUE_MAX, REPORT_MAX = 100, 20, 300, 500, 500
ROLE = "estimator"
MONITOR = "estimate_unplaced"
MONITOR_KIND = "estimate"
SCRIPT_PATH = "monitors/estimate_unplaced.py"
SCRIPT_ID = f"monitors:{MONITOR}"
EVERY_MIN, EVERY_MAX, EVERY_DEFAULT = 360, 10080, 360
NET_FAIL_S = 48 * 3600
STUCK_RECORD_S, STUCK_SCRIPT_S = 6 * 3600, 48 * 3600
NO_FIGURE_S = 72 * 3600
PULL_AFTER_S, PULL_GAP_S = 120, 1800

T5_KEY = re.compile(r"^(m15|m45|h2|h10)-(\d+)-(\d+)$")
PROFILES = {config.T5MARKET_URL: {"fee": 2.5, "holding": 0.5, "horizon": 8, "as_of": "2026-09-03",
                                  "source": "t5market-reference.md, Settlement and economics"}}
SURCHARGE_MAX = 0.55

LOCAL_ENGINE = "local"
MOCK_ENGINE = "p34-mock"
PREDICTED_BY = {"p34": "p34", "pro_rata": "p34", "none": "robot", "local": "local"}
UNPLACED = ("expired", "cancelled", "reverted")
READY = ("proposed", "cart_ready")
PLACED = ("committed", "open", "cancel_requested", "settled", "closed")
LIVE_TRACK_SQL = "status NOT IN ('stopped','placed')"
PLACED_TRADE_SQL = ("(t.status IN ('committed','open','cancel_requested','settled','closed') OR (t.status='cancelled' "
                    "AND t.committed_at IS NOT NULL))")
ONE_TRACK_SQL = (f"s.{LIVE_TRACK_SQL} AND (s.variant='main' OR NOT EXISTS (SELECT 1 FROM shadow_tracks m WHERE "
                 f"m.trade_id=s.trade_id AND m.variant='main' AND m.{LIVE_TRACK_SQL})) AND NOT (s.variant!='main' AND "
                 f"EXISTS (SELECT 1 FROM trades t WHERE t.id=s.trade_id AND {PLACED_TRADE_SQL}))")
ACTIVE = ("waiting", "partial", "failed")
OPEN_EST = ("waiting", "interim", "error")

_STARTED = time.time()


def _bg_start() -> dict[str, Any]:
    return {"running": False, "last": 0.0, "not_before": _STARTED + FIRST_PASS_S}


_bg_lock = threading.Lock()
_bg: dict[str, Any] = _bg_start()
_errors: dict[str, float] = {}



def _f(v: Any) -> float | None:
    """A finite number, or None (bool is not a number)."""
    if isinstance(v, bool) or v is None:
        return None
    try:
        x = float(v)
    except (TypeError, ValueError):
        return None
    return x if math.isfinite(x) else None


def _utc(ts: Any) -> str:
    x = _f(ts)
    return time.strftime("%Y-%m-%d %H:%M UTC", time.gmtime(x)) if x is not None else "—"


def utc_day(ts: float) -> str:
    return time.strftime("%Y-%m-%d", time.gmtime(float(ts)))


def day_start(day: str) -> float:
    return float(calendar.timegm(time.strptime(day, "%Y-%m-%d")))


def _day_add(day: str, n: int) -> str:
    return (dt.date.fromisoformat(day) + dt.timedelta(days=n)).isoformat()


def _host(base: str) -> str:
    return urllib.parse.urlsplit(base).hostname or base


def _money(v: Any) -> str:
    s = ledger.money(v)
    return "−" + s[1:] if s.startswith("-") else s


def _n(n: int, one: str, many: str | None = None) -> str:
    return f"{n} {one if n == 1 else (many or one + 's')}"


def _masker() -> Callable[[Any, int], str]:
    vals: list[str] | None = None

    def mask(text: Any, n: int = 300) -> str:
        nonlocal vals
        s = str(text or "").strip()
        if not s:
            return ""
        if vals is None:
            vals = secretscan.own_values()
        s = secretscan.mask(s, values=vals)
        return s if len(s) <= n else s[:n - 1].rstrip() + "…"
    return mask


def _stamp(now: float) -> float:
    """The time a change is written — never earlier than the write itself, nor than the caller's clock."""
    return max(float(now), time.time())


def _jl(v: Any, default: Any) -> Any:
    out = db.jload(v, default) if isinstance(v, str) or v is None else v
    return out if isinstance(out, type(default)) else default


def _tx() -> Any:
    """`with _tx() as conn:` — ONE transaction on this thread's connection under the write lock (db.x commits per statement; nothing inside may call it, nor events.emit)."""
    class _T:
        def __enter__(self):
            db._write_lock.acquire()
            self.conn = db.connect()
            return self.conn

        def __exit__(self, et, ev, tb):
            try:
                if et is None:
                    self.conn.commit()
                else:
                    self.conn.rollback()
            finally:
                db._write_lock.release()
            return False
    return _T()



def _trade(t: dict) -> dict:
    t = dict(t)
    t["meta"] = _jl(t.get("meta"), {})
    t["lines"] = [ln for ln in _jl(t.get("lines"), []) if isinstance(ln, dict)]
    return t


def trade_placed(t: dict) -> bool:
    return t["status"] in PLACED or (t["status"] == "cancelled" and bool(t.get("committed_at")))


def placed_in_part(t: dict) -> bool:
    meta = t.get("meta") if isinstance(t.get("meta"), dict) else _jl(t.get("meta"), {})
    return trade_placed(t) and (isinstance(meta.get("placed_keys"), list) or bool(meta.get("placed_qty")))


def track_placed(t: dict, variant: str) -> bool:
    return trade_placed(t) and not (variant == "full" and placed_in_part(t))


def unplaced(t: dict) -> bool:
    """Ended without being placed: expired, not placed after all (reverted — whatever committed_at says), or discarded (cancelled with nothing committed)."""
    return t["status"] in ("expired", "reverted") or (t["status"] == "cancelled" and not t.get("committed_at"))


def ended_at(t: dict) -> float | None:
    """When an unplaced portfolio ended: its expiry, discard or revert stamp — else its last update (rows from before the stamps existed: updated_at is never earlier than the end)."""
    if not unplaced(t):
        return None
    meta = t.get("meta") if isinstance(t.get("meta"), dict) else _jl(t.get("meta"), {})
    at = None
    if t["status"] == "expired":
        at = _f((meta.get("expired") or {}).get("at")) if isinstance(meta.get("expired"), dict) else None
    elif t["status"] == "cancelled":
        at = _f(meta.get("discarded_at"))
    else:
        at = _f(t.get("reverted_at"))
    return at if at is not None else _f(t.get("updated_at"))


def _qty(v: Any) -> float | None:
    x = _f(v)
    return round(x, 6) if x is not None and x > 0 else None


def line_key(v: Any) -> str:
    if v is None or isinstance(v, (bool, dict, list)):
        return ""
    k = str(v)
    return k if k.strip() else ""


def _line_url(ln: dict, t: dict) -> str:
    """A line's own link, never a cart or checkout link (sizing.line_url)."""
    from . import sizing
    return sizing.line_url(ln.get("url"), t)


def _base_lines(t: dict) -> tuple[list[dict], int]:
    """The portfolio's lines BY KEY (two lines of the same key are one order): Σ qty, Σ expected profit (None when every one is None), qty-weighted unit cost and price, the first title and link."""
    by: dict[str, dict] = {}
    for ln in t["lines"]:
        k, q = line_key(ln.get("key")), _qty(ln.get("qty"))
        if not k or q is None:
            continue
        r = by.get(k)
        if r is None:
            r = by[k] = {"key": k, "qty": 0.0, "predicted": None, "title": str(ln.get("title") or "")[:300],
                         "url": _line_url(ln, t)[:500], "n": 0, "_c": [0.0, 0.0], "_p": [0.0, 0.0]}
        r["qty"] = round(r["qty"] + q, 6)
        r["n"] += 1
        ep = _f(ln.get("expected_profit"))
        if ep is not None:
            r["predicted"] = (r["predicted"] or 0.0) + ep
        for f, acc in (("unit_cost", "_c"), ("unit_price", "_p")):
            c = _f(ln.get(f))
            if c is not None:
                r[acc][0] += q * c
                r[acc][1] += q
    out = []
    merged = 0
    for r in by.values():
        r["unit_cost"] = r["_c"][0] / r["_c"][1] if r["_c"][1] else None
        r["unit_price"] = r["_p"][0] / r["_p"][1] if r["_p"][1] else None
        del r["_c"], r["_p"]
        if r["n"] > 1:
            merged += r["n"]
        out.append(r)
    return out, merged


def keyed(t: dict) -> bool:
    return bool(_base_lines(t)[0])


def _size(t: dict, base: list[dict]) -> tuple[dict | None, bool]:
    s = t["meta"].get("size")
    if s is None:
        return None, False
    if not isinstance(s, dict) or not isinstance(s.get("lines"), list) or not s["lines"]:
        return None, True
    full = {r["key"]: r["qty"] for r in base}
    qty: dict[str, float] = {}
    for ln in s["lines"]:
        k = line_key(ln.get("key")) if isinstance(ln, dict) else ""
        q = _f(ln.get("qty")) if isinstance(ln, dict) else None
        if not k or k not in full or q is None or q < 0:
            return None, True
        if q > 0:
            qty[k] = round(qty.get(k, 0.0) + q, 6)
    if not qty or any(q > full[k] + 1e-9 for k, q in qty.items()):
        return None, True
    sig = s.get("sig")
    by_kind = s.get("by_kind")
    return {"sig": sig if isinstance(sig, str) else None, "point": s.get("point") if isinstance(s.get("point"), str)
            else None, "label": str(s.get("label") or "")[:200], "qty": qty,
            "by_kind": by_kind if by_kind in ("member", "app") else None,
            **({"cause": "risk"} if by_kind == "app" and s.get("cause") == "risk" else {})}, False


def snapshot(t: dict, variant: str = "main", *, fit_engine: str | None = None) -> dict:
    t = t if isinstance(t.get("meta"), dict) else _trade(t)
    base, merged = _base_lines(t)
    manual = not t.get("fit_id")
    local = not manual and fit_engine == LOCAL_ENGINE
    size, bad = _size(t, base) if variant == "main" else (None, False)
    lines = []
    for r in base:
        q = r["qty"]
        if size is not None:
            if r["key"] not in size["qty"]:
                continue
            q = size["qty"][r["key"]]
        reduced = q < r["qty"] - 1e-9
        pred = r["predicted"]
        if reduced and pred is not None:
            pred = pred * q / r["qty"]
        lines.append({"key": r["key"], "qty": round(q, 6), "qty_full": r["qty"], "title": r["title"], "url": r["url"],
                      "unit_cost": r["unit_cost"], "unit_price": r["unit_price"], "predicted": pred,
                      "predicted_basis": "none" if manual else "local" if local else "pro_rata" if reduced else "p34",
                      "n": r["n"]})
    caveats = []
    if bad:
        caveats.append(W["caveat_size_unread"])
    raw_sig = t["meta"].get("size", {}).get("sig") if isinstance(t["meta"].get("size"), dict) else None
    detail = {"fit_engine": fit_engine,
              "sponsored": not local and fit_engine != MOCK_ENGINE and bool(lines)
              and all(T5_KEY.match(ln["key"]) for ln in lines),
              "size": ({"sig": size["sig"], "point": size["point"], "label": size["label"], "n_lines_full": len(base),
                        "by_kind": size["by_kind"],
                        **({"cause": size["cause"]} if size.get("cause") else {})} if size else None),
              "size_sig": raw_sig if isinstance(raw_sig, str) and variant == "main" else None,
              "size_unread": bad, "merged": merged}
    return {"lines": lines, "predicted": sum(ln["predicted"] or 0.0 for ln in lines),
            "capital": sum(ln["qty"] * (ln["unit_cost"] or 0.0) for ln in lines), "n_lines": len(lines),
            "predicted_by": "robot" if manual else "local" if local else "p34", "detail": detail, "caveats": caveats}


def _fit_engines(fit_ids: list) -> dict:
    ids = sorted({f for f in fit_ids if f})
    if not ids:
        return {}
    return {r["id"]: r["engine"] for r in db.q(f"SELECT id, engine FROM fits WHERE id IN ({','.join('?' * len(ids))})",
                                               ids)}



def _row(bid: str) -> dict:
    r = db.q1("SELECT * FROM shadow_business WHERE business_id=?", (bid,))
    if r is None:
        db.x("INSERT OR IGNORE INTO shadow_business(business_id, updated_at) VALUES(?,?)", (bid, time.time()))
        r = db.q1("SELECT * FROM shadow_business WHERE business_id=?", (bid,))
    return r


def _peek(bid: str) -> dict:
    """The row as it is, or its defaults (a read never writes)."""
    return db.q1("SELECT * FROM shadow_business WHERE business_id=?", (bid,)) or {
        "business_id": bid, "per_day": PER_DAY_DEFAULT, "per_day_by": "", "per_day_at": None, "picked_through": None,
        "engine": "", "engine_at": None, "base_url": "", "base_how": "", "base_verified_at": None, "probe_at": None,
        "probe_error": "", "probe_tries": 0, "net_errors": 0, "net_error": "", "net_error_since": None,
        "monitor_id": None, "script_seen_at": None, "script_failures": 0, "script_error": "", "last_due_at": None,
        "last_due_ids": "[]", "last_report_at": None, "last_report_errors": "[]", "robot_run_id": None,
        "robot_kind": "", "robot_at": None, "robot_judged": 1, "robot_attempts": 0, "robot_held": "",
        "login_names": "[]", "pass_at": None, "pass_since": None, "updated_at": None}


def _set(bid: str, **fields: Any) -> None:
    _row(bid)
    fields["updated_at"] = time.time()
    db.x(f"UPDATE shadow_business SET {', '.join(f'{k}=?' for k in fields)} WHERE business_id=?",
         (*fields.values(), bid))



def _insert_track(conn, bid: str, t: dict, variant: str, snap: dict, *, origin: str, picked_by: str, day: str,
                  pick: dict | None, now: float) -> int | None:
    detail = {**snap["detail"], "pick": pick}
    at = _stamp(now)
    cur = conn.execute(
        "INSERT INTO shadow_tracks(business_id, trade_id, variant, origin, picked_by, day, ended_at, status, "
        "predicted, capital, n_lines, n_waiting, predicted_by, detail, changed_at, created_at, updated_at) "
        "VALUES(?,?,?,?,?,?,?,'waiting',?,?,?,?,?,?,?,?,?) ON CONFLICT(trade_id, variant) DO NOTHING",
        (bid, t["id"], variant, origin, picked_by, day, ended_at(t), snap["predicted"], snap["capital"],
         snap["n_lines"], snap["n_lines"], snap["predicted_by"], db.jdump({**detail, "caveats": snap["caveats"]}), at,
         at, at))
    return cur.lastrowid if cur.rowcount == 1 else None


def _insert_lines(conn, track_id: int, bid: str, lines: list[dict], now: float) -> None:
    for ln in lines:
        conn.execute("INSERT OR IGNORE INTO shadow_lines(track_id, business_id, key, qty, qty_full, title, url, "
                     "unit_cost, unit_price, predicted, predicted_basis, n) VALUES(?,?,?,?,?,?,?,?,?,?,?,?)",
                     (track_id, bid, ln["key"], ln["qty"], ln["qty_full"], ln["title"], ln["url"], ln["unit_cost"],
                      ln["unit_price"], ln["predicted"], ln["predicted_basis"], ln["n"]))
        conn.execute("INSERT OR IGNORE INTO shadow_estimates(business_id, key, qty, created_at, updated_at) "
                     "VALUES(?,?,?,?,?)", (bid, ln["key"], ln["qty"], now, now))


def _drop_orphans(conn, bid: str) -> None:
    """Estimates no track holds any more that never got a figure (a re-snapshot or a deleted track left them)."""
    conn.execute("DELETE FROM shadow_estimates WHERE business_id=? AND status='waiting' AND checked_at IS NULL AND "
                 "NOT EXISTS (SELECT 1 FROM shadow_lines l WHERE l.business_id=shadow_estimates.business_id AND "
                 "l.key=shadow_estimates.key AND l.qty=shadow_estimates.qty)", (bid,))



def _set_watermark(conn, bid: str, day: str, now: float) -> None:
    conn.execute("UPDATE shadow_business SET picked_through=?, updated_at=? WHERE business_id=? AND "
                 "(picked_through IS NULL OR picked_through<?)", (day, now, bid, day))


def pick_days(b: dict, now: float | None = None) -> list[int]:
    now = time.time() if now is None else now
    bid = b["id"]
    row = _row(bid)
    today = utc_day(now)
    first = _day_add(today, -BACKFILL_DAYS)
    days = []
    d = first
    while d < today:
        if day_start(d) + 86400 + GRACE_S <= now and (row["picked_through"] is None or d > row["picked_through"]):
            days.append(d)
        d = _day_add(d, 1)
    if not days:
        return []
    cands_all = [_trade(t) for t in db.q(
        "SELECT * FROM trades WHERE business_id=? AND status IN ('expired','cancelled','reverted') AND updated_at>=?",
        (bid, day_start(days[0]) - 1))]
    engines = _fit_engines([t.get("fit_id") for t in cands_all])
    tracked = {r["trade_id"] for r in db.q("SELECT trade_id FROM shadow_tracks WHERE business_id=? AND variant='main'",
                                           (bid,))}
    made: list[int] = []
    for d in days:
        n = max(0, min(PER_DAY_MAX, int(_peek(bid)["per_day"] or 0)))
        cands = []
        for t in cands_all:
            e = ended_at(t)
            if not unplaced(t) or e is None or utc_day(e) != d or t["id"] in tracked:
                continue
            if t["status"] == "expired" and (t["meta"].get("expired") or {}).get("by") == "archive":
                continue
            snap = snapshot(t, "main", fit_engine=engines.get(t.get("fit_id")))
            if snap["n_lines"]:
                cands.append((t, snap))
        cands.sort(key=lambda ts: (-ts[1]["predicted"], -ts[1]["capital"], ts[0]["id"]))
        with _tx() as conn:
            cur = conn.execute("SELECT picked_through FROM shadow_business WHERE business_id=?", (bid,)).fetchone()
            if cur and cur[0] is not None and cur[0] >= d:
                continue
            for rank, (t, snap) in enumerate(cands[:n], 1):
                tid = _insert_track(conn, bid, t, "main", snap, origin="daily", picked_by="the app", day=d,
                                    pick={"rank": rank, "of": len(cands), "predicted": snap["predicted"],
                                          "capital": snap["capital"]}, now=now)
                if tid:
                    _insert_lines(conn, tid, bid, snap["lines"], now)
                    made.append(tid)
            _set_watermark(conn, bid, d, now)
    return made



def _cls(e: dict | None) -> str:
    """V (a final figure), P (a recorded part only: sold out, no fee profile), U (cannot be known), W (waiting)."""
    if not e:
        return "W"
    st = e.get("status")
    if st == "unknowable":
        return "U"
    if st != "final":
        return "W"
    lo, hi, v = e.get("low"), e.get("high"), e.get("value")
    if e.get("basis") == "bound" and lo is None and hi is None and v is None:
        return "P" if e.get("known_value") is not None else "U"
    return "V" if (v is not None or lo is not None or hi is not None) else "U"


def _has_numbers(e: dict | None) -> bool:
    return bool(e) and any(e.get(k) is not None for k in ("value", "low", "high"))


def derive(trade: dict | None, stopped_at: Any, rows: list[tuple[dict, dict | None]], engine_state: str,
           variant: str = "main") -> str:
    if trade and track_placed(trade, variant):
        return "placed"
    if stopped_at is not None:
        return "stopped"
    c = collections.Counter(_cls(e) for _, e in rows)
    v, p, u, w = c["V"], c["P"], c["U"], c["W"]
    i = sum(1 for _, e in rows if e and e.get("status") == "interim" and _has_numbers(e))
    if w == 0 and v + p == 0 and u > 0:
        return "unknowable"
    if w == 0 and v + p > 0:
        return "estimated"
    if engine_state == "failed" and v + p == 0 and i == 0:
        return "failed"
    if v + p > 0 or i > 0:
        return "partial"
    return "waiting"


def _sum(vals: list) -> float | None:
    return None if any(x is None for x in vals) else float(sum(vals))


def _side(e: dict, k: str) -> float | None:
    """A line's low or high in a sum: its own, else its value (an exact figure is its own range) — never for a bound, whose missing side is open (a floor-only bound with a value has no ceiling)."""
    if e.get(k) is not None:
        return e[k]
    return None if e.get("basis") == "bound" else e.get("value")


def totals(rows: list[tuple[dict, dict | None]], *, detail: dict | None = None, engine: str = "",
           predicted_by: str = "p34") -> dict:
    detail = detail or {}
    V = [(ln, e) for ln, e in rows if _cls(e) == "V"]
    P = [(ln, e) for ln, e in rows if _cls(e) == "P"]
    U = [(ln, e) for ln, e in rows if _cls(e) == "U"]
    Wl = [(ln, e) for ln, e in rows if _cls(e) == "W"]
    I = [(ln, e) for ln, e in Wl if e and e.get("status") == "interim" and _has_numbers(e)]
    final = {"value": _sum([e.get("value") for _, e in V]) if V else None,
             "low": _sum([_side(e, "low") for _, e in V]) if V else None,
             "high": _sum([_side(e, "high") for _, e in V]) if V else None,
             "predicted": float(sum(ln.get("predicted") or 0.0 for ln, _ in V))}
    part = {"n": len(P), "value": float(sum(e.get("known_value") or 0.0 for _, e in P)),
            "qty": float(sum(e.get("known_qty") or 0.0 for _, e in P)), "of_qty": float(sum(ln["qty"] for ln, _ in P)),
            "predicted": float(sum(ln.get("predicted") or 0.0 for ln, _ in P))}
    interim = {"n": len(I), "value": _sum([e.get("value") for _, e in I]) if I else None,
               "low": _sum([_side(e, "low") for _, e in I]) if I else None,
               "high": _sum([_side(e, "high") for _, e in I]) if I else None,
               "knowable_at": max((_f(e.get("knowable_at")) or 0.0 for _, e in I), default=None) or None,
               "source": next((e.get("source") for _, e in I if e.get("source")), ""),
               "predicted": float(sum(ln.get("predicted") or 0.0 for ln, _ in I))}
    reasons = collections.Counter((e or {}).get("why") or "robot" for _, e in U)
    engines = sorted({e.get("engine") for _, e in V + P if e.get("engine")})
    w_eta = [_f((e or {}).get("knowable_at")) for _, e in Wl]
    caveats: list[str] = list(detail.get("caveats") or [])
    for _, e in V + P + U + I:
        for c in _jl((e or {}).get("caveats"), []):
            if isinstance(c, str) and c.strip():
                caveats.append(c.strip())
    sources = []
    for _, e in V + P + I:
        s = (e or {}).get("source") or ""
        if s and s not in sources:
            sources.append(s)
    notes = collections.Counter((e or {}).get("note") for _, e in Wl
                                if e and e.get("why") == "robot" and (e.get("note") or "").strip())
    early = sum(1 for _, e in Wl if (_jl((e or {}).get("detail"), {}) or {}).get("early") == "rejected")
    sessions = sorted({m.group(1, 2) for m in (T5_KEY.match(ln["key"]) for ln, _ in Wl) if m},
                      key=lambda mt: int(mt[1]))
    checked = [_f((e or {}).get("checked_at")) for _, e in rows if e and e.get("checked_at")]
    return {"final": final, "part": part, "interim": interim,
            "coverage": {"lines": len(rows), "known": len(V), "part": len(P), "unknowable": len(U), "waiting": len(Wl)},
            "reasons": dict(reasons), "engines": engines,
            "exact_only": bool(V) and all(e.get("basis") == "exact" for _, e in V) and not P,
            "knowable_at": None if not Wl or any(x is None for x in w_eta) else max(w_eta),
            "checked_at": max(checked) if checked else None,
            "caveats": list(dict.fromkeys(caveats))[:8], "sources": sources[:3],
            "pending_note": notes.most_common(1)[0][0] if notes else "", "pending_n": notes.most_common(1)[0][1]
            if notes else 0, "early_rejected": early,
            "wait_session": list(sessions[-1]) if sessions else None,
            "size": detail.get("size"), "predicted_by": predicted_by, "merged": int(detail.get("merged") or 0),
            "engine": engine,
            "robot_notes": [n for n in ((e or {}).get("note") for _, e in U if (e or {}).get("why") == "robot")
                            if n][:1]}


def _engine_state(sb: dict, now: float) -> str:
    """`failed`: 3 robot attempts left no working estimator (never while the member paused it: that wait is theirs, and the words say so), or the record has not answered for NET_FAIL_S."""
    if sb.get("engine") == "script" and int(sb.get("robot_attempts") or 0) >= 3:
        return "ok" if sb.get("business_id") and estimator_paused(sb["business_id"]) else "failed"
    if sb.get("engine") == "market_record" and sb.get("net_error_since") and \
            now - float(sb["net_error_since"]) > NET_FAIL_S:
        return "failed"
    return "ok"


def _reduced(ln: dict) -> bool:
    """A line tracked at less than the portfolio's quantity of it (the chosen size): its prediction is pro rata."""
    full = _f(ln.get("qty_full"))
    return bool(full) and float(ln["qty"]) < full - 1e-9


def _trade_sig(t: dict | None) -> str:
    return f"{t['status']}:{1 if t.get('committed_at') else 0}" if t else "gone"


def _engine_caveats(engine: str, detail: dict, rows: list) -> list[str]:
    out: list[str] = []
    figure = any(_cls(e) in ("V", "P") and (e or {}).get("engine") == "record" for _, e in rows)
    if figure or (engine == "market_record" and any(_cls(e) == "W" for _, e in rows)):
        out += [W["caveat_record_1"], W["caveat_record_2"], W["caveat_record_3"]]
    if detail.get("sponsored") and detail.get("fit_engine") != MOCK_ENGINE:
        out.append(W["caveat_sponsored"])
    if detail.get("fit_engine") == MOCK_ENGINE:
        out.append(W["caveat_mock"])
    if detail.get("fit_engine") == LOCAL_ENGINE:
        out.append(W["caveat_local"])
    label = (detail.get("size") or {}).get("label") or "the chosen size"
    whose = whose_size(detail.get("size"))
    if detail.get("size") and any(ln.get("predicted_basis") == "pro_rata" for ln, _ in rows):
        out.append(W["caveat_pro_rata"].format(label=label, whose=whose))
    if detail.get("size") and any(ln.get("predicted_basis") == "local" and _reduced(ln) for ln, _ in rows):
        out.append(W["caveat_pro_rata_local"].format(label=label, whose=whose))
    for c in detail.get("caveats") or []:
        out.append(c)
    srcs = [e.get("source") for _, e in rows if e and e.get("engine") == "script" and e.get("source")]
    if srcs:
        out.append(W["caveat_script"].format(source=srcs[0]))
    return out


def _shown_sig(status: str, tot: dict, rows: list) -> str:
    t = dict(tot)
    for k in ("knowable_at", "checked_at"):
        t[k] = _utc(t.get(k))
    t["interim"] = {**(t.get("interim") or {}), "knowable_at": _utc((t.get("interim") or {}).get("knowable_at"))}
    lines = [[ln.get("key"), ln.get("qty")] + [(e or {}).get(k) for k in (
        "status", "basis", "why", "value", "low", "high", "known_qty", "known_value", "note", "source", "caveats")] +
        [_utc((e or {}).get("knowable_at")), _utc((e or {}).get("checked_at"))] for ln, e in rows]
    return hashlib.sha1(db.jdump([status, t, lines]).encode()).hexdigest()[:16]


def _refresh_tracks(bid: str, now: float | None = None, ids: list[int] | None = None) -> bool:
    now = time.time() if now is None else now
    changed = False
    with _tx() as conn:
        at = _stamp(now)
        q = lambda sql, a=(): [dict(r) for r in conn.execute(sql, tuple(a)).fetchall()]
        sb = (q("SELECT * FROM shadow_business WHERE business_id=?", (bid,)) or [_peek(bid)])[0]
        state = _engine_state(sb, now)
        heads = q("SELECT s.id, s.status, s.detail, s.trade_id, t.status t_status, t.committed_at t_committed "
                  "FROM shadow_tracks s LEFT JOIN trades t ON t.id=s.trade_id WHERE s.business_id=?", (bid,))
        want = set(ids or [])
        gone = []
        for h in heads:
            sig = _trade_sig({"status": h["t_status"], "committed_at": h["t_committed"]} if h["t_status"] else None)
            if h["t_status"] is None:
                gone.append(h["id"])
            elif h["status"] in ACTIVE or sig != (_jl(h["detail"], {}).get("trade_sig")):
                want.add(h["id"])
        for tid in gone:
            conn.execute("DELETE FROM shadow_lines WHERE track_id=?", (tid,))
            conn.execute("DELETE FROM shadow_tracks WHERE id=?", (tid,))
            changed = True
        if gone:
            _drop_orphans(conn, bid)
        want -= set(gone)
        if not want:
            return changed
        marks = ",".join("?" * len(want))
        tracks = q(f"SELECT * FROM shadow_tracks WHERE id IN ({marks}) AND business_id=?", (*want, bid))
        trades = {t["id"]: _trade(t) for t in q(
            f"SELECT * FROM trades WHERE id IN ({','.join('?' * len(tracks))})", [t["trade_id"] for t in tracks])} \
            if tracks else {}
        lines: dict[int, list] = {}
        for r in q(f"SELECT l.*, e.id e_id, e.status e_status, e.basis e_basis, e.engine e_engine, e.why e_why, "
                   f"e.value e_value, e.low e_low, e.high e_high, e.known_qty e_known_qty, e.known_value e_known_value, "
                   f"e.knowable_at e_knowable_at, e.caveats e_caveats, e.source e_source, e.note e_note, "
                   f"e.detail e_detail, e.checked_at e_checked_at FROM shadow_lines l LEFT JOIN shadow_estimates e ON "
                   f"e.business_id=l.business_id AND e.key=l.key AND e.qty=l.qty WHERE l.track_id IN ({marks}) "
                   f"ORDER BY l.id", tuple(want)):
            e = {k[2:]: r.pop(k) for k in list(r) if k.startswith("e_")}
            lines.setdefault(r["track_id"], []).append((r, e if e.get("id") else None))
        for tr in tracks:
            t = trades.get(tr["trade_id"])
            rows = lines.get(tr["id"], [])
            detail = _jl(tr["detail"], {})
            status = derive(t, tr["stopped_at"], rows, state, tr["variant"]) \
                if rows or not t or track_placed(t, tr["variant"]) or tr["stopped_at"] is not None else "waiting"
            cav = _engine_caveats(sb.get("engine") or "", detail, rows)
            if t and tr["variant"] == "full" and placed_in_part(t):
                cav.append(W["caveat_full_placed_part"])
            tot = totals(rows, detail={**detail, "caveats": cav}, engine=sb.get("engine") or "",
                         predicted_by=tr["predicted_by"])
            fin = tot["final"]
            fields = {"status": status, "engine": sb.get("engine") or "", "value": fin["value"], "low": fin["low"],
                      "high": fin["high"], "predicted_known": fin["predicted"] if tot["coverage"]["known"] else None,
                      "n_known": tot["coverage"]["known"], "n_part": tot["coverage"]["part"],
                      "n_unknowable": tot["coverage"]["unknowable"], "n_waiting": tot["coverage"]["waiting"],
                      "knowable_at": tot["knowable_at"]}
            visible = ("status", "value", "low", "high", "n_known", "n_part", "n_unknowable", "n_waiting")
            moved = any(tr[k] != fields[k] for k in visible) or tr["changed_at"] is None
            sig = _shown_sig(status, tot, rows)
            shown = moved or detail.get("shown_sig") != sig
            new_detail = {**detail, "trade_sig": _trade_sig(t), "shown_sig": sig,
                          "shown_at": at if shown else detail.get("shown_at") or tr["changed_at"]}
            ended = tr["ended_at"] if tr["ended_at"] is not None else (ended_at(t) if t else None)
            conn.execute(f"UPDATE shadow_tracks SET {', '.join(f'{k}=?' for k in fields)}, totals=?, detail=?, "
                         "ended_at=?, changed_at=?, updated_at=? WHERE id=?",
                         (*fields.values(), db.jdump(tot), db.jdump(new_detail), ended,
                          at if moved else tr["changed_at"], at, tr["id"]))
            changed = changed or shown
    return changed



def _market_entry(b: dict) -> dict:
    """The business's market as the catalogue has it (a BYOM market from its own row: no hub call)."""
    mid = b.get("market_id") or ""
    if mid.startswith("byom-"):
        r = db.q1("SELECT * FROM byom_markets WHERE id=?", (mid,))
        return markets.byom_market(r) if r else {}
    try:
        return markets.get(mid) or {}
    except Exception:
        return {}


def catalogue(b: dict) -> bool:
    """The catalogue's t5market (or a market the catalogue says the t5market exchange serves)."""
    if b.get("market_id") == "t5market":
        return True
    ob = _market_entry(b).get("orderbook")
    return isinstance(ob, dict) and ob.get("provider") == "t5market"


def _market_name(b: dict) -> str:
    return str(_market_entry(b).get("name") or b.get("market_id") or "this market").split(" — ")[0]


def _resolve(host: str) -> list[str]:
    """Every address `host` resolves to (module level: tests stub it — they never resolve real names)."""
    return sorted({ai[4][0] for ai in socket.getaddrinfo(host, 443, proto=socket.IPPROTO_TCP)})


def origin(url: Any, *, declared: bool = False) -> tuple[str | None, str]:
    s = str(url or "").strip()
    try:
        u = urllib.parse.urlsplit(s)
        port = u.port
    except ValueError:
        return None, "not a valid URL"
    if u.scheme.lower() != "https":
        return None, "not an https:// address"
    if u.username is not None or u.password is not None or "@" in u.netloc:
        return None, "it carries a user name or password — refused"
    host = (u.hostname or "").lower().rstrip(".")
    if not host:
        return None, "it has no host name"
    if declared and (u.path not in ("", "/") or u.query or u.fragment):
        return None, "give the origin only (https://host), with no path, query or fragment"
    try:
        ipaddress.ip_address(host)
        return None, "an IP address — give the exchange's host name"
    except ValueError:
        pass
    if host == "localhost" or host.endswith((".localhost", ".local", ".internal")) or "." not in host:
        return None, "a local host name — refused"
    return f"https://{host}" + (f":{port}" if port else ""), ""


def _resolution_refusal(base: str) -> tuple[str, str] | None:
    if base.rstrip("/") == config.T5MARKET_URL:
        return None
    host = _host(base)
    try:
        addrs = _resolve(host)
    except (OSError, UnicodeError) as e:
        return "network", f"{host} could not be resolved ({type(e).__name__})"
    if not addrs:
        return "network", f"{host} could not be resolved"
    for a in addrs:
        try:
            if not ipaddress.ip_address(a.split("%")[0]).is_global:
                return "answer", f"{host} resolves to a private or local address — refused"
        except ValueError:
            return "answer", f"{host} resolves to an address that cannot be read — refused"
    return None


def candidates(b: dict) -> list[tuple[str, str]]:
    """Where this business's exchange may publish a t5market-style record, deduplicated, at most 3: [(origin, how)] — its position sources' https locations first, then its market's links and execution page."""
    out: list[tuple[str, str]] = []
    seen = set()
    raw: list[tuple[str, str]] = []
    for s in db.q("SELECT name, location FROM position_sources WHERE business_id=? ORDER BY id", (b["id"],)):
        tok = (s["location"] or "").strip().split()
        if tok and tok[0].lower().startswith("https://"):
            raw.append((tok[0], f"position source {s['name']}"))
    m = _market_entry(b)
    for ln in m.get("links") or []:
        if isinstance(ln, dict) and isinstance(ln.get("url"), str):
            raw.append((ln["url"], "market link"))
    ex = m.get("execution")
    if isinstance(ex, dict) and isinstance(ex.get("url"), str):
        raw.append((ex["url"], "market link"))
    for u, how in raw:
        o, _ = origin(u)
        if o and o not in seen:
            seen.add(o)
            out.append((o, how))
        if len(out) >= 3:
            break
    return out


def _tracked_t5(bid: str) -> list[dict]:
    out = []
    for r in db.q("SELECT DISTINCT l.key, s.created_at FROM shadow_lines l JOIN shadow_tracks s ON s.id=l.track_id "
                  f"WHERE l.business_id=? AND s.{LIVE_TRACK_SQL} ORDER BY s.created_at DESC, l.id", (bid,)):
        mt = T5_KEY.match(r["key"])
        if mt:
            out.append({"key": r["key"], "m": mt.group(1), "tick": int(mt.group(2)), "created_at": r["created_at"]})
    return out


def _live_keys(bid: str) -> list[str]:
    return [r["key"] for r in db.q("SELECT DISTINCT l.key FROM shadow_lines l JOIN shadow_tracks s ON "
                                   f"s.id=l.track_id WHERE l.business_id=? AND s.{LIVE_TRACK_SQL}", (bid,))]


def probe(base: str, tracked: list[dict]) -> tuple[str, str, list[dict]]:
    host = _host(base)
    why = _resolution_refusal(base)
    if why:
        return why[0], why[1], []
    if not tracked:
        return "answer", "no tracked deal has a session key (market-session-deal) this record could hold", []
    m = tracked[0]["m"]
    cls, st = history.exchange_try(f"markets/{m}", None, base)
    if cls != "ok":
        return cls, st, []
    if not isinstance(st, dict) or not isinstance(st.get("current_tick"), int) or \
            not isinstance(st.get("last_settled_tick"), int):
        return "answer", f"{host}: /markets/{m} did not answer a market status (current_tick, last_settled_tick)", []
    ticks = sorted({x["tick"] for x in tracked if x["m"] == m and x["tick"] < st["current_tick"]}, reverse=True)
    if not ticks:
        return "wait", f"no tracked session of {m} has closed yet", []
    tick = ticks[0]
    cls, h = history.exchange_try(f"markets/{m}/history", {"from_tick": tick, "to_tick": tick}, base)
    if cls != "ok":
        return cls, h, []
    rows = h.get("rows") if isinstance(h, dict) else None
    if not isinstance(rows, list):
        return "answer", f"{host}: /markets/{m}/history did not answer a session record (rows)", []
    keys = {x["key"] for x in tracked if x["m"] == m and x["tick"] == tick}
    hit = next((r.get("key") for r in rows if isinstance(r, dict) and r.get("key") in keys), None)
    if not hit:
        return "answer", f"{host}'s record of session {m} #{tick} has none of the tracked deals", []
    return "ok", "", [{"market": m, "tick": tick, "key": hit}]


def _probe_due(sb: dict, now: float) -> bool:
    at, tries = sb.get("probe_at"), int(sb.get("probe_tries") or 0)
    return at is None or (1 <= tries < 3 and now - float(at) > 3600) or now - float(at) > 86400


def engine_for(b: dict, now: float | None = None, *, force: bool = False) -> str:
    """market_record | script | '' (still finding out) — resolved at most every ENGINE_EVERY_S, stored on the row."""
    now = time.time() if now is None else now
    bid = b["id"]
    sb = _row(bid)
    if not force and sb["engine_at"] and now - float(sb["engine_at"]) < ENGINE_EVERY_S:
        return sb["engine"]
    keys = _live_keys(bid)
    if catalogue(b):
        _set(bid, engine="market_record", engine_at=now, base_url=config.T5MARKET_URL, base_how="catalogue",
             base_verified_at=sb["base_verified_at"] or now)
        return "market_record"
    if not keys:
        _set(bid, engine_at=now)
        return sb["engine"]
    if not all(T5_KEY.match(k) for k in keys):
        _set(bid, engine="script", engine_at=now)
        return "script"
    if sb["base_url"] and sb["base_verified_at"]:
        _set(bid, engine="market_record", engine_at=now)
        return "market_record"
    if not _probe_due(sb, now):
        eng = sb["engine"] or ("" if int(sb["probe_tries"] or 0) < 3 else "script")
        _set(bid, engine=eng, engine_at=now)
        return eng
    tracked = _tracked_t5(bid)
    results = []
    for base, how in candidates(b):
        cls, words, _ = probe(base, tracked)
        results.append((cls, words))
        if cls == "ok":
            _set(bid, engine="market_record", engine_at=now, base_url=base, base_how=how, base_verified_at=now,
                 probe_at=now, probe_error="", probe_tries=0)
            return "market_record"
    mask = _masker()
    if any(c == "wait" for c, _ in results):
        words = next(w for c, w in results if c == "wait")
        _set(bid, engine=sb["engine"], engine_at=now, probe_error=mask(words, 200))
        return sb["engine"]
    if any(c == "network" for c, _ in results):
        tries = int(sb["probe_tries"] or 0) + 1
        words = mask(next(w for c, w in results if c == "network"), 200)
        if tries >= 3:
            host = _host(next(o for o, _ in candidates(b)))
            _set(bid, engine="script", engine_at=now, probe_at=now, probe_tries=tries,
                 probe_error=mask(W["probe_3"].format(host=host, words=words), 200))
            return "script"
        _set(bid, engine="script" if sb["engine"] == "script" else "", engine_at=now, probe_at=now, probe_tries=tries,
             probe_error=words)
        return "script" if sb["engine"] == "script" else ""
    words = mask(results[0][1], 200) if results else W["probe_none"]
    _set(bid, engine="script", engine_at=now, probe_at=now, probe_tries=0, probe_error=words)
    return "script"


def _guess_ctx(b: dict, sb: dict | None = None) -> dict:
    sb = sb or _peek(b["id"])
    stored = sb.get("engine") or ""
    out = {"stored": stored, "catalogue": False, "candidates": False, "script_ok": False, "paused": False,
           "failed": False, "login": None}
    if stored not in ("market_record", "script"):
        out["catalogue"] = catalogue(b)
        out["candidates"] = not out["catalogue"] and bool(candidates(b))
    if stored == "script" or not out["catalogue"]:
        m = _monitor(b["id"])
        out["script_ok"] = script_ready(b, m) and m["status"] == "active" and int(sb.get("script_failures") or 0) < 2
        out["paused"] = bool(m and m["status"] == "paused")
        out["failed"] = not out["paused"] and stored == "script" and int(sb.get("robot_attempts") or 0) >= 3
        out["login"] = None if out["paused"] or out["failed"] else waiting_for_login(b)
    return out


def engine_guess(b: dict, lines: list[dict], sb: dict | None = None, ctx: dict | None = None) -> str:
    ctx = ctx or _guess_ctx(b, sb)
    if ctx["stored"] == "market_record":
        return "record"
    if ctx["stored"] == "script":
        return "script"
    if ctx["catalogue"]:
        return "record"
    keys = [k for k in (line_key(ln.get("key")) for ln in lines if isinstance(ln, dict)) if k]
    if keys and all(T5_KEY.match(k) for k in keys) and ctx["candidates"]:
        return "record_probing"
    return "script"



def _settled(st: dict, horizon: int) -> int:
    """The last settled session: the market says it (last_settled_tick), else current − (horizon + 1)."""
    v = st.get("last_settled_tick")
    if isinstance(v, int) and not isinstance(v, bool):
        return v
    return int(st["current_tick"]) - (int(horizon) + 1)


def _horizon(st: dict, profile: dict | None) -> int:
    v = st.get("settlement_horizon_ticks")
    if isinstance(v, int) and not isinstance(v, bool) and v > 0:
        return v
    return int((profile or {}).get("horizon") or 16)


def surcharge(row: dict, c: float | None, fee: float) -> float | None:
    trades = row.get("trades")
    if c is None or not isinstance(trades, list) or not trades:
        return None
    s = base = 0.0
    for tr in trades:
        x, q = (_f(tr.get("surcharge")), _f(tr.get("qty"))) if isinstance(tr, dict) else (None, None)
        if x is None or q is None or x < 0:
            return None
        s += x
        base += (c + fee) * q
    return s / base if base > 0 else None


def bound(*, c: float, P: float, fee: float, holding: float, H: int, s: float | None, k: int, q: int,
          known_value: float) -> tuple[float, float]:
    cost_low = (c + fee) * (1 + (s if s is not None else SURCHARGE_MAX))
    cost_high = (c + fee) * (1 + (s if s is not None else 0.0))
    low = known_value - (q - k) * (cost_low + holding * H)
    high = q * (P - cost_high - holding)
    return low, max(high, low)


def t5_line(row: dict | None, qty: float, profile: dict | None, H: int, tick_rows: list, *, paged: bool = False,
            line: dict | None = None, key: str = "") -> dict:
    """What a settled session's record says about one of our deals (pure)."""
    line = line or {}
    out: dict[str, Any] = {"status": "waiting", "basis": "", "why": "", "value": None, "low": None, "high": None,
                           "known_qty": None, "known_value": None, "note": "", "caveats": [], "detail": {}}

    def unknowable(why: str, **detail: Any) -> dict:
        out.update(status="unknowable", basis="unknowable", why=why)
        out["detail"].update(detail)
        return out
    if row is None:
        if paged:
            out["detail"]["paged"] = True
            return out
        return unknowable("no_row") if tick_rows else out
    if not isinstance(row, dict):
        out.update(status="error")
        out["detail"]["malformed_row"] = True
        return out
    out["detail"].update({k: row.get(k) for k in ("status", "settled", "house_qty", "max_qty")})
    if not row.get("settled"):
        return out
    st = row.get("status")
    if st == "rejected":
        return unknowable("rejected")
    if st == "unrecorded":
        return unknowable("unrecorded")
    if st != "observed":
        out.update(status="error")
        out["detail"]["malformed_row"] = True
        return out
    curve, k, mx = row.get("profit_curve"), row.get("known_up_to_qty"), row.get("max_qty")
    if not isinstance(curve, list) or (k is not None and (not isinstance(k, int) or isinstance(k, bool) or k < 0)):
        out.update(status="error")
        out["detail"]["malformed_row"] = True
        return out
    q = float(qty)
    if abs(q - round(q)) > 1e-9 or q < 1 or (isinstance(mx, int) and q > mx) or q > len(curve):
        return unknowable("qty_range")
    q = int(round(q))
    at = lambda i: _f(curve[i - 1]) if 1 <= i <= len(curve) else None
    if k and q <= k and at(q) is not None:
        v = at(q)
        out.update(status="final", basis="exact", value=v, low=v, high=v)
        return out
    if k and 1 <= k < q and at(k) is not None:
        known = at(k)
        out.update(status="final", basis="bound", known_qty=float(k), known_value=known)
        c = _f(row.get("unit_cost"))
        c = c if c is not None else _f(line.get("unit_cost"))
        P = _f(row.get("list_price"))
        P = P if P is not None else _f(line.get("unit_price"))
        if profile and c is not None and P is not None:
            s = surcharge(row, c, float(profile["fee"]))
            lo, hi = bound(c=c, P=P, fee=float(profile["fee"]), holding=float(profile["holding"]), H=H, s=s, k=k,
                           q=q, known_value=known)
            out.update(low=lo, high=hi)
            out["detail"]["s"] = s
            name = key or line.get("key") or row.get("key") or "this deal"
            out["caveats"] = [W["caveat_bound"].format(key=name, k=k, q=q, lo=_money(lo), hi=_money(hi),
                                                       as_of=profile["as_of"])]
        return out
    return unknowable("no_outcome")


def _record_due(bids: list[str], now: float) -> list[dict]:
    if not bids:
        return []
    marks = ",".join("?" * len(bids))
    return db.q(
        "SELECT e.*, sb.base_url base, (SELECT unit_cost FROM shadow_lines l WHERE l.business_id=e.business_id AND "
        "l.key=e.key AND l.qty=e.qty LIMIT 1) line_cost, (SELECT unit_price FROM shadow_lines l WHERE "
        "l.business_id=e.business_id AND l.key=e.key AND l.qty=e.qty LIMIT 1) line_price "
        "FROM shadow_estimates e JOIN shadow_business sb ON sb.business_id=e.business_id "
        f"WHERE e.business_id IN ({marks}) AND sb.engine='market_record' AND sb.base_url!='' "
        "AND e.status IN ('waiting','interim','error') AND (e.next_check_at IS NULL OR e.next_check_at<=?) "
        "AND EXISTS (SELECT 1 FROM shadow_lines l JOIN shadow_tracks s ON s.id=l.track_id WHERE "
        f"l.business_id=e.business_id AND l.key=e.key AND l.qty=e.qty AND s.{LIVE_TRACK_SQL}) ORDER BY e.id",
        (*bids, now))


def _est_write(conn, e: dict, fields: dict, now: float) -> bool:
    """One engine write — conditional (I3): an estimate final or unknowable meanwhile is never touched."""
    fields = dict(fields)
    if "detail" in fields:
        fields["detail"] = db.jdump({**_jl(e.get("detail"), {}), **fields["detail"]})
    if "caveats" in fields:
        fields["caveats"] = db.jdump(fields["caveats"])
    if fields.get("status") in ("final", "unknowable"):
        fields.setdefault("final_at", now)
    fields["updated_at"] = now
    cur = conn.execute(f"UPDATE shadow_estimates SET {', '.join(f'{k}=?' for k in fields)} WHERE id=? AND "
                       "status IN ('waiting','interim','error')", (*fields.values(), e["id"]))
    return cur.rowcount == 1


def record_step(bids: list[str], now: float | None = None) -> set[str]:
    now = time.time() if now is None else now
    due = _record_due(bids, now)
    if not due:
        return set()
    writes: dict[str, list[tuple[dict, dict]]] = collections.defaultdict(list)
    failed: dict[str, str] = {}
    ok: set[str] = set()
    groups: dict[tuple[str, str], dict[int, list[dict]]] = collections.defaultdict(
        lambda: collections.defaultdict(list))
    for e in due:
        mt = T5_KEY.match(e["key"])
        if not mt:
            writes[e["business_id"]].append((e, {"status": "unknowable", "basis": "unknowable", "why": "not_session",
                                                 "engine": "record", "checked_at": now}))
            continue
        groups[(e["base"].rstrip("/"), mt.group(1))][int(mt.group(2))].append(e)
    settled: list[tuple] = []
    early: list[tuple] = []
    checked_bases: dict[str, tuple | None] = {}
    for (base, m), ticks in groups.items():
        bset = {e["business_id"] for es in ticks.values() for e in es}
        if base not in checked_bases:
            checked_bases[base] = _resolution_refusal(base)
        refused = checked_bases[base]
        st, words = None, ""
        if refused:
            words = refused[1]
        else:
            try:
                st = history.exchange_status(m, base=None if base == config.T5MARKET_URL else base)
            except HTTPException as ex:
                words = str(ex.detail)
        if st is None:
            for bid in bset:
                failed[bid] = words
            for es in ticks.values():
                for e in es:
                    writes[e["business_id"]].append((e, {"_backoff": True}))
            continue
        ok |= bset
        profile = PROFILES.get(base)
        H = _horizon(st, profile)
        Ls, cur = _settled(st, H), int(st["current_tick"])
        I = _f(st.get("interval_seconds")) or 600.0
        S = max(0.0, _f(st.get("seconds_to_close")) or 0.0)
        for tick, es in ticks.items():
            ctx = {"base": base, "m": m, "tick": tick, "profile": profile, "H": H, "I": I, "es": es}
            if tick <= Ls:
                settled.append((min((_f(e["knowable_at"]) or 0.0) for e in es), tick, ctx))
                continue
            eta = now + S + (tick - Ls - 1) * I + 120
            ctx["next"] = max(eta, now + 60)
            closes = now + S + max(0, tick - cur) * I
            for e in es:
                nxt = ctx["next"]
                if not _jl(e.get("detail"), {}).get("early"):
                    nxt = max(now + 60, min(eta, closes + 60)) if tick >= cur else now + 60
                writes[e["business_id"]].append((e, {"knowable_at": eta, "next_check_at": nxt}))
            if tick < cur and any(not _jl(e.get("detail"), {}).get("early") for e in es):
                early.append((eta, tick, ctx))
    calls = 0
    for _, _, ctx in sorted(settled, key=lambda x: (x[0], x[1])):
        if calls >= HTTP_PER_PASS:
            break
        calls += 1
        _read_settled(ctx, now, writes, failed, ok)
    for _, _, ctx in sorted(early, key=lambda x: (x[0], x[1])):
        if calls >= HTTP_PER_PASS:
            break
        calls += 1
        _read_early(ctx, now, writes, failed)
    touched: set[str] = set()
    for bid in set(writes) | set(failed) | ok:
        sb = _row(bid)
        n_err = int(sb["net_errors"] or 0) + 1 if bid in failed else 0
        back = now + min(6 * 3600.0, 600.0 * 2 ** min(n_err, 6))
        with _tx() as conn:
            for e, fields in writes.get(bid, []):
                if fields.get("_backoff"):
                    conn.execute("UPDATE shadow_estimates SET next_check_at=?, updated_at=? WHERE id=? AND "
                                 "status IN ('waiting','interim','error')", (back, now, e["id"]))
                    continue
                if _est_write(conn, e, fields, now):
                    touched.add(bid)
            if bid in failed:
                conn.execute("UPDATE shadow_business SET net_errors=?, net_error=?, net_error_since=COALESCE("
                             "net_error_since, ?), updated_at=? WHERE business_id=?",
                             (n_err, str(failed[bid])[:300], now, now, bid))
            elif bid in ok and (sb["net_errors"] or sb["net_error_since"]):
                conn.execute("UPDATE shadow_business SET net_errors=0, net_error='', net_error_since=NULL, "
                             "updated_at=? WHERE business_id=?", (now, bid))
                touched.add(bid)
    return touched


def _source(base: str, m: str, tick: int) -> str:
    return f"{_host(base)} record {m} #{tick}"


def _read_settled(ctx: dict, now: float, writes: dict, failed: dict, ok: set) -> None:
    base, m, tick, es, I = ctx["base"], ctx["m"], ctx["tick"], ctx["es"], ctx["I"]
    try:
        payload = history.exchange_history(m, tick, base=None if base == config.T5MARKET_URL else base)
    except HTTPException as ex:
        for e in es:
            failed[e["business_id"]] = str(ex.detail)
            ok.discard(e["business_id"])
            writes[e["business_id"]].append((e, {"_backoff": True}))
        return
    later = now + max(600.0, I)
    src = _source(base, m, tick)
    if not isinstance(payload, dict) or not isinstance(payload.get("rows"), list):
        for e in es:
            if e["status"] == "interim":
                writes[e["business_id"]].append((e, {"next_check_at": later}))
                continue
            n = int(_jl(e.get("detail"), {}).get("malformed") or 0) + 1
            f = {"engine": "record", "checked_at": now, "source": src, "next_check_at": later,
                 "detail": {"market": m, "tick": tick, "malformed": n}}
            f.update({"status": "unknowable", "basis": "unknowable", "why": "malformed"} if n >= 3
                     else {"status": "error"})
            writes[e["business_id"]].append((e, f))
        return
    paged = any(payload.get(k) for k in ("next", "next_cursor", "has_more", "truncated"))
    prefix = f"{m}-{tick}-"
    tick_rows = [r for r in payload["rows"] if isinstance(r, dict) and str(r.get("key") or "").startswith(prefix)]
    if not tick_rows and not paged:
        for e in es:
            if e["status"] == "interim":
                writes[e["business_id"]].append((e, {"next_check_at": later}))
                continue
            n = int(_jl(e.get("detail"), {}).get("empty") or 0) + 1
            f = {"engine": "record", "checked_at": now, "source": src, "next_check_at": later,
                 "detail": {"market": m, "tick": tick, "empty": n}}
            f.update({"status": "unknowable", "basis": "unknowable", "why": "retention"} if n >= 3
                     else {"status": "error"})
            writes[e["business_id"]].append((e, f))
        return
    by = {r.get("key"): r for r in tick_rows}
    for e in es:
        r = t5_line(by.get(e["key"]), e["qty"], ctx["profile"], ctx["H"], tick_rows, paged=paged,
                    line={"unit_cost": e.get("line_cost"), "unit_price": e.get("line_price"), "key": e["key"]},
                    key=e["key"])
        detail = {"market": m, "tick": tick, **r["detail"]}
        f: dict[str, Any] = {"engine": "record", "checked_at": now, "source": src}
        if r["status"] == "error":
            n = int(_jl(e.get("detail"), {}).get("malformed") or 0) + 1
            detail["malformed"] = n
            f.update({"status": "unknowable", "basis": "unknowable", "why": "malformed"} if n >= 3
                     else {"next_check_at": later, **({} if e["status"] == "interim" else {"status": "error"})})
        elif r["status"] == "waiting":
            f.update(knowable_at=later, next_check_at=later, **({} if e["status"] == "interim" else {"status": "waiting"}))
            detail.update(malformed=0, empty=0)
        else:
            f.update({k: r[k] for k in ("status", "basis", "why", "value", "low", "high", "known_qty", "known_value")})
            f["caveats"] = r["caveats"]
            f["knowable_at"] = None
        f["detail"] = detail
        writes[e["business_id"]].append((e, f))


def _read_early(ctx: dict, now: float, writes: dict, failed: dict) -> None:
    base, m, tick, es = ctx["base"], ctx["m"], ctx["tick"], ctx["es"]
    try:
        payload = history.exchange_history(m, tick, base=None if base == config.T5MARKET_URL else base)
    except HTTPException:
        for e in es:
            d = _jl(e.get("detail"), {})
            if d.get("early"):
                continue
            n = int(d.get("early_tries") or 0) + 1
            writes[e["business_id"]].append((e, {"detail": {"early_tries": n}} if n < 3 else
                                                {"detail": {"early_tries": n, "early": "unread"},
                                                 "next_check_at": ctx["next"]}))
        return
    rows = payload.get("rows") if isinstance(payload, dict) else None
    by = {r.get("key"): r for r in rows if isinstance(r, dict)} if isinstance(rows, list) else {}
    for e in es:
        if _jl(e.get("detail"), {}).get("early"):
            continue
        r = by.get(e["key"])
        st = r.get("status") if isinstance(r, dict) else None
        if st in ("rejected", "unrecorded"):
            writes[e["business_id"]].append((e, {"note": W["early_rejected"], "next_check_at": ctx["next"],
                                                 "detail": {"early": "rejected", "market": m, "tick": tick}}))
        else:
            writes[e["business_id"]].append((e, {"next_check_at": ctx["next"],
                                                 "detail": {"early": st or "missing", "market": m, "tick": tick}}))



def _monitor(bid: str) -> dict | None:
    return db.q1("SELECT * FROM monitors WHERE business_id=? AND name=? AND kind=?", (bid, MONITOR, MONITOR_KIND))


def estimator_paused(b: dict | str) -> bool:
    """THE member's stop: the estimator's monitor is paused (Robots tab → Monitors)."""
    m = _monitor(b if isinstance(b, str) else b["id"])
    return bool(m and m["status"] == "paused")


def _script_file(b: dict, m: dict | None) -> bool:
    if not m or not (m.get("script") or "").strip():
        return False
    try:
        root = pathlib.Path(b["folder"]).resolve()
        p = (root / m["script"].split()[0]).resolve()
        return p.is_file() and root in p.parents
    except (OSError, ValueError):
        return False


def script_ready(b: dict, m: dict | None = None) -> bool:
    """An estimator exists: its monitor (kind estimate) is registered and its script file is there."""
    m = m if m is not None else _monitor(b["id"])
    return bool(m) and _script_file(b, m)


def waiting_for_login(b: dict) -> str | None:
    names = [n for n in _jl(_peek(b["id"]).get("login_names"), []) if isinstance(n, str) and n]
    by_name = f" OR t.vault_name IN ({','.join('?' * len(names))})" if names else ""
    r = db.q1("SELECT t.vault_name FROM tasks t LEFT JOIN runs r ON r.id=t.run_id WHERE t.business_id=? AND "
              "t.status='open' AND COALESCE(t.vault_name,'')!='' AND ((t.list='checklist' AND r.role=?)"
              f"{by_name}) ORDER BY t.id DESC LIMIT 1", (b["id"], ROLE, *names))
    return r["vault_name"] if r else None


STALE_SQL = ("FROM shadow_tracks s JOIN shadow_lines l ON l.track_id=s.id JOIN shadow_estimates e ON "
             "e.business_id=l.business_id AND e.key=l.key AND e.qty=l.qty WHERE s.business_id=? AND s.status IN "
             "('waiting','partial') AND e.status IN ('waiting','interim','error') AND e.knowable_at IS NOT NULL AND "
             "e.knowable_at<?")


def stale_deals(bid: str, now: float) -> list[dict]:
    return db.q(f"SELECT DISTINCT e.id, e.key, e.knowable_at {STALE_SQL} ORDER BY e.knowable_at, e.id LIMIT 20",
                (bid, now - STUCK_SCRIPT_S))


def no_figure_72h(bid: str, now: float) -> bool:
    """An old track for which every line actually reported pending."""
    return bool(db.q1(
        "SELECT s.id FROM shadow_tracks s JOIN shadow_lines l ON l.track_id=s.id "
        "JOIN shadow_estimates e ON e.business_id=l.business_id AND e.key=l.key AND e.qty=l.qty "
        "WHERE s.business_id=? AND s.engine='script' AND s.status IN ('waiting','failed') AND s.n_unknowable=0 "
        "AND s.created_at<? GROUP BY s.id HAVING COUNT(*)=s.n_lines AND "
        "MIN(e.checked_at IS NOT NULL AND e.status='waiting' AND e.why='robot' "
        "AND COALESCE(e.pending_since,e.checked_at)<?)=1 LIMIT 1", (bid, now - NO_FIGURE_S, now - NO_FIGURE_S)))


def _unchecked(bid: str, before: float) -> int:
    return db.q1(
        "SELECT COUNT(*) n FROM shadow_estimates e WHERE e.business_id=? AND e.status='waiting' "
        "AND e.checked_at IS NULL AND e.misses=0 AND e.created_at<? AND EXISTS ("
        "SELECT 1 FROM shadow_lines l JOIN shadow_tracks s ON s.id=l.track_id WHERE l.business_id=e.business_id "
        f"AND l.key=e.key AND l.qty=e.qty AND s.{LIVE_TRACK_SQL})", (bid, before))["n"]


def _coverage_repair(sb: dict) -> bool:
    """Only the legacy pending-repair lockout with evidence of a full page and old, unseen work."""
    if (sb.get("robot_kind") != "repair_pending" or not sb.get("robot_judged") or not sb.get("robot_at")
            or int(sb.get("robot_attempts") or 0) < 3):
        return False
    if sb.get("coverage_repair_at") == sb["robot_at"]:
        return True
    return (not sb.get("script_failures") and sb.get("last_due_at") is not None
            and len(_jl(sb.get("last_due_ids"), [])) == DUE_MAX and not _missed(sb)
            and bool(_unchecked(sb["business_id"], float(sb["robot_at"]) - NO_FIGURE_S)))


def _due_rows(bid: str, *, stopped: bool = False) -> list[dict]:
    tracks = "s.status!='placed'" if stopped else f"s.{LIVE_TRACK_SQL}"
    return db.q(
        "SELECT e.*, l.title l_title, l.unit_cost l_cost, l.unit_price l_price, l.url l_url, l.predicted l_pred, "
        "l.predicted_basis l_basis, "
        "s.trade_id s_trade, s.ended_at s_ended, s.created_at s_created, t.created_at t_created, t.meta t_meta, "
        "t.status t_status FROM shadow_estimates e JOIN shadow_business sb ON sb.business_id=e.business_id "
        "JOIN shadow_lines l ON l.business_id=e.business_id AND l.key=e.key AND l.qty=e.qty "
        "JOIN shadow_tracks s ON s.id=l.track_id JOIN trades t ON t.id=s.trade_id "
        f"WHERE e.business_id=? AND sb.engine='script' AND {tracks} AND e.status IN "
        "('waiting','interim','error') ORDER BY e.id", (bid,))


def due_items(bid: str, limit: int | None = DUE_MAX) -> tuple[list[dict], int]:
    """One item per deal."""
    now = time.time()
    from . import cleanup
    by: dict[int, dict] = {}
    for r in _due_rows(bid):
        meta = _jl(r["t_meta"], {})
        exp = meta.get("expired") if isinstance(meta.get("expired"), dict) else {}
        vu = cleanup.parse_ts(exp.get("valid_until")) if exp.get("valid_until") is not None else \
            cleanup.parse_ts(meta.get("valid_until"))
        it = by.get(r["id"])
        if it is None:
            last = None
            if r["status"] in ("interim", "error") or r["checked_at"]:
                last = {"basis": r["basis"] or None, "value": r["value"], "low": r["low"], "high": r["high"],
                        "final": False, "knowable_at": r["knowable_at"], "checked_at": r["checked_at"]}
            it = by[r["id"]] = {"id": r["id"], "key": r["key"], "title": r["l_title"], "qty": r["qty"],
                                "unit_cost": r["l_cost"], "unit_price": r["l_price"], "url": r["l_url"],
                                "predicted": r["l_pred"], "predicted_by": PREDICTED_BY.get(r["l_basis"], "p34"),
                                "portfolios": [], "proposed_at": r["t_created"],
                                "ended_at": r["s_ended"], "valid_until": vu, "status": r["status"], "last": last,
                                "knowable_at": r["knowable_at"], "_sort": r["s_ended"] or r["t_created"]}
        if r["s_trade"] not in it["portfolios"]:
            it["portfolios"].append(r["s_trade"])
        it["proposed_at"] = min(it["proposed_at"], r["t_created"])
        if r["s_ended"] is not None and (it["ended_at"] is None or r["s_ended"] < it["ended_at"]):
            it["ended_at"] = r["s_ended"]
        it["_sort"] = min(it["_sort"], r["s_ended"] or r["t_created"])

    def priority(item: dict) -> tuple:
        checked = (item["last"] or {}).get("checked_at")
        eta = item["knowable_at"]
        overdue = eta is not None and checked is not None and checked < eta <= now
        return (checked is not None, not overdue, checked or 0, item["_sort"], item["id"])

    items = sorted(by.values(), key=priority)
    for it in items:
        it.pop("_sort")
    if limit is None:
        return items, 0
    return items[:limit], max(0, len(items) - limit)


def _chain(rid: str | None) -> list[dict]:
    if not rid:
        return []
    first = db.q1("SELECT * FROM runs WHERE id=?", (rid,))
    if not first:
        return []
    out, seen, frontier = [first], {rid}, [rid]
    while frontier and len(out) < 10:
        kids = [k for k in db.q(f"SELECT * FROM runs WHERE parent_run IN ({','.join('?' * len(frontier))}) "
                                "ORDER BY created_at", frontier) if k["id"] not in seen]
        kids = kids[:10 - len(out)]
        out += kids
        seen |= {k["id"] for k in kids}
        frontier = [k["id"] for k in kids]
    return out


def _pending(b: dict, chain: list[dict]) -> tuple[bool, str]:
    if not chain:
        return False, ""
    if any(r["status"] in ("queued", "running") for r in chain):
        return True, "working"
    newest = max(chain, key=lambda r: float(r["created_at"] or 0))
    meta = _jl(newest.get("meta"), {})
    if newest["status"] == "stopped" and meta.get("limit_resume") and not any(r.get("parent_run") == newest["id"]
                                                                              for r in chain):
        return True, "limit"
    ids = {r["id"] for r in chain}
    side = ((db.business(b["id"]) or b).get("meta") or {}).get(orchestrator.UPSTREAM_SIDE)
    if isinstance(side, dict) and any(isinstance(e, dict) and e.get("run") in ids and e.get("at")
                                      for e in side.values()):
        return True, "outage"
    return False, ""


def chain_pending(b: dict, sb: dict | None = None) -> str:
    """'' or how our robot's chain is still pending (`_pending`) — while it is, nothing new is queued."""
    sb = sb or _peek(b["id"])
    if int(sb.get("robot_judged") if sb.get("robot_judged") is not None else 1) != 0 or not sb.get("robot_run_id"):
        return ""
    return _pending(b, _chain(sb["robot_run_id"]))[1]


def _headroom(bid: str) -> str | None:
    for key, spent in (("daily_llm_usd_per_business", safety.spent_today(bid)),
                       ("daily_llm_usd_total", safety.spent_today())):
        cap = _f(safety.setting(key)) or 0.0
        if cap > 0 and cap - spent < max(0.50, 0.25 * cap):
            return W["gate_headroom"].format(spent=safety.fmt_cost(spent), cap=safety.fmt_cost(cap))
    return None


def _main_waiting() -> bool:
    for r in db.q("SELECT * FROM runs WHERE kind='main' AND status='queued' ORDER BY created_at"):
        if r["business_id"] and db.q1("SELECT id FROM runs WHERE business_id=? AND kind='main' AND status='running' "
                                      "AND id!=? LIMIT 1", (r["business_id"], r["id"])):
            continue
        b = db.business(r["business_id"]) if r["business_id"] else None
        meta = _jl(r.get("meta"), {})
        if b and meta.get("member") and not b["started"]:
            b = {**b, "started": 1}
        from . import pacing
        if safety.allow("run", b, senior=bool(meta.get("senior")), member=pacing.is_member_run(r),
                        release=safety.held_at_cap(b))[0]:
            return True
    return False


def _robot_gate(b: dict, now: float, *, member: bool = False, sb: dict | None = None) -> str | None:
    """Why no estimator robot may be queued for `b` now (None: it may)."""
    from . import ops
    b = db.business(b["id"]) or b
    sb = sb or _peek(b["id"])
    if b.get("status") == "archived":
        return W["gate_archived"]
    if not flags.data_on(b):
        return W["gate_data_off"]
    if b.get("status") in ("budget", "resources"):
        return W["gate_budget"] if b["status"] == "budget" else W["gate_resources"]
    if (db.get_setting("budget_state", {}) or {}).get("paused"):
        return W["gate_budget_pause"]
    if not ops.work_allowed():
        return W["gate_machine"]
    if estimator_paused(b):
        return W["gate_paused"]
    ok, why = safety.allow("run", {**b, "started": 1} if member else b)
    if not ok:
        return why
    room = _headroom(b["id"])
    if room:
        return room
    how = chain_pending(b, sb)
    if how:
        return W["gate_working"] if how == "working" else W["gate_continue"].format(
            what=W["what_outage"] if how == "outage" else W["what_limit"])
    if not member and int(sb.get("robot_attempts") or 0) >= 3:
        return W["gate_attempts"]
    other = db.q1("SELECT r.id, o.market_id FROM runs r LEFT JOIN businesses o ON o.id=r.business_id WHERE r.role=? "
                  "AND r.status IN ('queued','running') AND r.business_id!=? LIMIT 1", (ROLE, b["id"]))
    if other:
        return W["gate_other_business"] if other["market_id"] == b.get("market_id") else W["gate_other"]
    if not member and _main_waiting():
        return W["gate_main"]
    if not member and sb.get("robot_at") and now - float(sb["robot_at"]) < 86400:
        return W["gate_today"].format(at=_utc(float(sb["robot_at"]) + 86400))
    return None


def _need(b: dict, sb: dict, now: float, m: dict | None) -> str | None:
    """setup | repair | repair_pending | repair_stale — the estimator needs a robot — or None."""
    if not m or not _script_file(b, m):
        return "setup"
    if m["status"] != "active":
        return None
    if int(sb.get("script_failures") or 0) >= 2:
        return "repair"
    if no_figure_72h(b["id"], now):
        return "repair_pending"
    if stale_deals(b["id"], now):
        return "repair_stale"
    return None


def ensure_estimator(b: dict, now: float | None = None, *, member: bool = False) -> tuple[str | None, str | None]:
    now = time.time() if now is None else now
    bid = b["id"]
    sb = _row(bid)
    if sb["engine"] != "script" or not _due_rows(bid):
        if sb["robot_held"]:
            _set(bid, robot_held="")
        return None, None
    m = _monitor(bid)
    if m and m["status"] == "paused":
        return None, W["gate_paused"]
    login = waiting_for_login(b)
    if login:
        return None, W["held_login"].format(name=login)
    kind = _need(b, sb, now, m)
    if member and not kind:
        kind = "repair" if script_ready(b, m) else "setup"
    if not kind:
        if sb["robot_held"]:
            _set(bid, robot_held="")
        return None, None
    why = _robot_gate(b, now, member=member, sb=sb)
    if why:
        _set(bid, robot_held=why[:300])
        return None, why
    title = W["title_setup"] if kind == "setup" else W["title_repair"]
    rid = orchestrator.queue_subtask(db.business(bid) or b, ROLE, title,
                                     _action_prompt(estimator_prompt(b, kind)), member=member, meta={"shadow": kind})
    if not rid:
        _set(bid, robot_held=W["gate_working"])
        return None, W["gate_working"]
    _set(bid, robot_run_id=rid, robot_kind=kind, robot_at=now, robot_judged=0, robot_held="",
         **({"robot_attempts": 0} if member else {}))
    events.emit("supervisor", W["queued_event"].format(kind=W["kind_" + kind]), business_id=bid, run_id=rid)
    return rid, None


def _action_prompt(text: str) -> str:
    from . import prompts
    return prompts.action_prompt(text, None)


def _stop_queued(now: float) -> list[str]:
    out = []
    pause = bool((db.get_setting("budget_state", {}) or {}).get("paused"))
    for r in db.q("SELECT * FROM runs WHERE role=? AND status='queued'", (ROLE,)):
        b = db.business(r["business_id"]) if r["business_id"] else None
        why = None
        if not b or not flags.data_on(b):
            why = W["stop_data_off"]
        elif b["status"] in ("budget", "resources"):
            why = W["stop_budget"]
        elif pause:
            why = W["stop_budget"]
        elif estimator_paused(b):
            why = W["stop_paused"]
        elif _peek(b["id"]).get("engine") != "script" or not _due_rows(b["id"]):
            why = W["stop_nothing"]
        elif _headroom(b["id"]):
            why = W["stop_headroom"]
        elif now - float(r["created_at"] or now) > QUEUE_MAX_S:
            why = W["stop_waited"]
        if why and codex_runner.stop_if_active(r["id"], why):
            out.append(r["id"])
            events.emit("supervisor", why, business_id=r["business_id"], run_id=r["id"])
    return out


def _missed(sb: dict) -> list[int]:
    if not sb.get("last_due_at"):
        return []
    ids = [int(i) for i in _jl(sb.get("last_due_ids"), []) if isinstance(i, int)]
    if not ids:
        return []
    unchecked = {r["id"] for r in _due_rows(sb["business_id"])
                 if r["checked_at"] is None or r["checked_at"] < sb["last_due_at"]}
    return [i for i in ids if i in unchecked]


def _app_stopped(bid: str, m: dict) -> bool:
    if "[stopped by the app:" not in (m.get("last_output") or ""):
        return False
    r = db.q1("SELECT outcome FROM ram_ops WHERE business_id=? AND kind='monitor' AND name=? "
              "ORDER BY ended_at DESC LIMIT 1", (bid, m["name"]))
    return not (r and r["outcome"] == "killed_cap")


def _health(b: dict, sb: dict, now: float) -> None:
    m = _monitor(b["id"])
    if not m or m["last_at"] is None or (sb["script_seen_at"] is not None and
                                         float(m["last_at"]) <= float(sb["script_seen_at"])):
        return
    code = m["last_exit"]
    if code in (-2, -3) or (code != 0 and _app_stopped(b["id"], m)):
        _set(b["id"], script_seen_at=m["last_at"])
        return
    due_now = bool(_due_rows(b["id"]))
    asked = sb["last_due_at"] is not None and (sb["script_seen_at"] is None or
                                               float(sb["last_due_at"]) > float(sb["script_seen_at"]))
    missed = _missed(sb) if sb["last_due_at"] is not None and float(sb["last_due_at"]) <= float(m["last_at"]) else []
    mask = _masker()
    if code == 0 and not missed and (asked or not due_now):
        if (asked and sb.get("coverage_repair_at") and _coverage_repair(sb)
                and sb["last_due_at"] <= (sb.get("last_report_at") or 0) <= m["last_at"]
                and not _jl(sb.get("last_report_errors"), []) and _jl(sb["last_due_ids"], [])
                and not any(r["status"] != "interim" for r in _due_rows(b["id"])
                            if r["created_at"] <= sb["last_due_at"])
                and not stale_deals(b["id"], now)):
            db.x("UPDATE shadow_business SET robot_attempts=0, robot_held='', coverage_repair_at=NULL "
                 "WHERE business_id=? AND robot_at=? AND robot_judged=1 AND robot_kind='repair_pending'",
                 (b["id"], sb["robot_at"]))
        _set(b["id"], script_seen_at=m["last_at"], script_failures=0, script_error="")
        return
    if code != 0:
        err = W["script_exit"].format(code=code, tail=mask(vault.redact(m["last_output"] or ""), 1500))
    elif missed:
        n_due = len(_jl(sb["last_due_ids"], []))
        err = W["script_missed"].format(n=len(missed), m=n_due, ids=", ".join(str(i) for i in missed[:20]))
    else:
        err = W["script_no_due"]
    with _tx() as conn:
        for i in missed:
            conn.execute("UPDATE shadow_estimates SET misses=misses+1, status=CASE WHEN misses+1>=3 THEN 'error' "
                         "ELSE status END, updated_at=? WHERE id=? AND status IN ('waiting','interim','error')",
                         (now, i))
        conn.execute("UPDATE shadow_business SET script_seen_at=?, script_failures=script_failures+1, script_error=?, "
                     "updated_at=? WHERE business_id=?", (m["last_at"], err[:1500], now, b["id"]))


def _healthy_after(b: dict, sb: dict, now: float) -> bool:
    m = _monitor(b["id"])
    if not m or m["status"] != "active" or not _script_file(b, m) or int(sb["script_failures"] or 0) != 0:
        return False
    if not sb["last_due_at"] or not sb["robot_at"] or float(sb["last_due_at"]) < float(sb["robot_at"]):
        return False
    if _missed(sb):
        return False
    if sb["robot_kind"] == "repair_stale" and stale_deals(b["id"], now):
        return False
    return not (sb["robot_kind"] == "repair_pending" and no_figure_72h(b["id"], now))


def _app_ended(run: dict) -> bool:
    meta = _jl(run.get("meta"), {})
    return bool(meta.get("upstream_error") or meta.get("budget_error") or "limit_resume" in meta or
                (run["status"] == "interrupted" and meta.get("app_stop") and not codex_runner.memory_stopped(run)))


def _judge(b: dict, sb: dict, now: float) -> None:
    if int(sb["robot_judged"] or 0) == 1 or not sb["robot_run_id"]:
        return
    chain = _chain(sb["robot_run_id"])
    if not chain:
        _set(b["id"], robot_judged=1)
        return
    pending, how = _pending(b, chain)
    newest = max(chain, key=lambda r: float(r["created_at"] or 0))
    if pending and (how == "working" or now - float(newest["ended_at"] or newest["created_at"] or now) <= 86400):
        return
    ran = [r for r in chain if r["started_at"]]
    if not ran or _app_ended(max(ran, key=lambda r: float(r["created_at"] or 0))):
        _set(b["id"], robot_judged=1)
        return
    if _healthy_after(b, sb, now):
        _set(b["id"], robot_judged=1, robot_attempts=0)
    else:
        _set(b["id"], robot_judged=1, robot_attempts=int(sb["robot_attempts"] or 0) + 1)


def _pull(b: dict, now: float) -> bool:
    m = _monitor(b["id"])
    if not m or m["status"] != "active" or f"monitors:{m['id']}" in scheduler_scripts._running:
        return False
    sb = _peek(b["id"])
    if sb.get("script_failures") or (_engine_state(sb, now) == "failed" and not _coverage_repair(sb)):
        return False
    if m["last_at"] is not None and now - float(m["last_at"]) < PULL_GAP_S:
        return False
    if m["next_at"] is not None and float(m["next_at"]) <= now:
        return False
    handed = {i for i in _jl(sb.get("last_due_ids"), []) if isinstance(i, int)} if sb.get("last_due_at") else set()
    if not any(r["checked_at"] is None and r["id"] not in handed and float(r["created_at"]) < now - PULL_AFTER_S
               for r in _due_rows(b["id"])):
        return False
    db.x("UPDATE monitors SET next_at=? WHERE id=? AND status='active'", (now, m["id"]))
    return True


def estimator_prompt(b: dict, kind: str = "setup") -> str:
    """The estimator robot's task (setup, repair, repair_pending)."""
    items, more = due_items(b["id"], 20)
    total = len(items) + more
    lines = []
    for it in items:
        bits = [f"`{it['id']}` `{it['key']}`" + (f" — {it['title'][:80]}" if it["title"] else ""),
                f"{it['qty']:g} × {_money(it['unit_cost'])}" if it["unit_cost"] is not None else f"qty {it['qty']:g}",
                W["due_pred"][it["predicted_by"]].format(x=_money(it["predicted"])) if it["predicted"] is not None
                else "no prediction",
                f"proposed {_utc(it['proposed_at'])}"]
        if it["valid_until"]:
            bits.append(f"could be placed until {_utc(it['valid_until'])}")
        lines.append("- " + ", ".join(bits))
    waiting = "\n".join(lines) or "- (none right now — `hcb estimate due` lists them as they come)"
    if more:
        waiting += f"\n- … and {more} more (`hcb estimate due`)"
    text = PROMPT.format(n=total, waiting=waiting, path=SCRIPT_PATH, every=EVERY_DEFAULT // 60)
    if kind in ("repair", "repair_pending", "repair_stale"):
        sb = _peek(b["id"])
        m = _monitor(b["id"]) or {}
        mask = _masker()
        if kind == "repair_pending":
            fix = W["repair_pending"].format(note=mask(_common_note(b["id"]), 160) or "no note")
        elif kind == "repair_stale":
            deals = stale_deals(b["id"], time.time())
            fix = W["repair_stale"].format(deals="; ".join(f"`{d['id']}` `{d['key']}` (knowable around "
                                                           f"{_utc(d['knowable_at'])})" for d in deals) or "none now")
        else:
            errs = "; ".join(str(e) for e in _jl(sb.get("last_report_errors"), [])[:10]) or "none"
            fix = W["repair_failed"].format(exit=m.get("last_exit"), tail=mask(vault.redact(m.get("last_output") or ""),
                                                                                   2000) or "(none)",
                                            errors=errs, missed=", ".join(str(i) for i in _missed(sb)[:20]) or "none",
                                            why=mask(sb.get("script_error"), 600) or "—")
        text = W["repair_head"] + "\n\n" + fix + "\n\n" + text
    return text


def _common_note(bid: str) -> str:
    r = db.q1("SELECT note, COUNT(*) n FROM shadow_estimates WHERE business_id=? AND status='waiting' AND why='robot' "
              "AND note!='' GROUP BY note ORDER BY n DESC LIMIT 1", (bid,))
    return r["note"] if r else ""



BASES = ("exact", "bound", "band", "pending", "unknowable")
REPORT_FIELDS = ("id", "key", "basis", "final", "value", "low", "high", "knowable_at", "caveats", "source", "note")
REPORT_EXAMPLE = {"lines": [
    {"id": 41, "key": "EXAMPLE_ITEM-20261008-0007", "basis": "band", "final": False,
     "low": -38.5, "high": 12.0, "value": -9.0, "knowable_at": "2026-10-22T06:00:00Z",
     "source": "the market's public sales graph, 30 days", "caveats": [
         "Liquidity: 1-2 sales a day at this price; 4 units would have needed about 3 days to sell",
         "Competition: 11 other offers at or below our price", "Fees included: 5% sale fee"]},
    {"id": 42, "basis": "pending", "final": False, "note": "no sale of this title in the last 7 days yet"},
    {"id": 43, "basis": "unknowable", "final": True, "note": "the market publishes no price for it any more",
     "caveats": ["No public price or sales data for this title since 2026-10-09"]}]}


def _num_ok(v: Any) -> bool:
    return isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(float(v))


def report_shape_errors(entries: Any) -> list[str]:
    """The report's shape (pure: fields, types, ranges — no database): every problem at once, each prefixed `lines[i]`, never quoting a value the robot sent (field names and rules only)."""
    from . import cleanup
    if not isinstance(entries, list) or len(entries) > REPORT_MAX:
        return [f"lines: a list of at most {REPORT_MAX} entries ({{\"lines\": [...]}})"]
    errs: list[str] = []
    first: dict[int, int] = {}
    for i, x in enumerate(entries):
        p = f"lines[{i}]"
        if not isinstance(x, dict):
            errs.append(f"{p}: an object {{id, basis, final, …}}")
            continue
        extra = [k for k in x if k not in REPORT_FIELDS]
        if extra:
            errs.append(f"{p}: {_n(len(extra), 'field')} that a report entry does not have (its fields: "
                        f"{', '.join(REPORT_FIELDS)})")
        rid = x.get("id")
        if not isinstance(rid, int) or isinstance(rid, bool):
            errs.append(f"{p}.id: required — the deal's id from `hcb estimate due` (a whole number)")
        elif rid in first:
            errs.append(f"{p}.id: the same deal as lines[{first[rid]}] — report each deal once")
        else:
            first[rid] = i
        if "key" in x and not isinstance(x["key"], str):
            errs.append(f"{p}.key: text (optional; when given, the deal's key)")
        basis = x.get("basis")
        if basis not in BASES:
            errs.append(f"{p}.basis: one of {' | '.join(BASES)}")
        fin = x.get("final")
        if not isinstance(fin, bool):
            errs.append(f"{p}.final: required, true or false")
        elif basis in ("exact", "unknowable") and not fin:
            errs.append(f"{p}.final: {basis} is always final (true)")
        elif basis == "pending" and fin:
            errs.append(f"{p}.final: pending is never final (false)")
        nums = {}
        for f in ("value", "low", "high"):
            if f in x and x[f] is not None:
                if not _num_ok(x[f]):
                    errs.append(f"{p}.{f}: a finite number, in the market's money, net of every fee")
                else:
                    nums[f] = float(x[f])
        v, lo, hi = nums.get("value"), nums.get("low"), nums.get("high")
        if basis == "exact":
            if v is None:
                errs.append(f"{p}.value: required for exact — what this very deal made, per the market's record")
            for f, y in (("low", lo), ("high", hi)):
                if y is not None and v is not None and abs(y - v) > 1e-9:
                    errs.append(f"{p}.{f}: leave it out for exact, or equal to value")
        elif basis == "band":
            if lo is None or hi is None:
                errs.append(f"{p}: band needs both low and high")
        elif basis == "bound":
            if lo is None and hi is None:
                errs.append(f"{p}: bound needs low or high (a floor or a ceiling)")
        elif basis in ("pending", "unknowable"):
            if any(f in x and x[f] is not None for f in ("value", "low", "high")):
                errs.append(f"{p}: {basis} carries no value, low or high")
        if basis in ("band", "bound"):
            if lo is not None and hi is not None and lo > hi:
                errs.append(f"{p}: low is above high")
            if v is not None and ((lo is not None and v < lo - 1e-9) or (hi is not None and v > hi + 1e-9)):
                errs.append(f"{p}.value: must lie within low..high")
        figure = basis in ("exact", "band", "bound")
        if "knowable_at" in x and x["knowable_at"] is not None and cleanup.parse_ts(x["knowable_at"]) is None:
            errs.append(f"{p}.knowable_at: an ISO 8601 time (2026-10-22T06:00:00Z) or unix seconds")
        elif figure and fin is False and x.get("knowable_at") is None:
            errs.append(f"{p}.knowable_at: required for an estimate that is not final yet — when it will be")
        cav = x.get("caveats")
        if basis != "pending" or cav is not None:
            if not isinstance(cav, list) or not 1 <= len(cav) <= 6 or \
                    not all(isinstance(c, str) and 3 <= len(c.strip()) <= 300 for c in cav):
                errs.append(f"{p}.caveats: 1 to 6 texts of 3 to 300 characters (liquidity, competition, whether the "
                            "member could have paid in time, fees included or not, trade locks)"
                            + ("" if basis != "pending" else " — or leave them out for pending"))
        src = x.get("source")
        if src is not None and (not isinstance(src, str) or len(src) > 200):
            errs.append(f"{p}.source: text of at most 200 characters")
        elif figure and not (isinstance(src, str) and src.strip()):
            errs.append(f"{p}.source: required with a figure — where it comes from")
        note = x.get("note")
        if basis == "pending":
            if not isinstance(note, str) or not 3 <= len(note.strip()) <= 300:
                errs.append(f"{p}.note: required for pending, 3 to 300 characters — why nothing can be said yet")
        elif note is not None and (not isinstance(note, str) or len(note) > 500):
            errs.append(f"{p}.note: text of at most 500 characters")
    return errs


def _report_entries(body: dict) -> Any:
    rep = body.get("report") if "report" in body else body
    if isinstance(rep, dict):
        rep = rep.get("lines")
    return rep


def validate_report(b: dict, entries: Any, now: float) -> tuple[list[str], dict[int, str]]:
    from . import cleanup
    errs = report_shape_errors(entries)
    skipped: dict[int, str] = {}
    if not isinstance(entries, list) or not entries or len(entries) > REPORT_MAX:
        return errs, skipped
    ids = [x["id"] for x in entries if isinstance(x, dict) and isinstance(x.get("id"), int)
           and not isinstance(x.get("id"), bool)]
    rows = {r["id"]: r for r in db.q(f"SELECT * FROM shadow_estimates WHERE business_id=? AND id IN "
                                     f"({','.join('?' * len(ids))})", (b["id"], *ids))} if ids else {}
    due = {}
    for r in _due_rows(b["id"], stopped=True):
        d = due.setdefault(r["id"], {"cost": r["l_cost"], "price": r["l_price"], "start": r["t_created"],
                                     "end": r["s_ended"] or r["t_created"]})
        d["start"] = min(d["start"], r["t_created"])
        d["end"] = max(d["end"], r["s_ended"] or r["t_created"])
    vals = secretscan.own_values()
    for i, x in enumerate(entries):
        if not isinstance(x, dict) or not isinstance(x.get("id"), int) or isinstance(x.get("id"), bool):
            continue
        p = f"lines[{i}]"
        r = rows.get(x["id"])
        if r and r["status"] in ("final", "unknowable"):
            skipped[r["id"]] = W["report_skip_final"].format(p=p, id=r["id"],
                                                             at=_utc(r["final_at"] or r["updated_at"]))
            continue
        if r and r["id"] not in due and db.q1("SELECT id FROM shadow_lines WHERE business_id=? AND key=? AND qty=? "
                                              "LIMIT 1", (b["id"], r["key"], r["qty"])):
            skipped[r["id"]] = W["report_skip_gone"].format(p=p, id=r["id"])
            continue
        if not r or r["id"] not in due:
            errs.append(f"{p}.id: not a deal this business's estimator reports now — `hcb estimate due` lists them")
            continue
        if isinstance(x.get("key"), str) and x["key"] != r["key"]:
            errs.append(f"{p}.key: not this deal's key (deal {r['id']} is `{r['key']}`)")
        d = due[r["id"]]
        lim = 10 * float(r["qty"]) * max(_f(d["cost"]) or 0.0, _f(d["price"]) or 0.0, 1.0) + 100
        for f in ("value", "low", "high"):
            if _num_ok(x.get(f)) and abs(float(x[f])) > lim:
                errs.append(f"{p}.{f}: beyond what {r['qty']:g} units of this deal could make or lose "
                            f"(±{_money(lim)}) — cents for dollars?")
        ka = cleanup.parse_ts(x.get("knowable_at")) if x.get("knowable_at") is not None else None
        if ka is not None and not (float(d["start"]) <= ka <= float(d["end"]) + KNOWABLE_MAX_DAYS * 86400):
            errs.append(f"{p}.knowable_at: between the portfolio's proposal ({_utc(d['start'])}) and "
                        f"{KNOWABLE_MAX_DAYS} days after it ended ({_utc(float(d['end']) + KNOWABLE_MAX_DAYS * 86400)})")
        texts = [("source", x.get("source")), ("note", x.get("note"))] + \
            [(f"caveats[{j}]", c) for j, c in enumerate(x.get("caveats") or []) if isinstance(c, str)]
        for f, t in texts:
            if isinstance(t, str) and t:
                why = secretscan.refusal(t, f"{p}.{f}", values=vals)
                if why:
                    errs.append(why)
    return errs, skipped


def _caller(ctx: dict, b: dict) -> tuple[bool, bool]:
    """(the estimator script — `X-HCB-Script: monitors:estimate_unplaced` on the business's scheduler run, the estimator robot — a run of role `estimator`)."""
    r = db.q1("SELECT kind, role FROM runs WHERE id=? AND business_id=?", (ctx.get("run_id"), b["id"])) \
        if ctx.get("run_id") else None
    return (bool(r) and r["kind"] == "scheduler" and ctx.get("script") == SCRIPT_ID,
            bool(r) and r["role"] == ROLE)


_due_pages: collections.OrderedDict = collections.OrderedDict()
_due_lock = threading.Lock()


def _due_page(bid: str, ctx: dict, script: bool, cursor: str | None, now: float) -> tuple[list, int, str | None]:
    items, _ = due_items(bid, None)
    scope = (bid, ctx.get("run_id"), script)
    with _due_lock:
        sb = _peek(bid)
        start = now
        handed = []
        if cursor is not None:
            saved = _due_pages.get(scope)
            if (not saved or cursor != saved[0] or now - saved[1] > 900
                    or (script and sb["last_due_at"] != saved[1])):
                msg = "Invalid or expired estimate cursor. Start again with `hcb estimate due`."
                raise HTTPException(409, {"errors": [msg]})
            _, start, remaining = saved
            live = {it["id"]: it for it in items}
            items = [live[i] for i in remaining if i in live]
            if script:
                handed = _jl(sb["last_due_ids"], [])
        page, rest = items[:DUE_MAX], items[DUE_MAX:]
        if script:
            handed.extend(it["id"] for it in page)
            mark = {"coverage_repair_at": sb["robot_at"]} if cursor is None and _coverage_repair(sb) else {}
            _set(bid, last_due_at=start, last_due_ids=db.jdump(handed), **mark)
        _due_pages.pop(scope, None)
        token = None
        if rest:
            token = secrets.token_urlsafe(20)
            _due_pages[scope] = (token, start, tuple(it["id"] for it in rest))
            if len(_due_pages) > 64:
                _due_pages.popitem(last=False)
        return page, len(rest), token


def _cmd_due(ctx: dict, body: dict) -> dict:
    from .agent_api import _b
    b = _b(ctx)
    now = time.time()
    sb = _row(b["id"])
    rules, example = W["report_rules"], REPORT_EXAMPLE
    if sb["engine"] != "script":
        how = W["due_record"] if sb["engine"] == "market_record" else W["due_unresolved"]
        return {"ok": True, "engine": sb["engine"], "now": now, "items": [], "more": 0, "how": how, "rules": rules,
                "example": example}
    script, _ = _caller(ctx, b)
    items, more, cursor = _due_page(b["id"], ctx, script, body.get("cursor"), now)
    return {"ok": True, "engine": "script", "now": now, "items": items, "more": more, "next_cursor": cursor,
            "how": W["due_how"] if items else W["due_none"], "rules": rules, "example": example}


def _cmd_report(ctx: dict, body: dict) -> dict:
    from .agent_api import Bad, _b, _emit
    b = _b(ctx)
    script, robot = _caller(ctx, b)
    if not (script or robot):
        raise HTTPException(409, {"errors": [W["report_who"]]})
    now = time.time()
    entries = _report_entries(body)
    errs, skipped = validate_report(b, entries, now)
    if errs:
        _set(b["id"], last_report_at=now, last_report_errors=db.jdump(errs[:20]))
        raise Bad(errs)
    from . import cleanup
    counts = collections.Counter()
    entries = [x for x in entries if x["id"] not in skipped]
    rows = {r["id"]: r for r in db.q(f"SELECT * FROM shadow_estimates WHERE id IN ({','.join('?' * len(entries))})",
                                     [x["id"] for x in entries])} if entries else {}
    with _tx() as conn:
        for x in entries:
            basis, fin = x["basis"], x["final"]
            f: dict[str, Any] = {"engine": "script", "checked_at": now, "misses": 0,
                                 "caveats": [c.strip() for c in x.get("caveats") or []],
                                 "source": (x.get("source") or "").strip(), "note": (x.get("note") or "").strip()}
            ka = cleanup.parse_ts(x.get("knowable_at")) if x.get("knowable_at") is not None else None
            if basis == "pending":
                prev = rows[x["id"]]
                since = (prev.get("pending_since") or prev["checked_at"]) if prev["why"] == "robot" else None
                f.update(status="waiting", basis="", why="robot", value=None, low=None, high=None, knowable_at=ka,
                         pending_since=since or now)
                counts["pending"] += 1
            elif basis == "unknowable":
                f.update(status="unknowable", basis="unknowable", why="robot", value=None, low=None, high=None)
                counts["unknowable"] += 1
            else:
                v, lo, hi = (_f(x.get(k)) for k in ("value", "low", "high"))
                if basis == "exact":
                    lo = hi = v
                f.update(status="final" if fin else "interim", basis=basis, why="", value=v, low=lo, high=hi,
                         knowable_at=None if fin else ka)
                counts["final" if fin else "interim"] += 1
            if basis != "pending":
                f["pending_since"] = None
            _est_write(conn, rows[x["id"]], f, now)
        conn.execute("UPDATE shadow_business SET last_report_at=?, last_report_errors='[]', updated_at=? "
                     "WHERE business_id=?", (now, now, b["id"]))
    if _refresh_tracks(b["id"], now):
        events.state(b["id"], "portfolios")
    sb = _peek(b["id"])
    if script and (sb["last_due_at"] or 0) > (sb["script_seen_at"] or 0):
        missing = _missed(sb)
    else:
        missing = sorted({it["id"] for it in due_items(b["id"])[0]} - {x["id"] for x in entries})
    n_fin = counts["final"] + counts["unknowable"]
    _emit(ctx, "tool", f"estimates reported: {_n(len(entries), 'deal')} ({n_fin} final)")
    tracks = []
    eng = _engine_ctx(b, None, now, any_track=True)
    mask = _masker()
    keys = sorted({r["key"] for r in rows.values()})
    for tr in db.q("SELECT DISTINCT s.* FROM shadow_tracks s JOIN shadow_lines l ON l.track_id=s.id WHERE "
                   f"s.business_id=? AND l.key IN ({','.join('?' * len(keys))}) ORDER BY s.id", (b["id"], *keys)) \
            if keys else []:
        tracks.append({"id": tr["id"], "trade_id": tr["trade_id"], "status": tr["status"],
                       "headline": headline(tr, _jl(tr["totals"], {}), eng, now, mask)})
    warnings = list(skipped.values())[:20]
    if missing:
        warnings.append(W["report_missing"].format(n=len(missing), ids=", ".join(str(i) for i in missing[:20])))
    return {"ok": True, "stored": "applied" if entries else "unchanged", "final": counts["final"],
            "interim": counts["interim"], "unknowable": counts["unknowable"], "pending": counts["pending"],
            "tracks": tracks, "warnings": warnings}


def _cmd_script(ctx: dict, body: dict) -> dict:
    from .agent_api import Bad, _b, _emit
    b = _b(ctx)
    if not _caller(ctx, b)[1]:
        raise HTTPException(409, {"errors": [W["script_who"]]})
    errs = []
    path = str(body.get("path") or "").strip()
    root = pathlib.Path(b["folder"]).resolve()
    full = None
    if not path:
        errs.append("path: required — the script's path in the business folder (monitors/estimate_unplaced.py)")
    elif path.startswith(("/", "~")) or pathlib.PurePath(path).is_absolute():
        errs.append("path: relative to the business folder (monitors/estimate_unplaced.py)")
    else:
        full = (root / path).resolve()
        if root not in full.parents:
            errs.append("path: must stay inside the business folder")
        elif not path.endswith(".py"):
            errs.append("path: a Python script (.py)")
        elif not full.is_file():
            errs.append("path: no such file in the business folder — write it first")
    every = body.get("every")
    minutes = float(EVERY_DEFAULT)
    if every not in (None, ""):
        got = scheduler_scripts.parse_every(every)
        if not got or got <= 0:
            errs.append("every: e.g. 6h, 12h, 1d (from 6 hours to 7 days)")
        else:
            minutes = float(min(max(got, EVERY_MIN), EVERY_MAX))
    if errs:
        raise Bad(errs)
    rel = full.relative_to(root).as_posix()
    now = time.time()
    db.x("INSERT INTO monitors(business_id,name,kind,every_minutes,script,prompt,status,next_at,created_at) "
         "VALUES(?,?,?,?,?,NULL,'active',?,?) ON CONFLICT(business_id,name) DO UPDATE SET kind=?, "
         "script=excluded.script, every_minutes=excluded.every_minutes, prompt=NULL, "
         "status=CASE WHEN monitors.status='paused' THEN 'paused' ELSE 'active' END",
         (b["id"], MONITOR, MONITOR_KIND, minutes, rel, now + minutes * 60, now, MONITOR_KIND))
    m = _monitor(b["id"])
    _set(b["id"], monitor_id=m["id"])
    events.state(b["id"], "monitors")
    _emit(ctx, "tool", f"estimator script registered: {rel} every {minutes / 60:g} h")
    if m["status"] == "paused":
        return {"ok": True, "paused": True, "said": W["script_paused"]}
    t0 = time.time()
    code, out = scheduler_scripts.run_script(b, "monitors", m)
    sb = _peek(b["id"])
    asked = bool(sb["last_due_at"]) and float(sb["last_due_at"]) >= t0
    due = [int(i) for i in _jl(sb["last_due_ids"], [])] if asked else []
    missing = _missed(sb) if asked else []
    unasked = 0 if asked else len({r["id"] for r in _due_rows(b["id"])})
    hint = W["hint_ok"] if code == 0 and not missing and due else W["hint_no_due"] if code == 0 and not due else ""
    if code == -2:
        hint = W["hint_running"]
    elif code == -3:
        hint = W["hint_memory"]
    elif code == -1 and "timed out" in (out or ""):
        hint = W["hint_timeout"]
    elif code != 0:
        hint = W["hint_exit"]
    elif missing:
        hint = W["hint_missing"]
    elif unasked:
        hint = W["hint_not_asked"].format(deals=_n(unasked, "deal") + (" is" if unasked == 1 else " are"))
    elif not asked:
        hint = W["hint_no_due_unasked"]
    return {"ok": code == 0 and not missing and not unasked, "exit": code, "output": vault.redact(out or "")[-3000:],
            "due": len(due), "reported": len(due) - len(missing), "missing": missing[:20], "hint": hint}


def _cmd_engine(ctx: dict, body: dict) -> dict:
    from .agent_api import Bad, _b, _emit
    b = _b(ctx)
    if not _caller(ctx, b)[1]:
        raise HTTPException(409, {"errors": [W["engine_who"]]})
    base, why = origin(body.get("record"), declared=True)
    if not base:
        raise Bad([f"record: {why}"])
    cls, words, checked = probe(base, _tracked_t5(b["id"]))
    if cls != "ok":
        raise Bad([f"record: {_masker()(words, 300)}" + (W["engine_retry"] if cls in ("network", "wait") else "")])
    now = time.time()
    _set(b["id"], engine="market_record", engine_at=now, base_url=base, base_how="declared by the robot",
         base_verified_at=now, probe_at=now, probe_error="", probe_tries=0, net_errors=0, net_error="",
         net_error_since=None)
    db.x("UPDATE shadow_estimates SET next_check_at=NULL WHERE business_id=? AND status IN "
         "('waiting','interim','error')", (b["id"],))
    _emit(ctx, "tool", f"estimates: the app reads {_host(base)}'s public record itself from now on")
    kick()
    events.state(b["id"], "portfolios")
    return {"ok": True, "engine": "market_record", "base": base, "checked": checked}



ESTIMATOR_COMMANDS = frozenset({
    "estimate_due", "estimate_report", "estimate_script", "estimate_engine",
    "whoami", "context", "progress", "note", "notes", "done", "blocked",
    "trade_list", "position_list", "menu_show", "schedule_show", "monitor_list", "collector_list", "checklist_list",
    "memory_show", "skill_list", "status_schema", "p34_status", "p34_result", "p34_models",
    "datagw", "web_search", "web_fetch", "ram_acquire", "ram_attach", "ram_release", "ram_cancel", "ram_status",
    "vault_get", "vault_list", "vault_request", "browser",
    "login_show"})
RESERVED_MONITOR = "the estimator's monitor — `hcb estimate script` registers it; only the member pauses it"
ESTIMATOR_ONLY = ("the estimator robot and its script only estimate portfolios the member did not place: `hcb {cmd}` is "
                  "not theirs. They never submit P34 fits, change menus, the schedule or parameters, propose, commit or "
                  "report trades or positions, register monitors, hand the browser to the member or ask the member. "
                  "End with `hcb done --summary` saying what you would need.")


def _is_estimator(ctx: dict) -> bool:
    """The caller is the estimator: its script (`X-HCB-Script: monitors:estimate_unplaced`) or its robot (a run of role `estimator`)."""
    if ctx.get("script") == SCRIPT_ID:
        return True
    if ctx.get("run_id"):
        r = db.q1("SELECT role FROM runs WHERE id=?", (ctx["run_id"],))
        return bool(r) and r["role"] == ROLE
    return False


def note_call(cmd: str, body: dict, ctx: dict) -> None:
    if cmd != "vault_request" or not ctx.get("business_id"):
        return
    name = str((body or {}).get("name") or "").strip()
    if not name or name.startswith("__") or not _is_estimator(ctx):
        return
    bid = ctx["business_id"]
    names = [n for n in _jl(_row(bid).get("login_names"), []) if isinstance(n, str) and n and n != name]
    _set(bid, login_names=db.jdump((names + [name])[-10:]))


def command_refusal(cmd: str, body: dict, ctx: dict) -> str | None:
    if cmd in ("monitor_add", "monitor_remove") and str((body or {}).get("name") or "").strip() == MONITOR:
        return RESERVED_MONITOR
    if cmd in ESTIMATOR_COMMANDS and not (cmd == "browser" and (body or {}).get("cmd") == "handoff"):
        return None
    if _is_estimator(ctx):
        name = cmd.replace("_", " ") + (" handoff" if cmd == "browser" else "")
        return ESTIMATOR_ONLY.format(cmd=name)
    return None


def register_agent_commands() -> None:
    """`hcb estimate …` (app.py calls it once, after every module is imported)."""
    from .agent_api import handler
    for name, fn in (("estimate_due", _cmd_due), ("estimate_report", _cmd_report), ("estimate_script", _cmd_script),
                     ("estimate_engine", _cmd_engine)):
        handler(name)(fn)



WHY = {
    "rejected": ("The market never executed this deal, so it never recorded what it would have made.",
                 "{n} never executed by the market"),
    "unrecorded": ("The market did not record this session.", "{n} in a session the market did not record"),
    "no_row": ("The market's record of session {m} #{tick} has no such deal.", "{n} missing from the market's record"),
    "retention": ("The market no longer serves session {m} #{tick}.", "{n} in sessions the market no longer serves"),
    "qty_range": ("The market records whole quantities from 1 to {max_qty} only.",
                  "{n} at a quantity the market does not record"),
    "no_outcome": ("Observed, but the market published no outcome for this quantity.", "{n} with no published outcome"),
    "malformed": ("The market's record for this session could not be read.", "{n} whose record could not be read"),
    "not_session": ("Not a session deal of this market.", "{n} not session deals of this market"),
    "robot": ("{note}", "{n} the estimator says cannot be estimated"),
}

W = {
    "caveat_record_1": "A recorded market outcome, not a trade you made: your units would have competed for the same "
                       "buyers.",
    "caveat_record_2": "Assumes you paid during the session at the quoted cost — the cart was valid only until the "
                       "session closed.",
    "caveat_record_3": "Net of the market's per-unit fee, holding costs, surcharges and write-offs; your account's "
                       "monthly fee is not included.",
    "caveat_sponsored": "P34's sponsor allowance may have cut the model's pick before it reached you (it keeps the "
                        "lowest-profit picks): this judges the portfolio you were offered.",
    "caveat_mock": "P34's prediction came from a practice (mock) fit — compare with care.",
    "caveat_local": "The prediction came from the app's local naive model, not P34 — it judges that model, not P34's "
                    "picks.",
    "caveat_pro_rata_local": "Tracked at {whose} ({label}); for a reduced quantity the local model's "
                             "prediction is scaled down pro rata — an estimate, not the model's own figure.",
    "caveat_pro_rata": "Tracked at {whose} ({label}); for a reduced quantity P34's prediction is scaled down "
                       "pro rata — an estimate, not P34's own figure.",
    "caveat_size_unread": "The size chosen for this portfolio could not be read; the full portfolio is tracked.",
    "caveat_full_placed_part": "You placed only part of this portfolio — its positions hold only that part. "
                               "This follows every line of the full portfolio for comparison, so it is not counted in "
                               "what unplaced portfolios would have made.",
    "caveat_bound": "{key}: the market sold out at {k} units — {q} units would have made between {lo} and {hi} (fees "
                    "as published on {as_of}); whether more would have sold cannot be known.",
    "caveat_script": "The estimator's method: {source}",
    "early_rejected": "The market did not execute this deal — it records outcomes only for deals it executed; this "
                      "most likely stays unknown.",
    "part_line": "The first {k:g} of {q:g} units would have made {v} (recorded); the rest cannot be known — it sold out.",
    "probe_3": "{host} did not answer 3 probes ({words})",
    "probe_none": "no address of this market publishes a record the app can read",
    "gate_archived": "the business is archived",
    "gate_data_off": "DATA is off for this business",
    "gate_budget": "the business waits for its budget",
    "gate_resources": "the business waits for the machine's resources",
    "gate_budget_pause": "robots are paused for the budget (Settings)",
    "gate_machine": "the machine's resources are exhausted",
    "gate_paused": "you paused the estimator (Robots tab → Monitors) — resume it there first",
    "gate_headroom": "the daily robot spend is near its limit ({spent} of {cap})",
    "gate_working": "a robot is at work on the estimator now",
    "gate_continue": "the estimator robot waits to continue after {what}",
    "what_outage": "the model provider's outage",
    "what_limit": "the robot spend limit",
    "gate_other": "another market's estimator is being written — one at a time on this machine",
    "gate_other_business": "another business's estimator is being written — one at a time on this machine",
    "gate_main": "a trading robot waits for a robot slot — the estimator waits for it",
    "gate_today": "a robot already worked on the estimator today — next try after {at}",
    "gate_attempts": "3 robot attempts did not leave a working estimator — press “Ask a robot to try again”",
    "held_login": "waiting for the member's {name} login (Checklist)",
    "title_setup": "Estimator · write the estimating script",
    "title_repair": "Estimator · repair the estimating script",
    "queued_event": "a robot is queued to {kind} — what the portfolios not placed would have made",
    "kind_setup": "write this market's estimator script", "kind_repair": "repair the estimator script",
    "kind_repair_pending": "repair the estimator script (it only answered “pending” for 3 days)",
    "kind_repair_stale": "repair the estimator script (deals past the time it said they would be known are not final)",
    "stuck_nothing": "the estimator needs no robot now — its script reports these deals at its next run",
    "stop_data_off": "estimator robot not started: DATA is off for this business",
    "stop_budget": "estimator robot not started: robots wait for the budget or the machine",
    "stop_paused": "estimator robot not started: the member paused the estimator",
    "stop_nothing": "estimator robot not started: nothing is left for it to estimate (the tracks were stopped, or the "
                    "market's record reads them)",
    "stop_headroom": "estimator robot not started: the daily robot spend is near its limit",
    "stop_waited": "estimator robot not started: it waited 12 hours for a robot slot — tried again tomorrow",
    "script_exit": "exit {code}: {tail}",
    "script_missed": "did not report {n} of {m} due deals (ids {ids})",
    "script_no_due": "it did not ask `hcb estimate due` for the deals to report",
    "repair_head": "REPAIR the estimator script `monitors/estimate_unplaced.py` — fix the script; do not rewrite what "
                   "works.",
    "repair_failed": "Its last run: exit {exit}; what went wrong: {why}\nIts output (the end):\n{tail}\nThe errors of its "
                     "last `hcb estimate report`: {errors}\nDue deals it did not report: {missed}",
    "repair_pending": "For 3 days every item was reported `pending` (most often: “{note}”): find a method, or report "
                      "`unknowable` with why.",
    "repair_stale": "These deals are more than 2 days past the time your script said they would be known, and are "
                    "still not final: {deals}. Make the script report each deal final once that time has passed "
                    "(`exact`, `band` or `bound` with \"final\": true) or `unknowable` with why — never `interim` or "
                    "`pending` past its `knowable_at`.",
    "due_record": "The app reads this market's public record itself — nothing to estimate here.",
    "due_unresolved": "The app is still finding out how this market can be estimated — nothing to report yet.",
    "due_how": "Use `hcb estimate due --all` or follow `next_cursor` with `--cursor`. Use only returned IDs. "
               "Report EVERY item in batches of at most 500. Pipe {\"lines\": [...]} into `hcb estimate report` on stdin, or `--file "
               "\"$TMPDIR/estimates.json\"` — never a file in the business folder. `rules` says what each entry needs; "
               "`example` is a valid report.",
    "due_pred": {"p34": "P34 predicted {x}", "robot": "the robot expected {x} (no P34 fit)",
                 "local": "the app's local model (not P34) predicted {x}"},
    "due_none": "Nothing is due now — nothing to report: exit 0 (an empty report, {\"lines\": []}, is accepted too and "
                "changes nothing).",
    "report_rules": ("One entry per item: `id` (from this list), `basis`, `final`, and: exact — `value` (the market "
                     "recorded this very deal's outcome; final true); band — `low` and `high` (money net of every fee, "
                     "from price and sales data; final only once the deal's horizon has passed, before that final "
                     "false with `knowable_at` — once that time has passed, report it final or unknowable); bound "
                     "— `low` and/or `high`; pending — nothing to say yet: a `note` "
                     "(final false); unknowable — why, in `note` (final true). Every entry but pending needs 1 to 6 "
                     "`caveats` (liquidity: would ≥ qty units have sold; competition for the same buyers; whether the "
                     "member could have paid in time; fees included or not; trade locks), and a figure needs its "
                     "`source`. A final estimate never changes. Never a position, never P34 history."),
    "report_who": "only the estimator reports estimates (its script, or its robot)",
    "report_missing": "{n} due deals not in this report (ids {ids}) — report every item `hcb estimate due` lists",
    "report_skip_final": "{p}: deal {id} is final since {at} — a final estimate never changes: skipped",
    "report_skip_gone": "{p}: deal {id} is no longer due (its portfolio was placed after all, or the market's record "
                        "reads it now) — skipped",
    "script_who": "only the estimator robot registers the estimator script",
    "engine_who": "only the estimator robot declares a market's record",
    "engine_retry": " — the exchange did not answer: try again in a few minutes",
    "script_paused": "The member paused the estimator (Robots tab → Monitors): your script is registered but not run. "
                     "End with `hcb done --summary …`.",
    "hint_ok": "Every due deal was reported — the app runs it on its schedule from now on.",
    "hint_no_due": "It ran; no deal was due — the app runs it on its schedule from now on.",
    "hint_not_asked": "it never called `hcb estimate due` — {deals} due: make it call `hcb estimate due` first and "
                      "report every item it lists, then run `hcb estimate script` again",
    "hint_no_due_unasked": "It ran; nothing is due now — but it never called `hcb estimate due`: make it call that "
                           "first on every run, or it will miss the deals to come.",
    "hint_running": "it is running right now — check again in a minute",
    "hint_memory": "waiting for memory — the app runs it at its turn; check `hcb estimate due` later",
    "hint_timeout": "it ran past 15 minutes — make it lighter (the app stops a monitor at 900 s; `hcb` itself waits "
                    "900 s)",
    "hint_exit": "it failed — read its output, fix it and run `hcb estimate script` again",
    "hint_missing": "it did not report every due deal — fix it until `missing` is empty",
    "eng_off_data": "Paused — DATA is off for this business: nothing is checked until you switch it on.",
    "eng_off_archived": "Archived — nothing is checked until you unarchive the business.",
    "eng_off_budget": "Waiting — the business waits for its budget: nothing is checked meanwhile.",
    "eng_off_resources": "Waiting — the machine's resources are exhausted: nothing is checked meanwhile.",
    "eng_none": "Nothing to track yet: no portfolio of this business ended unplaced.",
    "eng_none_some": "Nothing tracked yet — nothing is checked until a portfolio is tracked.",
    "eng_record": "From {host}'s public record — the app reads it itself: no robot, no cost.",
    "eng_record_failing": "{host}'s record has not answered since {at}: {error}.",
    "eng_record_failed": "{host}'s record has not answered for 2 days: {error}.",
    "eng_unresolved": "The app is finding out how this market can be estimated.",
    "eng_unresolved_net": " The record did not answer at the last try; the app tries again within the hour.",
    "eng_queued": "A robot writes this market's estimator first — queued (one run, at most once a day).",
    "eng_running": "A robot is writing this market's estimator now.",
    "eng_continue": "The estimator robot continues after {what}.",
    "eng_ok": "The estimator script (`monitors/estimate_unplaced.py`) checks every {every} without AI — {last}.",
    "eng_failing": "The estimator script failed at its last run ({error}); a robot repairs it — at most once a day.",
    "eng_login": "Waiting for your {name} login: the estimator asked for it on the Checklist (save it on the Vault "
                 "page) — until then it cannot estimate.",
    "eng_paused": "You paused the estimator (Robots tab → Monitors): nothing is estimated and no robot works on it "
                  "until you resume it.",
    "eng_held": "Waiting: {why}.",
    "eng_needs": "This market needs an estimator script: a robot writes it at the app's next check (one run, at most "
                 "once a day).",
    "eng_failed": "The robot could not set up an estimator in 3 tries: “{summary}”.",
    "eng_failed_nosummary": "The robot could not set up an estimator in 3 tries.",
    "eng_failed_idle": "No portfolio you track waits for an estimate now: once one does, you can ask a robot to try "
                       "again here.",
    "eng_robot_said": "The estimator robot's last words: “{summary}”",
    "retry_label": "Ask a robot to try again", "retry_label_record": "Try the record again",
    "retry_tip": "A robot tries once more to write or repair this market's estimator — one paid run",
    "retry_tip_record": "The app reads the market's record again now — no robot, no cost",
    "retry_confirm": "A robot tries once more to set up this market's estimator — one run of about 5–20 minutes, "
                     "typically {cost}. Ask it?",
    "h_none_unplaced": "Not tracked. Each day the app tracks the largest portfolio not placed; track this one to see "
                       "what it would have made.",
    "h_none_unplaced_off": "Not tracked. Track it to see what it would have made.",
    "h_none_ready": "If you do not place it, the app can show what it would have made.",
    "h_wait_record": "Waiting for {host} to settle session {m} #{tick} — knowable around {at}.",
    "h_wait_record_soon": "Waiting for {host}'s record — the app reads it at its next check.",
    "h_wait_script": "Waiting for the estimator — {words}",
    "h_wait_pending": "Waiting for the estimator: {note} ({c} of {lines}).",
    "h_partial": "So far {k} of {lines} known: {figure} ({pk}); {w} still waiting{eta}.",
    "h_partial_part": "So far {part}; {w} still waiting{eta}.",
    "h_interim": "Estimate so far: {figure} for {i} of {lines} — final after {at}. The estimator's estimate from "
                 "{source}.",
    "h_exact_record": "Would have made {v} — the market's recorded outcome for {which} ({pk}).",
    "h_exact_script": "Would have made {v} on {which} — exact, per the estimator ({source}) ({pk}).",
    "h_range": "Would have made {figure} on {which} — {how} ({pk}).",
    "h_range_record": "a range from the market's record: some deals sold out",
    "h_range_script": "the estimator's band",
    "part_words": "{p} partly recorded: {their} first {q:g} of {of:g} units made {v}; the rest cannot be known — "
                  "{they} sold out",
    "h_unknowable_rejected": "Cannot be known: the market executed none of these {n} deals, so it never recorded what "
                             "they would have made. {pp}.",
    "h_unknowable_rejected_1": "Cannot be known: the market never executed this deal, so it never recorded what it "
                               "would have made. {pp}.",
    "h_unknowable": "Cannot be known: {why}. {pp}.",
    "h_failed": "Not estimated: {words}",
    "h_stopped": "Not tracked any more — {who} stopped it {at}; what was known is kept.",
    "h_placed": "Placed after all — its positions show what it makes.",
    "sfx_early": " {r} of {n} lines were not executed by the market and will most likely stay unknown.",
    "sfx_early_1": " The market did not execute this deal — it will most likely stay unknown.",
    "sfx_net": " The record could not be read at the last try ({error}); the app tries again around {at}.",
    "sfx_part": " {p} more {lines} partly recorded: their first {q:g} of {of:g} units made {v}; the rest cannot be known "
                "— they sold out.",
    "sfx_unknowable": " {u} {lines} cannot be known ({why}); {pk_all} for the whole portfolio.",
    "pk_p34": "P34 predicted {x} for {them}", "pk_robot": "the robot expected {x} for {them} (no P34 fit)",
    "pk_local": "the app's local model, not P34, predicted {x} for {them}",
    "pp_p34": "P34 predicted {x}", "pp_robot": "The robot expected {x} (no P34 fit)",
    "pp_local": "The app's local model, not P34, predicted {x}",
    "pa_p34": "P34 predicted {x}", "pa_robot": "the robot expected {x}", "pa_local": "the app's local model predicted {x}",
    "title": "What it would have made",
    "aria": "What it would have made — portfolio #{tid}",
    "card_link": "Go to its card", "card_link_tip": "Show this portfolio's card on the Portfolios tab",
    "close": "Close", "close_tip": "Close this window",
    "status": {"waiting": "Waiting", "partial": "Partly known", "estimated": "Estimated", "unknowable": "Cannot be known",
               "failed": "Not estimated", "stopped": "Not tracked", "placed": "Placed"},
    "status_known": "Known",
    "status_interim": "Not known yet",
    "chip": {"estimated": "ok", "partial": "waiting", "waiting": "waiting", "failed": "attention",
             "unknowable": "idle", "stopped": "idle", "placed": "idle"},
    "track_label": "Track what it would have made", "track_label_ready": "Track it if not placed",
    "track_tip": "Follow what this portfolio would have made at the market — an estimate; nothing is bought",
    "track_again": "Track again", "track_again_tip": "Follow it again — what was known is kept",
    "track_full": "Also track the full portfolio ({n} lines)",
    "track_full_tip": "Also follow every line of the portfolio, not only {whose}",
    "stop_label": "Stop tracking", "stop_tip": "Stop following what it would have made — what is known is kept",
    "stop_confirm": "Stop tracking what portfolio #{tid} would have made? What is known is kept; you can track it "
                    "again.",
    "confirm_script": "{market} has no estimator yet: a robot writes one first — one run of about 5–20 minutes, "
                      "typically {cost}, at most once a day. Its script then checks without AI, every 6 hours. Track "
                      "portfolio #{tid}?",
    "confirm_probing": "The app first checks whether {market} publishes a record it can read itself (no cost). If it "
                       "does not, a robot writes an estimator — one run of about 5–20 minutes, typically {cost}, at "
                       "most once a day. Track portfolio #{tid}?",
    "confirm_paused": "You paused the estimator (Robots tab → Monitors): portfolio #{tid} is tracked, but nothing is "
                      "estimated and no robot works on it until you resume it there. Track it?",
    "confirm_failed": "3 robot attempts did not set up {market}'s estimator: portfolio #{tid} is tracked, but no robot "
                      "runs until you press “Ask a robot to try again” on the Portfolios tab. Track it?",
    "confirm_login": "The estimator waits for your {name} login (Checklist): nothing is estimated until you save it on "
                     "the Vault page. If {market}'s estimator is still missing then, a robot writes it — one run of "
                     "about 5–20 minutes, typically {cost}, at most once a day. Track portfolio #{tid}?",
    "refuse_archived": "“{name}” is archived — unarchive it first",
    "refuse_nokey": "Portfolio #{tid} has no line with a market key — nothing to look up",
    "refuse_placed": "Portfolio #{tid} is placed — its positions show what it makes; nothing to estimate",
    "refuse_max": f"{ACTIVE_MAX} portfolios are tracked in this business — stop tracking one first",
    "refuse_full": "variant: portfolio #{tid} has no size chosen — its tracked lines are already the full portfolio",
    "agent_track": "Only the member chooses more portfolios to estimate (the Portfolios tab): {who} may stop tracking one "
                   "or lower the number tracked a day — a track can start a paid robot run.",
    "agent_raise": "Only the member raises how many unplaced portfolios are tracked a day (the Portfolios tab): {who} "
                   "may lower it, never raise it — a track can start a paid robot run.",
    "agent_retry": "Only the member asks a robot to try again — it starts a paid robot run",
    "not_failed": "Nothing to try again: the estimator is not failed",
    "retry_nothing_due": "Nothing to estimate now: no portfolio you track waits for an estimate — track one, then ask "
                         "again",
    "said_record": "Tracking what portfolio #{tid} would have made — the app reads {host}'s record once the session "
                   "settles{eta}.",
    "said_probing": "Tracking what portfolio #{tid} would have made — the app first checks whether {market} publishes "
                    "a record it can read itself; if not, a robot writes an estimator (one run, at most once a day).",
    "said_script_ok": "Tracking what portfolio #{tid} would have made — its estimator script checks it at its next run "
                      "(within 6 hours).",
    "said_script_new": "Tracking what portfolio #{tid} would have made — a robot writes this market's estimator first "
                       "(one run, at most once a day); estimates follow within hours.",
    "said_script_held": "Tracking what portfolio #{tid} would have made — {why}.",
    "said_script_failed": "Tracking what portfolio #{tid} would have made — 3 robot attempts did not set up this "
                          "market's estimator: no robot runs until you press “Ask a robot to try again” on the "
                          "Portfolios tab.",
    "said_unresolved": "Tracking what portfolio #{tid} would have made — the app is finding out how this market can be "
                       "estimated.",
    "said_unchanged": "Tracking what portfolio #{tid} would have made",
    "said_stop": "No longer tracked — what was known is kept",
    "said_retry": "A robot tries again to set up the estimator (queued)",
    "said_retry_record": "The app reads the market's record again at its next check",
    "said_per_day_on": "Saved — from the next daily pick ({at}) the app tracks the {what} of each day",
    "said_per_day_off": "Saved — no portfolio is tracked automatically any more; the ones already tracked go on",
    "ev_track": "{who} tracks portfolio #{tid} (what it would have made)",
    "ev_stop": "{who} stopped tracking portfolio #{tid} (what it would have made)",
    "ev_per_day": "{who} set unplaced portfolios tracked a day to {n}",
    "ev_retry": "{who} asked a robot to try the estimator again",
    "why_daily": "Tracked automatically — the largest portfolio not placed on {day} (UTC)",
    "why_daily_rank": "Tracked automatically — the {rank} largest portfolio not placed on {day} (UTC)",
    "why_member": "Tracked by {who}",
    "why_size": " — at {whose} ({label})",
    "why_full": " — the full portfolio ({n} lines)",
    "source_record": "From {host}'s public record of session {m} #{tick}",
    "source_script": "The estimator's estimate: {source}",
    "checked": "Last checked {at}",
    "knowable": "Knowable around {at}",
    "pred_p34": "P34's prediction", "pred_robot": "the robot's figure (no P34 fit)",
    "pred_local": "the app's local model's prediction (not P34)",
    "size_label": "At {whose}: {label}",
    "size_member": "the size you chose",
    "size_app": "the size the app applied for your budget (autopilot)",
    "size_risk": "the size the app applied by your order size rule (Risk tab)",
    "full_label": "The full portfolio ({n} lines)",
    "cov": "{k} of {lines} known", "cov_part": " · {p} partly recorded", "cov_u": " · {u} cannot be known",
    "cov_w": " · {w} waiting", "cov_merged": " · {m} lines of the same item counted as one order",
    "lines": "Lines ({n})",
    "columns": {"key": "Key", "qty": "Qty", "predicted": "Predicted", "value": "Would have made",
                "basis": "How we know"},
    "pl_p34": "P34", "pl_pro_rata": "P34, pro rata for {q:g} of {of:g}", "pl_none": "the robot's figure (no P34 fit)",
    "pl_none_pro_rata": "the robot's figure (no P34 fit), pro rata for {q:g} of {of:g}",
    "pl_local": "the local model", "pl_local_pro_rata": "the local model, pro rata for {q:g} of {of:g}",
    "basis_record": {"exact": "recorded by the market", "bound": "a range from the market's record",
                     "part": "partly recorded", "unknowable": "cannot be known", "": "waiting"},
    "basis_script": {"exact": "exact, per the estimator ({source})", "bound": "the estimator's bound",
                     "band": "the estimator's band", "unknowable": "cannot be known, per the estimator",
                     "": "waiting", "interim": "estimate so far"},
    "line_status": {"waiting": "waiting", "interim": "estimate so far", "final": "final", "unknowable": "cannot be known",
                    "error": "could not be read — tried again"},
    "line_waiting_record": "Waiting for the market's record of this session.",
    "line_waiting_script": "Waiting for the estimator.",
    "line_error": "The last check could not read it — the app tries again.",
    "tab_title": "What unplaced portfolios would have made",
    "tab_label": "Unplaced portfolios tracked: {n} · {figure}",
    "tab_label_none": "Unplaced portfolios: none tracked yet",
    "fig_value": "would have made ~{v} (estimate)", "fig_range": "would have made {r} (estimate)",
    "fig_exact": "would have made {v}",
    "fig_value_range": "would have made ~{v} (estimate; {r})",
    "fig_none": "nothing known yet",
    "about": "Each day (UTC) the app tracks the largest portfolio of that day you did not place — expired, discarded or "
             "not placed after all; largest by P34's predicted profit, at its chosen size when it has one — and "
             "shows what it would have made at the market. Track any other one from its card. Nothing is bought, and "
             "none of it goes into P34's history.",
    "about_off": "Only the portfolios you track are followed — “Track automatically” is off. Track one you did not "
                 "place (expired, discarded or not placed after all) from its card, and the app shows what it would "
                 "have made at the market. Nothing is bought, and none of it goes into P34's history.",
    "about_many": "Each day (UTC) the app tracks the {n} largest portfolios of that day you did not place — expired, "
                  "discarded or not placed after all; largest by P34's predicted profit, at its chosen size when it "
                  "has one — and shows what they would have made at the market. Track any other one from its card. "
                  "Nothing is bought, and none of it goes into P34's history.",
    "empty_label": "Nothing tracked yet",
    "empty_text": "Nothing tracked yet — no portfolio of this business ended unplaced so far. Each day (UTC) the app "
                  "will track the largest one not placed; you can change how many above.",
    "empty_text_off": "Nothing tracked yet — no portfolio of this business ended unplaced so far. “Track "
                      "automatically” is off: track one from its card once it ended unplaced, or change it above.",
    "empty_text_many": "Nothing tracked yet — no portfolio of this business ended unplaced so far. Each day (UTC) the "
                       "app will track the {n} largest not placed; you can change how many above.",
    "empty_off": "{n} ended unplaced; none is tracked — “Track automatically” is off. Track one from its card to see "
                 "what it would have made.",
    "empty_held": "{n} ended unplaced; none is tracked yet — nothing is picked while {why}.",
    "empty_soon": "{n} ended unplaced; none is tracked yet — the app's next check (within minutes) tracks the largest "
                  "of each day.",
    "empty_later": "{n} ended unplaced; none is tracked — the daily pick looks back {days} days at most and tracks the "
                   "largest of each closed UTC day (the next at {at}); one that ended earlier, expired with the archive "
                   "or has no market key is never picked. Track one from its card to see what it would have made.",
    "setting_title": "Track automatically",
    "setting_off": "Off — only the ones you track", "setting_one": "1 a day — the largest one not placed",
    "setting_many": "{n} a day — the largest ones not placed",
    "setting_tip": "From the next daily pick on; the ones already tracked go on.",
    "setting_save": "Save", "setting_save_tip": "Save how many portfolios not placed the app tracks each day",
    "setting_agent": "Your agent may lower it, never raise it.",
    "next_pick": "Next daily pick: {at} — today's portfolios not placed so far: {n}.",
    "next_pick_off": "No daily pick: “Track automatically” is off — only the portfolios you track are followed.",
    "next_pick_held": "No daily pick while {why} — once it is back, the days missed are picked (the last {days} at "
                      "most).",
    "more_label": "and {n} more tracked", "more_action": "Show all", "more_tip": "List every tracked portfolio",
    "open": "Show", "open_tip": "Show what this portfolio would have made, line by line",
    "origin_daily": "the app's daily pick for {day}", "origin_member": "tracked by {who}",
    "sum_known": "On {which}: would have made {figure} — {pred} {x} for {those}.",
    "sum_pred": {"p34": "P34 predicted", "robot": "the robot expected", "local": "the local model predicted"},
    "sum_pred_who": {"p34": "P34", "robot": "the robot where no P34 fit", "local": "the app's local model"},
    "sum_pred_many": "predicted ({who})",
    "sum_part": "{p} more {lines} partly recorded: their first {q:g} of {of:g} units made {v}.",
    "sum_unknowable": "{u} {lines} can never be known ({why})",
    "sum_waiting": "{w} {verb} for {whom}{eta}",
    "sum_nothing": "Nothing is known yet.",
    "pos_label": "Unplaced portfolios tracked: {n} · {figure}",
    "pos_label_all": "Unplaced portfolios tracked: {n} in {b} · {figure}",
    "pos_text": "What portfolios you did not place would have made at the market — an estimate, never a position. "
                "Each one is on its business's Portfolios tab.",
    "dg_new_daily": "Portfolio #{tid} (not placed) is tracked — the app's daily pick for {day}",
    "dg_new_member": "Portfolio #{tid} (not placed) is tracked — by {who}",
    "dg_line": "Portfolio #{tid} (not placed): {text}",
}

PROMPT = """Portfolios the member did NOT place (expired, discarded, or not placed after all) are tracked for what they
would have made — an estimate for the member, to learn whether P34's picks pay before risking money. It is never a
position and never history for P34. This market has no public outcome record the app can read itself, so you write
ONE script that estimates them; the app then runs it on its schedule without you.

Waiting now ({n} deals; `hcb estimate due --all` lists every one):
{waiting}

1. Write `{path}`. Each run, use `hcb estimate due --all` to fetch every page. Never infer IDs. For EVERY item
   report one entry in batches of at most 500 by piping the JSON
   `{{"lines": [...]}}` into `hcb estimate report` on stdin (or `--file "$TMPDIR/estimates.json"` — never a file in
   the business folder) — basis `exact` (the market recorded this very deal's outcome; final), `band` (low/high in
   money net of every fee, from price and sales data; final only once the deal's horizon has passed, before that
   `final: false` with `knowable_at` — once that time has passed, report it final or `unknowable`), `bound` (only a
   floor or a ceiling is known), `pending` (nothing to say yet: a note) or `unknowable` (why). Every entry but
   `pending` needs caveats — liquidity (would ≥ qty units have sold), competition for the same buyers, whether the
   member could have paid in time (the cart's validity), fees included or not, trade locks — and a figure needs its
   source. Exit 0 only when the report was accepted. When `hcb estimate due` lists nothing, exit 0 (an empty
   report is accepted too). The script must finish within 10 minutes (the app stops a monitor at 15).
2. Use the market's public API or the data this business already collects (data/raw/…) first. Only when the market
   has no usable public data, log in with the member's Vault entry: `hcb vault get NAME` (read only, audited, as the
   positions monitor does) or the browser (`hcb browser open URL`, `hcb browser type SEL --vault NAME`). No login
   stored → `hcb vault request NAME --kind login|api_key --why "…" --url …` once, report the items `pending`
   ("waiting for the member's login"), and say so in your summary.
3. Register and test: `hcb estimate script --path {path} --every {every}h` runs it once now and tells you what it
   reported and what it missed; fix it until every due item is reported.
4. If this market serves a t5market-style history (`/api/v1/markets/{{m}}/history` rows with `profit_curve`), declare it
   instead: `hcb estimate engine --record https://<host>` — the app reads it itself.

Never (the app refuses these for you and your script): submit P34 fits, change menus, the schedule, parameters or the
decision line item, propose, commit, cancel or report trades or positions, register or remove other monitors or
collectors, hand the browser to the member (`hcb browser handoff`), ask the member (`hcb ask`) or read the member's
answers (`hcb answers` — they are the trading robot's). Also never write estimates into data/menus.*, data/sales.* or
any P34 table, place, pay, bid or list anything, or print a secret. End with `hcb done --summary` saying what you
would need — the member reads it on the Portfolios tab. Keep it light (AGENTS.md rule 11): no whole-table reads."""


def cost_words() -> str:
    lo, hi = ESTIMATOR_COST
    if account.llm_provider() == "byok":
        return f"about ${lo:.2f}–${hi:.2f} on your own DeepSeek key"
    return f"about {lo:.2f}–{hi:.2f} credits"


def _figure(v: Any, lo: Any, hi: Any) -> str:
    if v is not None:
        return _money(v)
    if lo is not None and hi is not None:
        return f"between {_money(lo)} and {_money(hi)}"
    if lo is not None:
        return f"at least {_money(lo)}"
    if hi is not None:
        return f"at most {_money(hi)}"
    return "—"


def _range_part(v: Any, lo: Any, hi: Any) -> str:
    """The range around a value, in words — '' when there is none beyond the value itself (an exact figure)."""
    near = lambda x: x is None or abs(float(x) - float(v)) <= 1e-9
    if lo is not None and hi is not None:
        return "" if near(lo) and near(hi) else f"between {_money(lo)} and {_money(hi)}"
    if lo is not None:
        return f"at least {_money(lo)}"
    if hi is not None:
        return f"at most {_money(hi)}"
    return ""


def _span(v: Any, lo: Any, hi: Any) -> str:
    if v is None:
        return _figure(None, lo, hi)
    part = _range_part(v, lo, hi)
    return f"~{_money(v)} ({part})" if part else _money(v)


def _reason_words(reasons: dict, mask: Callable, notes: list | None = None) -> str:
    out = []
    for why, n in sorted(reasons.items(), key=lambda kv: -kv[1]):
        out.append(WHY.get(why, WHY["robot"])[1].format(n=n))
    return ", ".join(out)


def _which(k: int, n: int) -> str:
    """The lines a final figure covers: `the only line`, `all n lines` or `k of n lines`."""
    if k == n:
        return "the only line" if n == 1 else f"all {n} lines"
    return f"{k} of {n} lines"


def _ordinal(n: int) -> str:
    return {1: "", 2: "second", 3: "third", 4: "fourth", 5: "fifth"}.get(n, f"{n}th")


def _engine_ctx(b: dict, sb: dict | None = None, now: float | None = None, *, any_track: bool | None = None) -> dict:
    now = time.time() if now is None else now
    sb = sb or _peek(b["id"])
    mask = _masker()
    kind = sb.get("engine") or ""
    host = _host(sb["base_url"]) if sb.get("base_url") else ""
    m = _monitor(b["id"])
    out: dict[str, Any] = {"kind": kind, "state": "waiting", "label": "", "text": "", "host": host,
                           "monitor": None, "robot": None, "action": None, "failed_words": "",
                           "net_error": mask(sb.get("net_error"), 200), "net_retry_at": None, "words": ""}
    if m:
        out["monitor"] = {"name": m["name"], "every_minutes": m["every_minutes"], "last_at": m["last_at"],
                          "last_exit": m["last_exit"], "status": m["status"]}
    chain = _chain(sb.get("robot_run_id"))
    newest = max(chain, key=lambda r: float(r["created_at"] or 0)) if chain else None
    if newest:
        out["robot"] = {"run_id": newest["id"], "status": newest["status"], "at": sb.get("robot_at"),
                        "summary": mask(newest.get("summary"), 200)}
    if sb.get("net_error_since"):
        nxt = db.q1("SELECT MIN(next_check_at) t FROM shadow_estimates WHERE business_id=? AND status IN "
                    "('waiting','interim','error')", (b["id"],))
        out["net_retry_at"] = (nxt or {}).get("t")
    if any_track is None:
        any_track = bool(db.q1("SELECT id FROM shadow_tracks WHERE business_id=? LIMIT 1", (b["id"],)))
    paused = bool(m and m["status"] == "paused")
    if kind == "market_record" and _engine_state(sb, now) == "failed":
        out["failed_words"] = W["eng_record_failed"].format(host=host, error=out["net_error"]).rstrip(".")
    elif kind == "script" and not paused and int(sb.get("robot_attempts") or 0) >= 3:
        summ = (out["robot"] or {}).get("summary") or ""
        out["failed_words"] = (W["eng_failed"].format(summary=summ) if summ else W["eng_failed_nosummary"]).rstrip(".")

    def put(state: str, label: str, text: str = "") -> dict:
        said = (out["robot"] or {}).get("summary") if kind == "script" and state not in ("failed", "off") else ""
        out.update(state=state, label=label, text=text or (W["eng_robot_said"].format(summary=said) if said else ""))
        out["words"] = label[:1].lower() + label[1:] if label else ""
        return out
    if b.get("status") == "archived":
        return put("off", W["eng_off_archived"])
    if not flags.data_on(b):
        return put("off", W["eng_off_data"])
    if b.get("status") in ("budget", "resources"):
        return put("off", W["eng_off_budget"] if b["status"] == "budget" else W["eng_off_resources"])
    if not any_track:
        some = db.q1("SELECT id FROM trades WHERE business_id=? AND (status IN ('expired','reverted') OR "
                     "(status='cancelled' AND committed_at IS NULL)) LIMIT 1", (b["id"],))
        return put("none", W["eng_none_some"] if some else W["eng_none"])
    if kind == "market_record":
        if out["failed_words"]:
            out["action"] = {"op": "retry", "label": W["retry_label_record"], "tip": W["retry_tip_record"],
                             "confirm": None}
            return put("failed", W["eng_record_failed"].format(host=host, error=out["net_error"]))
        if sb.get("net_error_since"):
            return put("failing", W["eng_record_failing"].format(host=host, at=_utc(sb["net_error_since"]),
                                                                 error=out["net_error"]))
        return put("ok", W["eng_record"].format(host=host))
    if kind != "script":
        tries = int(sb.get("probe_tries") or 0)
        return put("waiting", W["eng_unresolved"] + (W["eng_unresolved_net"] if 1 <= tries < 3 else ""),
                   mask(sb.get("probe_error"), 200))
    if paused:
        return put("paused", W["eng_paused"])
    if out["failed_words"]:
        summ = (out["robot"] or {}).get("summary") or ""
        due = bool(_due_rows(b["id"]))
        if due:
            out["action"] = {"op": "retry", "label": W["retry_label"], "tip": W["retry_tip"],
                             "confirm": W["retry_confirm"].format(cost=cost_words())}
        return put("failed", W["eng_failed"].format(summary=summ) if summ else W["eng_failed_nosummary"],
                   "" if due else W["eng_failed_idle"])
    login = waiting_for_login(b)
    if login:
        return put("login", W["eng_login"].format(name=login))
    how = chain_pending(b, sb)
    if how == "working":
        running = bool(newest and newest["status"] == "running")
        return put("writing", W["eng_running"] if running else W["eng_queued"])
    if how:
        return put("writing", W["eng_continue"].format(what=W["what_outage"] if how == "outage" else W["what_limit"]))
    ready = script_ready(b, m)
    if ready and int(sb.get("script_failures") or 0) == 0:
        every = float(m["every_minutes"] or EVERY_DEFAULT)
        last = f"last run {_utc(m['last_at'])}" if m["last_at"] else "it has not run yet"
        return put("ok", W["eng_ok"].format(every=f"{every / 60:g} h", last=last))
    if ready:
        return put("failing", W["eng_failing"].format(error=mask(sb.get("script_error"), 200) or "no output"))
    if sb.get("robot_held"):
        return put("held", W["eng_held"].format(why=sb["robot_held"]))
    return put("held", W["eng_needs"])


def _pk(tr: dict, x: Any, kind: str = "pk", *, one: bool = False) -> str:
    by = tr.get("predicted_by") if tr.get("predicted_by") in ("robot", "local") else "p34"
    return W[f"{kind}_{by}"].format(x=_money(x or 0.0), them="it" if one else "them")


def headline(tr: dict, tot: dict, eng: dict, now: float, mask: Callable) -> str:
    st = tr["status"]
    cov = tot.get("coverage") or {}
    n = int(cov.get("lines") or tr.get("n_lines") or 0)
    k, p, u, w = (int(cov.get(x) or 0) for x in ("known", "part", "unknowable", "waiting"))
    fin = tot.get("final") or {}
    part = tot.get("part") or {}
    pk = _pk(tr, tr.get("predicted_known") if tr.get("predicted_known") is not None else fin.get("predicted"),
             one=k == 1)
    record = eng.get("kind") == "market_record" or "record" in (tot.get("engines") or [])
    if st == "placed":
        return W["h_placed"]
    if st == "stopped":
        return W["h_stopped"].format(who=tr.get("stopped_by") or "the member", at=_utc(tr.get("stopped_at")))
    if st == "failed":
        words = eng.get("failed_words") or eng.get("words") or "the estimator failed"
        return W["h_failed"].format(words=words.rstrip(".")) + "."
    reasons = tot.get("reasons") or {}

    def sfx_part() -> str:
        if not p:
            return ""
        return W["sfx_part"].format(p=p, lines="line" if p == 1 else "lines", q=part.get("qty") or 0,
                                    of=part.get("of_qty") or 0, v=_money(part.get("value")))

    def part_only() -> str:
        one = p == 1
        return W["part_words"].format(p=_n(p, "line"), their="its" if one else "their", they="it" if one else "they",
                                      q=part.get("qty") or 0, of=part.get("of_qty") or 0, v=_money(part.get("value")))

    def sfx_u() -> str:
        if not u:
            return ""
        return W["sfx_unknowable"].format(u=u, lines="line" if u == 1 else "lines",
                                          why=_reason_words(reasons, mask), pk_all=_pk(tr, tr.get("predicted"), "pa"))
    if st == "unknowable":
        pp = _pk(tr, tr.get("predicted"), "pp")
        if record and set(reasons) == {"rejected"}:
            return W["h_unknowable_rejected_1" if n == 1 else "h_unknowable_rejected"].format(n=n, pp=pp)
        notes = tot.get("robot_notes") or []
        if set(reasons) == {"robot"} and notes:
            return W["h_unknowable"].format(why=mask(notes[0], 160).rstrip("."), pp=pp)
        return W["h_unknowable"].format(why=_reason_words(reasons, mask), pp=pp)
    if st == "estimated":
        if k == 0:
            return part_only() + "." + sfx_u()
        which = _which(k, n)
        if fin.get("value") is not None and tot.get("exact_only"):
            if record and (tot.get("engines") or ["record"]) == ["record"]:
                out = W["h_exact_record"].format(v=_money(fin["value"]), which=which, pk=pk)
            else:
                src = mask((tot.get("sources") or [""])[0], 80) or "its source"
                out = W["h_exact_script"].format(v=_money(fin["value"]), which=which, source=src, pk=pk)
        else:
            how = W["h_range_record"] if "record" in (tot.get("engines") or []) else W["h_range_script"]
            out = W["h_range"].format(figure=_span(fin.get("value"), fin.get("low"), fin.get("high")),
                                      which=which, how=how, pk=pk)
        return out + sfx_part() + sfx_u()
    eta = tot.get("knowable_at")
    if st == "partial":
        it = tot.get("interim") or {}
        if k == 0 and p == 0 and int(it.get("n") or 0):
            fig = _span(it.get("value"), it.get("low"), it.get("high"))
            return W["h_interim"].format(figure=fig, i=it["n"], lines=_n(n, "line"),
                                         at=_utc(it.get("knowable_at") or eta),
                                         source=mask(it.get("source"), 80) or "its data")
        later = f" — knowable around {_utc(eta)}" if eta else ""
        if k == 0:
            return W["h_partial_part"].format(part=part_only(), w=w, eta=later) + sfx_u()
        out = W["h_partial"].format(k=k, lines=_n(n, "line"), figure=_span(fin.get("value"), fin.get("low"),
                                                                          fin.get("high")), pk=pk, w=w, eta=later)
        return out + sfx_part() + sfx_u()
    if eng.get("kind") == "market_record":
        ws = tot.get("wait_session")
        out = (W["h_wait_record"].format(host=eng.get("host") or "the market", m=ws[0], tick=ws[1], at=_utc(eta))
               if ws and eta else W["h_wait_record_soon"].format(host=eng.get("host") or "the market"))
        if int(tot.get("early_rejected") or 0):
            out += W["sfx_early_1"] if n == 1 else W["sfx_early"].format(r=tot["early_rejected"], n=n)
        if eng.get("net_error"):
            out += W["sfx_net"].format(error=eng["net_error"], at=_utc(eng.get("net_retry_at")))
        return out
    note = tot.get("pending_note")
    if note:
        return W["h_wait_pending"].format(note=mask(note, 160).rstrip("."), c=tot.get("pending_n") or 0,
                                          lines=_n(n, "line"))
    words = eng.get("words") or W["eng_unresolved"]
    return W["h_wait_script"].format(words=words)



_SRC_RE = re.compile(r"^(\S+) record (\w+) #(\d+)$")


def _coverage(tr: dict, tot: dict) -> dict:
    cov = dict(tot.get("coverage") or {"lines": tr.get("n_lines") or 0, "known": 0, "part": 0, "unknowable": 0,
                                       "waiting": tr.get("n_lines") or 0})
    label = W["cov"].format(k=cov["known"], lines=_n(int(cov["lines"] or 0), "line"))
    if cov.get("part"):
        label += W["cov_part"].format(p=cov["part"])
    if cov.get("unknowable"):
        label += W["cov_u"].format(u=cov["unknowable"])
    if cov.get("waiting"):
        label += W["cov_w"].format(w=cov["waiting"])
    if int(tot.get("merged") or 0):
        label += W["cov_merged"].format(m=tot["merged"])
    return {**cov, "label": label}


def _status_label(tr: dict, tot: dict) -> str:
    if tr["status"] == "estimated" and tot.get("exact_only"):
        return W["status_known"]
    cov = tot.get("coverage") or {}
    if tr["status"] == "partial" and not int(cov.get("known") or 0) and not int(cov.get("part") or 0):
        return W["status_interim"]
    return W["status"].get(tr["status"], tr["status"])


def whose_size(size: dict | None) -> str:
    if not isinstance(size, dict) or size.get("by_kind") != "app":
        return W["size_member"]
    return W["size_risk"] if size.get("cause") == "risk" else W["size_app"]


def _why_label(tr: dict, detail: dict) -> str:
    if tr["origin"] == "daily":
        rank = int((detail.get("pick") or {}).get("rank") or 1)
        out = W["why_daily"].format(day=tr["day"]) if rank <= 1 else \
            W["why_daily_rank"].format(rank=_ordinal(rank), day=tr["day"])
    else:
        out = W["why_member"].format(who=tr["picked_by"] or "the member")
    if tr["variant"] == "full":
        out += W["why_full"].format(n=tr["n_lines"])
    elif detail.get("size"):
        out += W["why_size"].format(label=detail["size"].get("label") or "the chosen size",
                                    whose=whose_size(detail["size"]))
    return out


def _source_label(tot: dict, mask: Callable) -> str | None:
    srcs = tot.get("sources") or []
    if not srcs:
        return None
    mt = _SRC_RE.match(srcs[0])
    if mt:
        return W["source_record"].format(host=mt.group(1), m=mt.group(2), tick=mt.group(3))
    return W["source_script"].format(source=mask(srcs[0], 200))


def _actions(tr: dict, has_full: bool, again: str | None = None) -> list[dict]:
    """A track's buttons; `again`: what Track again asks first — the same as a first Track (`_track_confirm`): following it again can start a paid robot run."""
    var = {"variant": tr["variant"]} if tr["variant"] != "main" else {}
    if tr["status"] == "placed":
        return []
    if tr["status"] == "stopped":
        return [{"op": "track", **var, "label": W["track_again"], "tip": W["track_again_tip"], "confirm": again,
                 "refusal": None}]
    out = [{"op": "stop", **var, "label": W["stop_label"], "tip": W["stop_tip"],
            "confirm": W["stop_confirm"].format(tid=tr["trade_id"]), "refusal": None}]
    detail = _jl(tr.get("detail"), {})
    if tr["variant"] == "main" and detail.get("size") and not has_full:
        n = int(detail["size"].get("n_lines_full") or 0)
        out.append({"op": "track", "variant": "full", "label": W["track_full"].format(n=n),
                    "tip": W["track_full_tip"].format(whose=whose_size(detail["size"])),
                    "confirm": None, "refusal": None})
    return out


def _tracked_view(tr: dict, eng: dict, now: float, mask: Callable, full: dict | None = None,
                  again: str | None = None) -> dict:
    tot = _jl(tr.get("totals"), {})
    detail = _jl(tr.get("detail"), {})
    cov = _coverage(tr, tot)
    size = detail.get("size")
    eta = tot.get("knowable_at") if tr["status"] in ACTIVE else None
    mock = detail.get("fit_engine") == MOCK_ENGINE
    caveats = [mask(c, 300) for c in tot.get("caveats") or [] if not (mock and c == W["caveat_sponsored"])]
    out = {"tracked": True, "title": W["title"], "aria_label": W["aria"].format(tid=tr["trade_id"]), "id": tr["id"],
           "trade_id": tr["trade_id"], "variant": tr["variant"],
           "status": tr["status"], "status_label": _status_label(tr, tot), "state": W["chip"].get(tr["status"], "idle"),
           "headline": headline(tr, tot, eng, now, mask), "coverage": cov, "value": tr["value"], "low": tr["low"],
           "high": tr["high"], "predicted": tr["predicted"], "predicted_known": tr["predicted_known"],
           "predicted_by_label": W.get(f"pred_{tr['predicted_by']}") or W["pred_p34"],
           "capital": tr["capital"],
           "size_label": W["full_label"].format(n=tr["n_lines"]) if tr["variant"] == "full" else
           W["size_label"].format(label=size.get("label") or "the chosen size", whose=whose_size(size)) if size else None,
           "knowable_label": W["knowable"].format(at=_utc(eta)) if eta else None,
           "why_label": _why_label(tr, detail), "source_label": _source_label(tot, mask),
           "checked_label": W["checked"].format(at=_utc(tot["checked_at"])) if tot.get("checked_at") else None,
           "caveats": [c for c in caveats if c], "lines_label": W["lines"].format(n=tr["n_lines"]),
           "changed_at": tr["changed_at"], "shown_at": detail.get("shown_at") or tr["changed_at"],
           "actions": _actions(tr, full is not None, again), "also": []}
    if full is not None:
        ftot = _jl(full.get("totals"), {})
        out["also"].append({"id": full["id"], "variant": "full", "label": W["full_label"].format(n=full["n_lines"]),
                            "status": full["status"], "status_label": _status_label(full, ftot),
                            "state": W["chip"].get(full["status"], "idle"),
                            "headline": headline(full, ftot, eng, now, mask),
                            "coverage_label": _coverage(full, ftot)["label"], "changed_at": full["changed_at"],
                            "shown_at": _jl(full.get("detail"), {}).get("shown_at") or full["changed_at"],
                            "lines_label": W["lines"].format(n=full["n_lines"]),
                            "actions": _actions(full, True, again)})
    return out


def _track_confirm(b: dict, tid: int, lines: list[dict], sb: dict, gc: dict) -> str | None:
    guess = engine_guess(b, lines, sb, gc)
    market = _market_name(b)
    if guess == "record_probing":
        return W["confirm_probing"].format(market=market, cost=cost_words(), tid=tid)
    if guess != "script" or gc["script_ok"]:
        return None
    if gc["paused"]:
        return W["confirm_paused"].format(tid=tid)
    if gc["failed"]:
        return W["confirm_failed"].format(market=market, tid=tid)
    if gc["login"]:
        return W["confirm_login"].format(name=gc["login"], market=market, cost=cost_words(), tid=tid)
    return W["confirm_script"].format(market=market, cost=cost_words(), tid=tid)


def _untracked_view(b: dict, t: dict, lines: list[dict], sb: dict, guess_ctx: dict | None = None) -> dict:
    ready = t["status"] in READY
    refusal = None
    if b.get("status") == "archived":
        refusal = W["refuse_archived"].format(name=b["name"])
    elif not any(line_key(ln.get("key")) and _qty(ln.get("qty")) is not None for ln in lines if isinstance(ln, dict)):
        refusal = W["refuse_nokey"].format(tid=t["id"])
    confirm = _track_confirm(b, t["id"], lines, sb, guess_ctx or _guess_ctx(b, sb))
    return {"tracked": False, "title": W["title"], "aria_label": W["aria"].format(tid=t["id"]), "state": "none",
            "headline": W["h_none_ready"] if ready else W["h_none_unplaced"] if _per_day(sb) > 0 else
            W["h_none_unplaced_off"],
            "actions": [{"op": "track", "label": W["track_label_ready"] if ready else W["track_label"],
                         "tip": W["track_tip"], "confirm": confirm, "refusal": refusal}]}


def decorate(b: dict, views: list[dict], now: float | None = None) -> None:
    """portfolio.listing: each portfolio view gets `estimate` — what it would have made, from ONE tracks query for every view — None for a placed portfolio nobody tracked."""
    try:
        _decorate(b, views, time.time() if now is None else now)
    except Exception:
        for v in views:
            v["estimate"] = None
        _error("decorate", b["id"])


def _decorate(b: dict, views: list[dict], now: float) -> None:
    if not views:
        return
    ids = [v["id"] for v in views]
    by: dict[int, dict[str, dict]] = {}
    for tr in db.q(f"SELECT * FROM shadow_tracks WHERE trade_id IN ({','.join('?' * len(ids))})", ids):
        by.setdefault(tr["trade_id"], {})[tr["variant"]] = tr
    sb = _peek(b["id"])
    eng = gc = None
    mask = _masker()
    for v in views:
        tracks = by.get(v["id"]) or {}
        main = tracks.get("main") or tracks.get("full")
        if main:
            if eng is None:
                eng = _engine_ctx(b, sb, now, any_track=True)
            again = None
            if any(x["status"] == "stopped" for x in tracks.values()):
                gc = gc or _guess_ctx(b, sb)
                again = _track_confirm(b, v["id"], v.get("lines") or [], sb, gc)
            v["estimate"] = _tracked_view(main, eng, now, mask, tracks.get("full") if main["variant"] == "main"
                                          else None, again)
        elif trade_placed(v):
            v["estimate"] = None
        else:
            gc = gc or _guess_ctx(b, sb)
            v["estimate"] = _untracked_view(b, v, v.get("lines") or [], sb, gc)


def _short(t: dict | None) -> str:
    if not t:
        return "gone"
    if t["status"] == "cancelled" and not t.get("committed_at"):
        return "discarded"
    return {"expired": "expired", "reverted": "not placed", "proposed": "proposed", "cart_ready": "cart ready",
            "cancelled": "cancelled"}.get(t["status"], "placed")


def _compact(tr: dict, eng: dict, now: float, mask: Callable) -> dict:
    tot = _jl(tr.get("totals"), {})
    t = {"status": tr["t_status"], "committed_at": tr["t_committed"]} if tr.get("t_status") else None
    day = utc_day(tr["ended_at"] or tr.get("t_created") or tr["created_at"])
    label = f"Portfolio #{tr['trade_id']} · {_short(t)} {day}"
    detail = _jl(tr.get("detail"), {})
    if tr["variant"] == "full":
        label += " · the full portfolio"
    elif detail.get("size"):
        label += " · at " + whose_size(detail["size"])
    return {"id": tr["id"], "trade_id": tr["trade_id"], "variant": tr["variant"], "label": label,
            **portfolio_confidence.compact(tr),
            "status": tr["status"], "status_label": _status_label(tr, tot),
            "state": W["chip"].get(tr["status"], "idle"), "headline": headline(tr, tot, eng, now, mask),
            "coverage_label": _coverage(tr, tot)["label"],
            "origin_label": W["origin_daily"].format(day=tr["day"]) if tr["origin"] == "daily" else
            W["origin_member"].format(who=tr["picked_by"] or "the member"),
            "open": {"label": W["open"], "tip": W["open_tip"]}}


def summary(bid: str | None = None) -> dict:
    rows = db.q("SELECT s.business_id, s.status, s.value, s.low, s.high, s.predicted_known, s.predicted_by, s.totals "
                f"FROM shadow_tracks s WHERE {ONE_TRACK_SQL}" + (" AND s.business_id=?" if bid else ""),
                (bid,) if bid else ())
    out: dict[str, Any] = {"n": len(rows), "businesses": len({r["business_id"] for r in rows}), "value": None,
                           "low": None, "high": None, "predicted_known": 0.0, "lines": 0, "known": 0, "part": 0,
                           "unknowable": 0, "waiting": 0, "exact_only": False, "part_value": 0.0, "part_qty": 0.0,
                           "part_of_qty": 0.0, "reasons": {}, "knowable_at": None, "robot_predicted": False,
                           "predictors": [], "engines": [], "tracks_known": 0}
    has = lambda r: r["value"] is not None or r["low"] is not None or r["high"] is not None
    fig = [r for r in rows if has(r)]
    reasons: collections.Counter = collections.Counter()
    etas = []
    exact = bool(fig)
    for r in rows:
        tot = _jl(r["totals"], {})
        cov = tot.get("coverage") or {}
        for k in ("lines", "known", "part", "unknowable", "waiting"):
            out[k] += int(cov.get(k) or 0)
        part = tot.get("part") or {}
        out["part_value"] += float(part.get("value") or 0)
        out["part_qty"] += float(part.get("qty") or 0)
        out["part_of_qty"] += float(part.get("of_qty") or 0)
        reasons.update(tot.get("reasons") or {})
        if r["predicted_known"] is not None:
            out["predicted_known"] += float(r["predicted_known"])
        if int(cov.get("waiting") or 0) and tot.get("knowable_at"):
            etas.append(float(tot["knowable_at"]))
        if int(cov.get("known") or 0):
            out["tracks_known"] += 1
            out["predictors"] = sorted(set(out["predictors"]) | {r["predicted_by"] or "p34"})
            out["robot_predicted"] = out["robot_predicted"] or r["predicted_by"] == "robot"
        if has(r) and not tot.get("exact_only"):
            exact = False
        out["engines"] = sorted(set(out["engines"]) | set(tot.get("engines") or []))
    if fig:
        if all(r["value"] is not None for r in fig):
            out["value"] = float(sum(r["value"] for r in fig))
        alone = lambda r: r["low"] is None and r["high"] is None
        lows = [r["value"] if alone(r) else r["low"] for r in fig]
        highs = [r["value"] if alone(r) else r["high"] for r in fig]
        out["low"] = None if any(x is None for x in lows) else float(sum(lows))
        out["high"] = None if any(x is None for x in highs) else float(sum(highs))
    out["exact_only"] = exact and not out["part"]
    out["reasons"] = dict(reasons)
    out["knowable_at"] = max(etas) if etas else None
    return out


def _r2(v: Any) -> float | None:
    return round(float(v), 2) if v is not None else None


def so_far(bid: str) -> list[dict]:
    out = []
    for r in db.q("SELECT s.trade_id, s.variant, s.status, s.predicted, s.capital, s.n_lines, s.predicted_by, "
                  f"s.ended_at, s.totals, s.detail FROM shadow_tracks s WHERE {ONE_TRACK_SQL} AND s.business_id=? "
                  "ORDER BY COALESCE(s.ended_at, s.created_at) DESC, s.id DESC", (bid,)):
        tot = _jl(r["totals"], {})
        cov = tot.get("coverage") or {}
        fin, it = tot.get("final") or {}, tot.get("interim") or {}
        k, i = int(cov.get("known") or 0), int(it.get("n") or 0)
        n = int(cov.get("lines") or r["n_lines"] or 0)
        parts = [p for p, m in ((fin, k), (it, i)) if m and any(p.get(x) is not None for x in ("value", "low", "high"))]
        alone = lambda p: p.get("low") is None and p.get("high") is None
        val = _sum([p.get("value") for p in parts]) if parts else None
        lo = _sum([p.get("value") if alone(p) else p.get("low") for p in parts]) if parts else None
        hi = _sum([p.get("value") if alone(p) else p.get("high") for p in parts]) if parts else None
        pi = it.get("predicted") if i else 0.0
        if pi is None and k + i >= n:
            pi, pk = float(r["predicted"] or 0.0), 0.0
        else:
            pk = float(fin.get("predicted") or 0.0) if k else 0.0
        final = r["status"] in ("estimated", "unknowable")
        out.append({"portfolio": r["trade_id"], "variant": r["variant"], "status": r["status"],
                    "ended_at": r["ended_at"], "figure": bool(parts), "final": final, "value": _r2(val),
                    "low": _r2(lo), "high": _r2(hi),
                    "predicted": _r2(pk + pi) if parts and pi is not None else None,
                    "predicted_portfolio": _r2(r["predicted"]), "predicted_by": r["predicted_by"] or "p34",
                    "practice_fit": (lambda d: isinstance(d, dict) and d.get("fit_engine") == MOCK_ENGINE)(
                        _jl(r["detail"], {})),
                    "capital": _r2(r["capital"]),
                    "coverage": {"lines": n, "final": k, "interim": i, "partly_recorded": int(cov.get("part") or 0),
                                 "unknowable": int(cov.get("unknowable") or 0),
                                 "waiting": max(0, int(cov.get("waiting") or 0) - i)},
                    "knowable_at": None if final else ((_f(it.get("knowable_at")) if i else None)
                                                       or _f(tot.get("knowable_at")))})
    return out


def add_up(tracks: list[dict]) -> dict:
    fig = [t for t in tracks if t["figure"]]
    open_ = [t for t in fig if not t["final"]]
    etas = [t["knowable_at"] for t in open_]
    return {"n": len(fig), "value": _r2(_sum([t["value"] for t in fig])) if fig else None,
            "low": _r2(_sum([t["low"] for t in fig])) if fig else None,
            "high": _r2(_sum([t["high"] for t in fig])) if fig else None,
            "predicted": _r2(_sum([t["predicted"] for t in fig])) if fig else None,
            "interim": bool(open_), "knowable_at": max(etas) if etas and all(etas) else None}


def _fig_words(s: dict) -> str:
    if s["value"] is not None:
        part = _range_part(s["value"], s["low"], s["high"])
        if not part and s.get("exact_only") and set(s.get("engines") or ()) == {"record"}:
            return W["fig_exact"].format(v=_money(s["value"]))
        return W["fig_value_range"].format(v=_money(s["value"]), r=part) if part else \
            W["fig_value"].format(v=_money(s["value"]))
    if s["low"] is not None or s["high"] is not None:
        return W["fig_range"].format(r=_figure(None, s["low"], s["high"]))
    return W["fig_none"]


def _pred_words(s: dict) -> str:
    by = set(s.get("predictors") or ()) or ({"robot"} if s.get("robot_predicted") else {"p34"})
    if len(by) == 1:
        return W["sum_pred"][next(iter(by)) if next(iter(by)) in W["sum_pred"] else "p34"]
    names = [W["sum_pred_who"][k] for k in ("p34", "robot", "local") if k in by]
    return W["sum_pred_many"].format(who=", ".join(names[:-1]) + ", or " + names[-1])


def _summary_text(s: dict, record: bool, mask: Callable) -> str:
    bits = []
    if s["known"]:
        bits.append(W["sum_known"].format(which=_which(int(s["known"]), int(s["lines"])),
                                          those="that line" if s["known"] == 1 else
                                          f"those {s['known']}", figure=_span(s["value"], s["low"], s["high"]),
                                          pred=_pred_words(s), x=_money(s["predicted_known"])))
    if s["part"]:
        bits.append(W["sum_part"].format(p=s["part"], lines="line" if s["part"] == 1 else "lines", q=s["part_qty"],
                                         of=s["part_of_qty"], v=_money(s["part_value"])))
    tail = []
    if s["unknowable"]:
        tail.append(W["sum_unknowable"].format(u=s["unknowable"], lines="line" if s["unknowable"] == 1 else "lines",
                                               why=_reason_words(s["reasons"], mask)))
    if s["waiting"]:
        tail.append(W["sum_waiting"].format(w=s["waiting"], verb="waits" if s["waiting"] == 1 else "wait",
                                            whom="the market" if record else "the estimator",
                                            eta=f" (knowable around {_utc(s['knowable_at'])})" if s["knowable_at"]
                                            else ""))
    if tail:
        bits.append("; ".join(tail) + ".")
    return " ".join(bits) or W["sum_nothing"]


def _setting(per_day: int) -> dict:
    opts = [{"value": 0, "label": W["setting_off"]}, {"value": 1, "label": W["setting_one"]}] + \
        [{"value": n, "label": W["setting_many"].format(n=n)} for n in range(2, PER_DAY_MAX + 1)]
    return {"title": W["setting_title"], "value": per_day, "options": opts, "tip": W["setting_tip"],
            "action": {"label": W["setting_save"], "tip": W["setting_save_tip"]}, "agent_note": W["setting_agent"]}


def _per_day(sb: dict) -> int:
    return int(sb["per_day"] if sb.get("per_day") is not None else PER_DAY_DEFAULT)


def _about(per_day: int) -> str:
    return W["about_off"] if per_day <= 0 else W["about"] if per_day == 1 else W["about_many"].format(n=per_day)


def _held(b: dict) -> str | None:
    """Why the pass skips the business now (archived, DATA off, waiting for its budget or resources), or None."""
    return W["gate_archived"] if b.get("status") == "archived" else W["gate_data_off"] if not flags.data_on(b) else \
        W["gate_budget"] if b.get("status") == "budget" else W["gate_resources"] if b.get("status") == "resources" \
        else None


def _ended_unplaced(b: dict, sb: dict, now: float) -> dict:
    ended = [t for t in (_trade(r) for r in db.q("SELECT * FROM trades WHERE business_id=? AND status IN "
                                                 "('expired','cancelled','reverted')", (b["id"],))) if unplaced(t)]
    first, today, through = _day_add(utc_day(now), -BACKFILL_DAYS), utc_day(now), sb.get("picked_through")
    soon = 0
    for t in ended:
        e = ended_at(t)
        d = utc_day(e) if e is not None else ""
        if first <= d < today and day_start(d) + 86400 + GRACE_S <= now and (through is None or d > through) and \
                keyed(t) and not (t["status"] == "expired" and (t["meta"].get("expired") or {}).get("by") == "archive"):
            soon += 1
    return {"n": len(ended), "soon": soon}


def _empty_text(b: dict, sb: dict, now: float) -> str:
    u = _ended_unplaced(b, sb, now)
    per_day = _per_day(sb)
    if not u["n"]:
        return W["empty_text_off"] if per_day <= 0 else W["empty_text"] if per_day == 1 else \
            W["empty_text_many"].format(n=per_day)
    n = _n(u["n"], "portfolio")
    if per_day <= 0:
        return W["empty_off"].format(n=n)
    held = _held(b)
    if held:
        return W["empty_held"].format(n=n, why=held)
    if u["soon"]:
        return W["empty_soon"].format(n=n)
    return W["empty_later"].format(n=n, days=BACKFILL_DAYS, at=_utc(day_start(utc_day(now)) + 86400 + GRACE_S))


def _next_pick(b: dict, sb: dict, now: float) -> dict:
    at = day_start(utc_day(now)) + 86400 + GRACE_S
    if _per_day(sb) <= 0:
        return {"label": W["next_pick_off"], "at": None}
    held = _held(b)
    if held:
        return {"label": W["next_pick_held"].format(why=held, days=BACKFILL_DAYS), "at": None}
    start = day_start(utc_day(now))
    n = sum(1 for t in db.q("SELECT * FROM trades WHERE business_id=? AND status IN ('expired','cancelled','reverted') "
                            "AND updated_at>=?", (b["id"], start)) if unplaced(_trade(t))
            and (ended_at(_trade(t)) or 0) >= start)
    return {"label": W["next_pick"].format(at=_utc(at), n=n), "at": at}


def tab_view(b: dict, any_portfolio: bool = True, limit: int = TAB_MAX, now: float | None = None) -> dict | None:
    if not any_portfolio:
        return None
    try:
        return _tab_view(b, limit, time.time() if now is None else now)
    except Exception:
        _error("tab", b["id"])
        return None


def _tab_view(b: dict, limit: int, now: float) -> dict:
    sb = _peek(b["id"])
    count = int((db.q1("SELECT COUNT(*) n FROM shadow_tracks WHERE business_id=?", (b["id"],)) or {}).get("n") or 0)
    eng = _engine_ctx(b, sb, now, any_track=bool(count))
    mask = _masker()
    rows = db.q("SELECT s.*, t.status t_status, t.committed_at t_committed, t.created_at t_created, "
                "t.fit_confidence FROM shadow_tracks s "
                "LEFT JOIN trades t ON t.id=s.trade_id WHERE s.business_id=? ORDER BY CASE WHEN s.status IN "
                "('waiting','partial','failed') THEN 0 ELSE 1 END, s.created_at DESC, s.id DESC LIMIT ?",
                (b["id"], int(limit)))
    s = summary(b["id"])
    per_day = _per_day(sb)
    more = max(0, count - len(rows))
    engine = {k: eng[k] for k in ("kind", "state", "label", "text", "monitor", "robot", "action")}
    return {"business_id": b["id"], "title": W["tab_title"],
            "label": W["tab_label"].format(n=s["n"], figure=_fig_words(s)) if count else W["tab_label_none"],
            "text": _summary_text(s, eng["kind"] == "market_record", mask) if s["n"] else "",
            "about": _about(per_day), "totals": {k: s[k] for k in ("n", "value", "low", "high", "predicted_known",
                                                                  "lines", "known", "part", "unknowable", "waiting",
                                                                  "exact_only")},
            "setting": _setting(per_day), "engine": engine, "next_pick": _next_pick(b, sb, now),
            "tracks": [_compact(r, eng, now, mask) for r in rows], "more": more,
            "more_label": W["more_label"].format(n=more) if more else None,
            "more_action": {"label": W["more_action"], "tip": W["more_tip"]} if more else None,
            "empty": {"label": W["empty_label"], "text": _empty_text(b, sb, now)} if not count else None}


def positions_view(bid: str | None = None) -> dict | None:
    """The Positions tab (one business) and the Positions page (every business): one line on the tracks still followed — never a position."""
    try:
        return _positions_view(bid)
    except Exception:
        _error("positions", bid)
        return None


def _positions_view(bid: str | None) -> dict | None:
    s = summary(bid)
    if not s["n"]:
        return None
    if bid:
        return {"label": W["pos_label"].format(n=s["n"], figure=_fig_words(s)), "text": W["pos_text"],
                "href": f"#/b/{bid}/portfolios"}
    names = {b["id"]: b["name"] for b in db.businesses(include_archived=True)}
    rows = []
    for r in db.q(f"SELECT DISTINCT business_id FROM shadow_tracks WHERE {LIVE_TRACK_SQL} ORDER BY business_id"):
        sb = summary(r["business_id"])
        rows.append({"business": names.get(r["business_id"], r["business_id"]), "business_id": r["business_id"],
                     "label": W["pos_label"].format(n=sb["n"], figure=_fig_words(sb)),
                     "href": f"#/b/{r['business_id']}/portfolios"})
    return {"label": W["pos_label_all"].format(n=s["n"], b=_n(s["businesses"], "business", "businesses"),
                                               figure=_fig_words(s)), "text": W["pos_text"], "rows": rows}


def _line_view(ln: dict, e: dict | None, engine: str, mask: Callable) -> dict:
    e = e or {}
    st = e.get("status") or "waiting"
    eng = e.get("engine") or ""
    basis = e.get("basis") or ""
    cls = _cls(e if e.get("id") else None)
    if eng == "record" or (not eng and engine == "market_record"):
        bl = W["basis_record"].get("part" if cls == "P" else basis, basis or "waiting")
    else:
        bl = W["basis_script"].get("interim" if st == "interim" else basis, basis or "waiting")
        if basis == "exact":
            bl = bl.format(source=mask(e.get("source"), 80) or "its source")
    detail = _jl(e.get("detail"), {})
    if st == "unknowable":
        why = e.get("why") or "robot"
        text = WHY.get(why, WHY["robot"])[0].format(m=detail.get("market") or "", tick=detail.get("tick") or "",
                                                    max_qty=detail.get("max_qty") or "?",
                                                    note=mask(e.get("note"), 300) or "The estimator says so.")
    elif cls == "P":
        text = W["part_line"].format(k=e.get("known_qty") or 0, q=ln["qty"], v=_money(e.get("known_value")))
    elif st == "error":
        text = W["line_error"]
    elif st in ("waiting", "interim") and e.get("note"):
        text = mask(e.get("note"), 300)
    elif st == "waiting":
        text = W["line_waiting_record"] if engine == "market_record" else W["line_waiting_script"]
    else:
        text = ""
    pb = ln.get("predicted_basis") or "p34"
    pl = {"p34": W["pl_p34"], "pro_rata": W["pl_pro_rata"], "none": W["pl_none"], "local": W["pl_local"]}.get(
        pb, W["pl_p34"])
    if pb in ("none", "local") and _reduced(ln):
        pl = W[f"pl_{pb}_pro_rata"]
    return {"key": ln["key"], "title": ln["title"], "qty": ln["qty"], "qty_full": ln["qty_full"],
            "predicted": ln["predicted"], "predicted_label": pl.format(q=ln["qty"], of=ln["qty_full"] or ln["qty"]),
            "status": st, "status_label": W["line_status"].get(st, st), "basis": basis, "basis_label": bl,
            "value": e.get("value"), "low": e.get("low"), "high": e.get("high"), "known_qty": e.get("known_qty"),
            "known_value": e.get("known_value"), "text": text,
            "caveats": [mask(c, 300) for c in _jl(e.get("caveats"), []) if isinstance(c, str)][:6],
            "source": mask(e.get("source"), 200),
            "knowable_label": W["knowable"].format(at=_utc(e["knowable_at"])) if e.get("knowable_at") and
            st in OPEN_EST else None,
            "checked_label": W["checked"].format(at=_utc(e["checked_at"])) if e.get("checked_at") else None}


def estimate_view(t: dict, variant: str = "main", now: float | None = None) -> dict:
    now = time.time() if now is None else now
    t = _trade(t)
    b = db.business(t["business_id"]) or {"id": t["business_id"], "name": "", "status": "", "started": 0}
    tracks = {r["variant"]: r for r in db.q("SELECT * FROM shadow_tracks WHERE trade_id=?", (t["id"],))}
    tr = tracks.get(variant)
    newer = int((db.q1("SELECT COUNT(*) n FROM trades WHERE business_id=? AND id>?", (t["business_id"], t["id"])) or {})
                .get("n") or 0)
    on_tab = newer < LIST_MAX
    out = {"portfolio_id": t["id"], "variant": variant, "on_tab": on_tab, "columns": dict(W["columns"]),
           "lines": [], "estimate": None,
           "card_link": {"label": W["card_link"], "tip": W["card_link_tip"],
                         "href": f"#/b/{t['business_id']}/portfolios?p={t['id']}"} if on_tab else None,
           "close": {"label": W["close"], "tip": W["close_tip"]}}
    sb = _peek(b["id"])
    if not tr:
        out["estimate"] = None if trade_placed(t) else _untracked_view(b, t, t["lines"], sb)
        return out
    eng = _engine_ctx(b, sb, now, any_track=True)
    mask = _masker()
    again = _track_confirm(b, t["id"], t["lines"], sb, _guess_ctx(b, sb)) \
        if any(x["status"] == "stopped" for x in tracks.values()) else None
    out["estimate"] = _tracked_view(tr, eng, now, mask, tracks.get("full") if variant == "main" else None, again)
    for r in db.q("SELECT l.*, e.id e_id, e.status e_status, e.basis e_basis, e.engine e_engine, e.why e_why, "
                  "e.value e_value, e.low e_low, e.high e_high, e.known_qty e_known_qty, e.known_value e_known_value, "
                  "e.knowable_at e_knowable_at, e.caveats e_caveats, e.source e_source, e.note e_note, e.detail e_detail, "
                  "e.checked_at e_checked_at FROM shadow_lines l LEFT JOIN shadow_estimates e ON "
                  "e.business_id=l.business_id AND e.key=l.key AND e.qty=l.qty WHERE l.track_id=? ORDER BY l.id LIMIT ?",
                  (tr["id"], LINES_MAX)):
        e = {k[2:]: r.pop(k) for k in list(r) if k.startswith("e_")}
        out["lines"].append(_line_view(r, e if e.get("id") else None, sb.get("engine") or "", mask))
    return out



def _only(body: Any, allowed: tuple) -> list[str]:
    if not isinstance(body, dict):
        return ["body: an object"]
    extra = [k for k in body if k not in allowed]
    return [f"{_n(len(extra), 'field')} this call does not take (it takes: {', '.join(allowed) or 'nothing'})"] \
        if extra else []


def _trade_or_404(tid: int) -> dict:
    t = db.q1("SELECT * FROM trades WHERE id=?", (tid,))
    if not t:
        raise HTTPException(404, f"no portfolio #{tid}")
    return _trade(t)


def _said(b: dict, t: dict, sb: dict) -> str:
    guess = engine_guess(b, t["lines"], sb)
    tid = t["id"]
    if guess == "record":
        base = sb.get("base_url") or config.T5MARKET_URL
        return W["said_record"].format(tid=tid, host=_host(base), eta="")
    if guess == "record_probing":
        return W["said_probing"].format(tid=tid, market=_market_name(b))
    if sb.get("engine") != "script":
        return W["said_unresolved"].format(tid=tid)
    m = _monitor(b["id"])
    if m and m["status"] == "paused":
        return W["said_script_held"].format(tid=tid, why=W["gate_paused"])
    if int(sb.get("robot_attempts") or 0) >= 3:
        return W["said_script_failed"].format(tid=tid)
    login = waiting_for_login(b)
    if login:
        return W["said_script_held"].format(tid=tid, why=W["held_login"].format(name=login))
    if script_ready(b, m) and int(sb.get("script_failures") or 0) < 2:
        return W["said_script_ok"].format(tid=tid)
    if sb.get("robot_held"):
        return W["said_script_held"].format(tid=tid, why=sb["robot_held"])
    return W["said_script_new"].format(tid=tid)


def track(tid: int, body: Any, *, who: str, agent: bool, now: float | None = None) -> dict:
    """The member's Track: any portfolio not placed, READY ones included (estimating may start while it waits: the record and the price data do not depend on our buying)."""
    now = time.time() if now is None else now
    t = _trade_or_404(tid)
    if agent:
        raise HTTPException(403, W["agent_track"].format(who=who))
    errs = _only(body, ("variant",))
    variant = (body or {}).get("variant", "main") if isinstance(body, dict) else "main"
    if variant not in ("main", "full"):
        errs.append("variant: main | full")
    if errs:
        raise HTTPException(422, {"errors": errs})
    b = db.business(t["business_id"])
    if not b:
        raise HTTPException(404, "unknown business")
    if b["status"] == "archived":
        raise HTTPException(409, W["refuse_archived"].format(name=b["name"]))
    if track_placed(t, variant):
        raise HTTPException(409, W["refuse_placed"].format(tid=tid))
    if not keyed(t):
        raise HTTPException(409, W["refuse_nokey"].format(tid=tid))
    if variant == "full" and _size(t, _base_lines(t)[0])[0] is None:
        raise HTTPException(422, {"errors": [W["refuse_full"].format(tid=tid)]})
    sb = _row(b["id"])
    cur = db.q1("SELECT * FROM shadow_tracks WHERE trade_id=? AND variant=?", (tid, variant))
    if cur and cur["stopped_at"] is None:
        return {"ok": True, "stored": "unchanged", "said": W["said_unchanged"].format(tid=tid),
                "estimate": estimate_view(t, variant, now)["estimate"]}
    active = int((db.q1("SELECT COUNT(*) n FROM shadow_tracks WHERE business_id=? AND status IN "
                        "('waiting','partial','failed')", (b["id"],)) or {}).get("n") or 0)
    if active >= ACTIVE_MAX:
        raise HTTPException(409, W["refuse_max"])
    if cur:
        db.x("UPDATE shadow_tracks SET stopped_at=NULL, stopped_by='', updated_at=? WHERE id=? AND "
             "stopped_at IS NOT NULL", (now, cur["id"]))
        stored = "applied"
    else:
        snap = snapshot(t, variant, fit_engine=_fit_engines([t.get("fit_id")]).get(t.get("fit_id")))
        with _tx() as conn:
            new = _insert_track(conn, b["id"], t, variant, snap, origin="member", picked_by=who, day="", pick=None,
                                now=now)
            if new:
                _insert_lines(conn, new, b["id"], snap["lines"], now)
        stored = "applied" if new else "unchanged"
    _refresh_tracks(b["id"], now, [r["id"] for r in db.q("SELECT id FROM shadow_tracks WHERE trade_id=?", (tid,))])
    if stored == "applied":
        events.emit("user", W["ev_track"].format(who=who, tid=tid), business_id=b["id"])
        kick()
    events.state(b["id"], "portfolios")
    return {"ok": True, "stored": stored, "said": _said(b, t, _peek(b["id"])) if stored == "applied"
            else W["said_unchanged"].format(tid=tid), "estimate": estimate_view(t, variant, now)["estimate"]}


def stop(tid: int, body: Any, *, who: str, now: float | None = None) -> dict:
    """Stop following one track (the member or their agent): what was known is kept."""
    now = time.time() if now is None else now
    t = _trade_or_404(tid)
    errs = _only(body, ("variant",))
    variant = (body or {}).get("variant", "main") if isinstance(body, dict) else "main"
    if variant not in ("main", "full"):
        errs.append("variant: main | full")
    if errs:
        raise HTTPException(422, {"errors": errs})
    tr = db.q1("SELECT * FROM shadow_tracks WHERE trade_id=? AND variant=?", (tid, variant))
    if not tr:
        raise HTTPException(404, f"Portfolio #{tid} is not tracked")
    stored = "unchanged"
    if tr["stopped_at"] is None and tr["status"] != "placed":
        db.x("UPDATE shadow_tracks SET stopped_at=?, stopped_by=?, updated_at=? WHERE id=? AND stopped_at IS NULL",
             (now, who, now, tr["id"]))
        stored = "applied"
        _refresh_tracks(t["business_id"], now, [tr["id"]])
        events.emit("user", W["ev_stop"].format(who=who, tid=tid), business_id=t["business_id"])
        events.state(t["business_id"], "portfolios")
    return {"ok": True, "stored": stored, "said": W["said_stop"],
            "estimate": estimate_view(t, variant, now)["estimate"]}


def set_per_day(b: dict, body: Any, *, who: str, agent: bool) -> dict:
    errs = _only(body, ("per_day",))
    n = (body or {}).get("per_day") if isinstance(body, dict) else None
    if not isinstance(n, int) or isinstance(n, bool) or not 0 <= n <= PER_DAY_MAX:
        errs.append(f"per_day: a whole number from 0 to {PER_DAY_MAX}")
    if errs:
        raise HTTPException(422, {"errors": errs})
    sb = _row(b["id"])
    cur = int(sb["per_day"])
    if agent and n > cur:
        raise HTTPException(403, W["agent_raise"].format(who=who))
    stored = "unchanged"
    if n != cur:
        _set(b["id"], per_day=n, per_day_by=who, per_day_at=time.time())
        stored = "applied"
        events.emit("user", W["ev_per_day"].format(who=who, n=n), business_id=b["id"])
        events.state(b["id"], "portfolios")
    nxt = day_start(utc_day(time.time())) + 86400 + GRACE_S
    what = "largest unplaced portfolio" if n == 1 else f"{n} largest unplaced portfolios"
    said = W["said_per_day_on"].format(at=time.strftime("%H:%M UTC", time.gmtime(nxt)), what=what) if n \
        else W["said_per_day_off"]
    return {"ok": True, "stored": stored, "said": said, "setting": _setting(n)}


def retry(b: dict, *, who: str, agent: bool, now: float | None = None) -> dict:
    now = time.time() if now is None else now
    if agent:
        raise HTTPException(403, W["agent_retry"])
    sb = _row(b["id"])
    if sb["engine"] == "script" and int(sb["robot_attempts"] or 0) >= 3 and estimator_paused(b):
        raise HTTPException(409, W["gate_paused"])
    if _engine_state(sb, now) != "failed":
        raise HTTPException(409, W["not_failed"])
    if sb["engine"] == "market_record":
        _set(b["id"], net_errors=0, net_error="", net_error_since=None)
        db.x("UPDATE shadow_estimates SET next_check_at=? WHERE business_id=? AND status IN "
             "('waiting','interim','error')", (now, b["id"]))
        _refresh_tracks(b["id"], now)
        kick()
        events.emit("user", W["ev_retry"].format(who=who), business_id=b["id"])
        events.state(b["id"], "portfolios")
        return {"ok": True, "run_id": None, "said": W["said_retry_record"]}
    rid, why = ensure_estimator(b, now, member=True)
    if not rid:
        raise HTTPException(409, why or W["retry_nothing_due"])
    _refresh_tracks(b["id"], now)
    events.emit("user", W["ev_retry"].format(who=who), business_id=b["id"])
    events.state(b["id"], "portfolios")
    return {"ok": True, "run_id": rid, "said": W["said_retry"]}



def _biz(bid: str) -> dict:
    b = db.business(bid)
    if not b:
        raise HTTPException(404, "unknown business")
    return b


@router.get("/api/businesses/{bid}/unplaced")
def get_unplaced(bid: str):
    return _tab_view(_biz(bid), LIST_MAX, time.time())


@router.put("/api/businesses/{bid}/unplaced")
def put_unplaced(bid: str, request: Request, body: Any = Body(default={})):
    c = caller.of(request)
    return set_per_day(_biz(bid), body, who=c["label"], agent=c["agent"])


@router.post("/api/businesses/{bid}/unplaced/retry")
def post_unplaced_retry(bid: str, request: Request, body: Any = Body(default={})):
    c = caller.of(request)
    return retry(_biz(bid), who=c["label"], agent=c["agent"])


@router.get("/api/portfolios/{tid}/estimate")
def get_estimate(tid: int, variant: str = "main"):
    if variant not in ("main", "full"):
        raise HTTPException(422, {"errors": ["variant: main | full"]})
    return estimate_view(_trade_or_404(tid), variant)


@router.post("/api/portfolios/{tid}/estimate/track")
def post_estimate_track(tid: int, request: Request, body: Any = Body(default={})):
    c = caller.of(request)
    return track(tid, body, who=c["label"], agent=c["agent"])


@router.post("/api/portfolios/{tid}/estimate/stop")
def post_estimate_stop(tid: int, request: Request, body: Any = Body(default={})):
    return stop(tid, body, who=caller.label(request))



def _off(b: dict) -> bool:
    return not flags.data_on(b) or b.get("status") in ("paused", "archived", "budget", "resources") or \
        estimator_paused(b)


def _stuck_limit(engine: str) -> float:
    return STUCK_RECORD_S if engine == "market_record" else STUCK_SCRIPT_S


def _stamp_pass(bid: str, now: float) -> None:
    sb = _peek(bid)
    gap = sb.get("pass_at") is None or sb.get("pass_since") is None or now - float(sb["pass_at"]) > PASS_GAP_S
    _set(bid, pass_at=now, **({"pass_since": now} if gap else {}))


def _pass_steady(sb: dict, now: float) -> bool:
    from . import ops
    at, since = sb.get("pass_at"), sb.get("pass_since")
    return ops.work_allowed() and at is not None and since is not None and now - float(at) <= PASS_GAP_S and \
        now - float(since) >= 2 * PASS_EVERY_S


def review(b: dict, now: float, apply: bool) -> list[dict]:
    b = db.business(b["id"]) or b
    if _off(b) or not db.q1("SELECT id FROM shadow_tracks WHERE business_id=? LIMIT 1", (b["id"],)):
        return []
    out: list[dict] = []
    bid = b["id"]
    sb = _peek(bid)
    live = db.q("SELECT s.id, s.trade_id, s.status, s.variant, s.created_at, t.status t_status, t.committed_at "
                f"t_committed, t.updated_at t_updated, t.meta t_meta FROM shadow_tracks s JOIN trades t ON "
                f"t.id=s.trade_id WHERE s.business_id=? AND s.{LIVE_TRACK_SQL}", (bid,))
    placed = [r for r in live if track_placed({"status": r["t_status"], "committed_at": r["t_committed"],
                                               "meta": r["t_meta"]}, r["variant"])]
    missed = [r for r in placed if float(r["t_committed"] or r["t_updated"] or 0) < now - 2 * PASS_EVERY_S]
    if placed and apply:
        _refresh_tracks(bid, now, [r["id"] for r in placed])
        events.state(bid, "portfolios")
    if missed:
        out.append({"check": "estimate_placed",
                    "problem": "A tracked portfolio not placed was placed after all",
                    "evidence": ", ".join(f"portfolio #{r['trade_id']} is {r['t_status']}" for r in missed[:5]),
                    "fix": "its track shows it placed (its positions show what it makes)" if apply else "none",
                    "applied": apply})
    engine = sb["engine"]
    if engine in ("market_record", "script") and _pass_steady(sb, now):
        stale = db.q(f"SELECT DISTINCT s.id, s.trade_id, e.knowable_at {STALE_SQL}", (bid, now - _stuck_limit(engine)))
        net = engine == "market_record" and sb["net_error_since"] and now - float(sb["net_error_since"]) > NET_FAIL_S
        fails = engine == "script" and int(sb["script_failures"] or 0) >= 2
        nofig = engine == "script" and no_figure_72h(bid, now)
        if engine == "script" and script_ready(b):
            unchecked = _unchecked(bid, now - NO_FIGURE_S)
            if unchecked:
                out.append({"check": "estimate_unchecked", "problem": "Tracked deals still need a first check",
                            "evidence": f"{unchecked} deals tracked for over 72 hours have no estimator report",
                            "fix": "unseen deals take priority on the next estimator pass", "applied": False})
        if stale or net or fails or nofig:
            ev = []
            if stale:
                ev.append(", ".join(f"portfolio #{r['trade_id']} was knowable around {_utc(r['knowable_at'])}"
                                    for r in stale[:5]))
            if net:
                ev.append(f"the record has not answered since {_utc(sb['net_error_since'])}")
            if fails:
                ev.append(f"the estimator script failed {sb['script_failures']} runs in a row")
            if nofig:
                ev.append("a portfolio has received only “pending” reports for 3 days")
            if engine == "market_record":
                tids = sorted({r["id"] for r in stale} | ({r["id"] for r in live} if net else set()))
                rec = {k: v for k, v in (b["meta"].get("reconcile_estimate_stuck") or {}).items()
                       if k in {str(r["id"]) for r in live} and isinstance(v, dict)}
                todo = [i for i in tids if now - float((rec.get(str(i)) or {}).get("at") or 0) > 86400]
                if todo and apply:
                    db.x("UPDATE shadow_estimates SET next_check_at=? WHERE business_id=? AND status IN "
                         "('waiting','interim','error') AND EXISTS (SELECT 1 FROM shadow_lines l WHERE "
                         "l.business_id=shadow_estimates.business_id AND l.key=shadow_estimates.key AND "
                         f"l.qty=shadow_estimates.qty AND l.track_id IN ({','.join('?' * len(todo))}))",
                         (now, bid, *todo))
                    for i in todo:
                        rec[str(i)] = {"at": now}
                    kick()
                if apply and rec != (b["meta"].get("reconcile_estimate_stuck") or {}):
                    db.merge_meta(bid, reconcile_estimate_stuck=rec)
                out.append({"check": "estimate_stuck", "problem": "An unplaced portfolio's estimate is stuck",
                            "evidence": "; ".join(ev), "applied": bool(todo) and apply,
                            "fix": "the record is read again now (once a day per portfolio)" if todo and apply else
                            "none — read again today already" if not todo else "none"})
            else:
                login = waiting_for_login(b)
                if login:
                    out.append({"check": "estimate_stuck", "problem": "An unplaced portfolio's estimate is stuck",
                                "evidence": "; ".join(ev), "applied": False,
                                "fix": "none — " + W["held_login"].format(name=login)})
                else:
                    rid, why = ensure_estimator(b, now) if apply else (None, _robot_gate(b, now, sb=sb))
                    out.append({"check": "estimate_stuck", "problem": "An unplaced portfolio's estimate is stuck",
                                "evidence": "; ".join(ev), "applied": bool(rid),
                                "fix": f"a robot repairs the estimator script (run {rid})" if rid else
                                f"none — {why}" if why else "none" if not apply else
                                "none — " + W["stuck_nothing"]})
    if engine == "script":
        sb = _peek(bid)
        m = _monitor(bid)
        recent = sb["robot_at"] and now - float(sb["robot_at"]) < 86400
        if _due_rows(bid) and not script_ready(b, m) and not chain_pending(b, sb) and not recent:
            if _engine_state(sb, now) == "failed":
                out.append({"check": "estimator_missing", "problem": "Unplaced portfolios wait for an estimator",
                            "evidence": "no estimator script; 3 robot attempts did not leave one", "applied": False,
                            "fix": "none — the member's “Ask a robot to try again” on the Portfolios tab"})
            else:
                rid, why = ensure_estimator(b, now) if apply else (None, _robot_gate(b, now, sb=sb))
                if rid or why not in _turn_waits():
                    out.append({"check": "estimator_missing", "problem": "Unplaced portfolios wait for an estimator",
                                "evidence": "tracked deals to estimate and no estimator script (`monitors/estimate_"
                                            "unplaced.py`, monitor `estimate_unplaced`)", "applied": bool(rid),
                                "fix": f"a robot writes the estimator script (run {rid})" if rid else
                                f"none — robots cannot run: {why or 'nothing to queue'}"})
    return out


def _turn_waits() -> set[str]:
    return {W["gate_other"], W["gate_other_business"], W["gate_main"]}


def screen(b: dict, now: float | None = None) -> dict | None:
    """reconcile.screen's `unplaced_estimates`: what the member reads about this business's tracks, and what a judgment of the estimator needs (its pending note, the login it waits for, the robot's chain)."""
    now = time.time() if now is None else now
    if not db.q1("SELECT id FROM shadow_tracks WHERE business_id=? LIMIT 1", (b["id"],)):
        return None
    sb = _peek(b["id"])
    v = _tab_view(b, 5, now)
    m = _monitor(b["id"])
    mask = _masker()
    chain = _chain(sb.get("robot_run_id"))
    newest = max(chain, key=lambda r: float(r["created_at"] or 0)) if chain else None
    stuck = db.q(f"SELECT DISTINCT s.id track, s.trade_id trade, e.knowable_at {STALE_SQL} LIMIT 5",
                 (b["id"], now - _stuck_limit(sb.get("engine") or "")))
    return {"shown": v["label"], "per_day": int(sb["per_day"] if sb.get("per_day") is not None else PER_DAY_DEFAULT),
            "by_status": {r["status"]: r["n"] for r in db.q("SELECT status, COUNT(*) n FROM shadow_tracks WHERE "
                                                            "business_id=? GROUP BY status", (b["id"],))},
            "engine": {"kind": v["engine"]["kind"], "state": v["engine"]["state"], "label": v["engine"]["label"],
                       "base_host": _host(sb["base_url"]) if sb.get("base_url") else None},
            "stuck": [{**r, "why": "knowable_at passed"} for r in stuck],
            "script": {"last_at": (m or {}).get("last_at"), "last_exit": (m or {}).get("last_exit"),
                       "failures": int(sb.get("script_failures") or 0), "paused": bool(m and m["status"] == "paused")},
            "pending_note": mask(_common_note(b["id"]), 160) or None, "login": waiting_for_login(b),
            "robot": {"at": sb.get("robot_at"), "attempts": int(sb.get("robot_attempts") or 0),
                      "run_status": newest["status"] if newest else None, "held": sb.get("robot_held") or "",
                      "chain": [r["id"] for r in chain]}}



def digest_line(tr: dict, eng: dict, now: float, mask: Callable) -> str:
    tot = _jl(tr.get("totals"), {})
    if tr["status"] == "waiting" and not int(tot.get("coverage", {}).get("known") or 0) and \
            tr["changed_at"] == tr["created_at"]:
        if tr["origin"] == "daily":
            return W["dg_new_daily"].format(tid=tr["trade_id"], day=tr["day"])
        return W["dg_new_member"].format(tid=tr["trade_id"], who=tr["picked_by"] or "the member")
    text = headline(tr, tot, eng, now, mask)
    if tr["status"] == "placed":
        return f"Portfolio #{tr['trade_id']}: {text}"
    return W["dg_line"].format(tid=tr["trade_id"], text=text[:1].lower() + text[1:])


def digest_changes(b: dict, since: float, upto: float) -> tuple[list[dict], list[str]]:
    from . import watch
    rows = db.q("SELECT * FROM shadow_tracks WHERE business_id=? AND changed_at>? AND changed_at<=? "
                "ORDER BY changed_at DESC, id DESC LIMIT 21", (b["id"], since, upto))
    if not rows:
        return [], []
    n = int((db.q1("SELECT COUNT(*) n FROM shadow_tracks WHERE business_id=? AND changed_at>? AND changed_at<=?",
                   (b["id"], since, upto)) or {}).get("n") or 0)
    now = time.time()
    eng = _engine_ctx(b, None, now, any_track=True)
    mask = _masker()
    items = [watch._item(tr["changed_at"], "estimate", digest_line(tr, eng, now, mask), portfolio_id=tr["trade_id"],
                         track_id=tr["id"]) for tr in rows[:20]]
    return items, watch._more_rows(n - 20, "estimate changes", f"`GET businesses/{b['id']}/unplaced`")



def kick() -> None:
    """The next tick starts a pass (a member's track, a robot's declaration) — the start's grace too."""
    with _bg_lock:
        _bg["last"] = 0.0
        _bg["not_before"] = 0.0


def tick(now: float | None = None) -> bool:
    """From ops.tick (every few seconds; cheap, never raises): a pass in the background at most every PASS_EVERY_S, one at a time, the first FIRST_PASS_S after the start (`_bg_start`)."""
    if os.environ.get("HCB_SHADOW", "on") == "off":
        return False
    from . import ops
    if not ops.work_allowed():
        return False
    now = time.time() if now is None else now
    with _bg_lock:
        if _bg["running"] or now - _bg["last"] < PASS_EVERY_S or now < float(_bg.get("not_before") or 0.0):
            return False
        _bg.update(running=True, last=now)
    threading.Thread(target=_pass_guarded, daemon=True, name="shadow-pass").start()
    return True


def _pass_guarded() -> None:
    try:
        run_pass()
    except Exception:
        _error("pass", None)
    finally:
        with _bg_lock:
            _bg["running"] = False


def _error(key: str, bid: str | None) -> None:
    if time.time() - _errors.get(key, 0) > 600:
        _errors[key] = time.time()
        events.emit("error", "estimating unplaced portfolios failed:\n" + traceback.format_exc()[-1500:],
                    business_id=bid)


def _size_sig(meta: dict) -> str | None:
    raw = meta["size"].get("sig") if isinstance(meta.get("size"), dict) else None
    return raw if isinstance(raw, str) else None


def _size_at(meta: dict) -> float | None:
    """When the portfolio's size was last written (sizing.choose): its size's `at`, else the reset's (back to the full portfolio) — None when neither says."""
    for k in ("size", "size_reset"):
        if isinstance(meta.get(k), dict):
            return _f(meta[k].get("at"))
    return None


def _heal(b: dict, now: float, trade_id: int | None = None) -> list[int]:
    bid = b["id"]
    done: list[int] = []
    one = " AND s.trade_id=?" if trade_id is not None else ""
    arg = (bid, trade_id) if trade_id is not None else (bid,)
    bare = db.q("SELECT s.* FROM shadow_tracks s WHERE s.business_id=? AND NOT EXISTS (SELECT 1 FROM shadow_lines l "
                "WHERE l.track_id=s.id)" + one, arg)
    ready = db.q("SELECT s.*, t.meta t_meta FROM shadow_tracks s JOIN trades t ON t.id=s.trade_id WHERE "
                 "s.business_id=? AND s.variant='main' AND t.status IN ('proposed','cart_ready')" + one, arg)
    ended = db.q("SELECT s.*, t.meta t_meta FROM shadow_tracks s JOIN trades t ON t.id=s.trade_id WHERE "
                 "s.business_id=? AND s.variant='main' AND (t.status IN ('expired','reverted') OR (t.status='cancelled' "
                 "AND t.committed_at IS NULL))" + one, arg)
    redo = [tr for tr in ready if _size_sig(_jl(tr["t_meta"], {})) != _jl(tr["detail"], {}).get("size_sig")]
    late = []
    for tr in ended:
        meta = _jl(tr["t_meta"], {})
        if _size_sig(meta) == _jl(tr["detail"], {}).get("size_sig"):
            continue
        t = db.q1("SELECT * FROM trades WHERE id=?", (tr["trade_id"],))
        end = ended_at(_trade(t)) if t else None
        at = _size_at(meta)
        if at is not None and end is not None and at <= end:
            late.append(tr)
    for tr in bare + redo + late:
        t = db.q1("SELECT * FROM trades WHERE id=?", (tr["trade_id"],))
        if not t:
            continue
        t = _trade(t)
        snap = snapshot(t, tr["variant"], fit_engine=_fit_engines([t.get("fit_id")]).get(t.get("fit_id")))
        with _tx() as conn:
            if tr in redo or tr in late:
                cur = conn.execute("SELECT meta, status FROM trades WHERE id=?", (t["id"],)).fetchone()
                if not cur or (tr in redo and cur[1] not in READY):
                    continue
                if tr in late and (cur[1] != t["status"] or _size_sig(_jl(cur[0], {})) != _size_sig(t["meta"])):
                    continue
            conn.execute("DELETE FROM shadow_lines WHERE track_id=?", (tr["id"],))
            if not snap["lines"]:
                conn.execute("DELETE FROM shadow_tracks WHERE id=?", (tr["id"],))
            else:
                detail = {**_jl(tr["detail"], {}), **snap["detail"], "caveats": snap["caveats"]}
                conn.execute("UPDATE shadow_tracks SET predicted=?, capital=?, n_lines=?, predicted_by=?, detail=?, "
                             "updated_at=? WHERE id=?", (snap["predicted"], snap["capital"], snap["n_lines"],
                                                         snap["predicted_by"], db.jdump(detail), now, tr["id"]))
                _insert_lines(conn, tr["id"], bid, snap["lines"], now)
                done.append(tr["id"])
            _drop_orphans(conn, bid)
    if done and _refresh_tracks(bid, now, done):
        events.state(bid, "portfolios")
    return done


def follow_size(tid: int, now: float | None = None) -> list[int]:
    now = time.time() if now is None else now
    r = db.q1("SELECT business_id FROM shadow_tracks WHERE trade_id=? AND variant='main' LIMIT 1", (tid,))
    b = db.business(r["business_id"]) if r else None
    return _heal(b, now, trade_id=tid) if b else []


def _business_step(b: dict, now: float) -> None:
    bid = b["id"]
    _heal(b, now)
    _refresh_tracks(bid, now)
    pick_days(b, now)
    if not db.q1(f"SELECT id FROM shadow_tracks WHERE business_id=? AND {LIVE_TRACK_SQL} LIMIT 1", (bid,)):
        return
    if engine_for(b, now) != "script":
        return
    _health(b, _row(bid), now)
    _pull(b, now)
    _judge(b, _row(bid), now)
    ensure_estimator(b, now)


def run_pass(now: float | None = None, only: list[str] | None = None) -> dict:
    now = time.time() if now is None else now
    try:
        stopped = _stop_queued(now)
    except Exception:
        stopped = []
        _error("stop", None)
    seen: list[str] = []
    record: list[str] = []
    for b0 in db.businesses():
        bid = b0["id"]
        if only is not None and bid not in only:
            continue
        try:
            b = db.business(bid)
            if not b or not flags.data_on(b) or b["status"] in ("budget", "resources"):
                continue
            seen.append(bid)
            _stamp_pass(bid, now)
            _business_step(b, now)
            if _peek(bid)["engine"] == "market_record":
                record.append(bid)
        except Exception:
            _error(f"b:{bid}", bid)
    try:
        record_step(record, now)
    except Exception:
        _error("record", None)
    changed = []
    for bid in seen:
        try:
            if _refresh_tracks(bid, now):
                changed.append(bid)
                events.state(bid, "portfolios")
        except Exception:
            _error(f"r:{bid}", bid)
    return {"changed": changed, "stopped": stopped, "businesses": seen}
