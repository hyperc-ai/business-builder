"""One financial position per market account, independent of who reports it."""
from __future__ import annotations

import json
import math
from collections import defaultdict
from typing import Any

from . import db

LIVE = ("open", "pending", "stale")
COLS = ("id, business_id, trade_id, key, status, qty, cost_basis, pnl_so_far, realized_pnl, opened_at, "
        "settles_at, detail, updated_at, source, hold, gone_at, last_seen_at, market_ref")


def detail(p: dict) -> dict:
    d = p.get("detail")
    d = db.jload(d, {}) if isinstance(d, str) else d
    return d if isinstance(d, dict) else {}


def _id(v: Any) -> str:
    return str(v).strip() if isinstance(v, (str, int)) and not isinstance(v, bool) else ""


def account_id(p: dict) -> str:
    return _id(detail(p).get("account_id"))


def reported_id(p: dict) -> str:
    d = detail(p)
    return _id(d.get("reported_id")) or _id(d.get("market_id")) or str(p["id"])


def _time(p: dict) -> float:
    from .cleanup import parse_ts
    observed = parse_ts(detail(p).get("observed_at"))
    return float(observed if observed is not None else p.get("last_seen_at") or p.get("updated_at") or 0)


def _first(p: dict) -> float:
    try:
        return float(detail(p).get("first_seen_at") or p.get("updated_at") or 0)
    except (TypeError, ValueError):
        return 0.0


def dedupe(rows: list[dict], preferred_bid: str = "", *, businesses: dict | None = None,
           trades: dict | None = None) -> list[dict]:
    """Project supplied observations, retaining their reporting provenance."""
    if not rows:
        return []
    if all(p.get("canonical_id") for p in rows):
        return list({p["canonical_id"]: p for p in rows}.values())
    bs = businesses if businesses is not None else {b["id"]: b for b in db.businesses(include_archived=True)}
    ts = trades if trades is not None else {t["id"]: t for t in db.q("SELECT id,business_id FROM trades")}
    accounts: dict[tuple, set] = defaultdict(set)

    def identifiers(p):
        d, raw = detail(p), reported_id(p)
        pid = _id(d.get("market_position_id")) or _id(d.get("position_id"))
        oid = _id(d.get("order_id")) or (raw[6:] if raw.startswith("order:") else "")
        return pid or (raw if not raw.startswith("order:") else ""), oid

    for p in rows:
        venue = (bs.get(p.get("business_id")) or {}).get("market_id") or f"business:{p.get('business_id')}"
        if a := account_id(p):
            pid, oid = identifiers(p)
            if pid:
                accounts[(venue, "position", pid)].add(a)
            if oid:
                accounts[(venue, "order", oid)].add(a)
    specs = []
    order_fills: dict[tuple, set] = defaultdict(set)
    for p in rows:
        bid = p.get("business_id")
        venue = (bs.get(bid) or {}).get("market_id") or f"business:{bid}"
        explicit = account_id(p)
        pid, oid = identifiers(p)
        known = accounts[(venue, "position", pid)] or accounts[(venue, "order", oid)]
        account = ("account", explicit) if explicit else (("account", next(iter(known))) if len(known) == 1 else
                  ("workspace", ""))
        scope = (venue, *account)
        specs.append((p, scope, pid, oid))
        if oid and pid:
            order_fills[(*scope, oid)].add(pid)
    groups: dict[tuple, list] = defaultdict(list)
    for p, scope, pid, oid in specs:
        fills = order_fills.get((*scope, oid), set()) if oid else set()
        if not pid and len(fills) == 1:
            pid = next(iter(fills))
        elif not pid and fills:
            for fill in fills:
                groups[(*scope, "position", fill)].append(p)
            continue
        identity = (*scope, "position" if pid else "order", pid or oid or reported_id(p))
        groups[identity].append(p)
    out = []
    for identity, observations in groups.items():
        def rank(p):
            d, raw = detail(p), reported_id(p)
            filled = bool(_id(d.get("market_position_id")) or _id(d.get("position_id")) or not raw.startswith("order:"))
            return filled, not bool(p.get("gone_at")), _time(p), p.get("business_id") == preferred_bid, str(p.get("id"))
        newest = max(observations, key=rank)
        links = [p for p in observations if p.get("trade_id") in ts]
        attribution = min(links, key=lambda p: (_first(p), p["trade_id"], str(p["id"]))) if links else None
        owner = ts[attribution["trade_id"]]["business_id"] if attribution else min(
            observations, key=lambda p: (float((bs.get(p.get("business_id")) or {}).get("created_at") or 0),
                                         _first(p), str(p.get("business_id")), str(p["id"])))["business_id"]
        p = dict(newest)
        p.update(reporting_business_id=newest["business_id"], business_id=owner,
                 business_name=(bs.get(owner) or {}).get("name", ""),
                 trade_id=attribution["trade_id"] if attribution else None,
                 canonical_id=json.dumps(identity, separators=(",", ":")),
                 report_ids=sorted({str(r["id"]) for r in observations}),
                 reported_business_ids=sorted({str(r["business_id"]) for r in observations}),
                 reported_trade_ids=sorted({r["trade_id"] for r in links}),
                 reports=len(observations))
        out.append(p)
    monitored: dict[tuple, set] = defaultdict(set)
    manual_scopes = {p["canonical_id"]: (*json.loads(p["canonical_id"])[:3], p.get("trade_id")) for p in out}
    for p in out:
        if p.get("source") != "manual" and p.get("trade_id") is not None:
            monitored[manual_scopes[p["canonical_id"]]].update(_keys(p))
    return [p for p in out if not (p.get("source") == "manual" and p.get("trade_id") is not None and _keys(p) and
            _keys(p) <= monitored[manual_scopes[p["canonical_id"]]])]


def _keys(p: dict) -> set[str]:
    ks = detail(p).get("keys")
    if p.get("key"):
        return {str(p["key"])}
    return {str(k) for k in ks if _id(k)} if isinstance(ks, list) else set()


_LINKED = "SELECT lp.business_id FROM trades lt JOIN positions lp ON lp.trade_id=lt.id WHERE lt.business_id=?"
_VENUES = (f"p.business_id=? OR p.business_id IN (SELECT vb.id FROM businesses vb WHERE vb.market_id!='' AND "
           f"vb.market_id IN (SELECT rb.market_id FROM businesses rb WHERE rb.id=? OR rb.id IN ({_LINKED})) "
           f"UNION {_LINKED})")


def snapshot(venues_of: str | None = None) -> list[dict]:
    """Canonical holdings in one indexed join; never limit before deduplication."""
    cols = ", ".join(f"p.{c.strip()}" for c in COLS.split(","))
    where, args = (f" WHERE {_VENUES}", (venues_of,) * 4) if venues_of else ("", ())
    rows = db.q(f"SELECT {cols}, b.market_id a_venue, b.name a_name, b.created_at a_created, "
                "t.id a_trade, t.business_id a_owner, tb.market_id a_owner_venue, tb.name a_owner_name, "
                "tb.created_at a_owner_created FROM positions p LEFT JOIN businesses b ON b.id=p.business_id "
                f"LEFT JOIN trades t ON t.id=p.trade_id LEFT JOIN businesses tb ON tb.id=t.business_id{where}", args)
    businesses, trades = {}, {}
    for p in rows:
        if p["a_venue"] is not None:
            businesses[p["business_id"]] = {"id": p["business_id"], "market_id": p["a_venue"],
                                             "name": p["a_name"], "created_at": p["a_created"]}
        if p["a_trade"] is not None:
            trades[p["a_trade"]] = {"id": p["a_trade"], "business_id": p["a_owner"]}
            businesses[p["a_owner"]] = {"id": p["a_owner"], "market_id": p["a_owner_venue"],
                                        "name": p["a_owner_name"], "created_at": p["a_owner_created"]}
        for k in ("a_venue", "a_name", "a_created", "a_trade", "a_owner", "a_owner_venue", "a_owner_name", "a_owner_created"):
            p.pop(k)
    return dedupe(rows, businesses=businesses, trades=trades)


def for_business(bid: str, rows: list[dict] | None = None) -> list[dict]:
    """The holdings bid owns or reported."""
    return [p for p in (snapshot(venues_of=bid) if rows is None else rows)
            if p["business_id"] == bid or bid in p.get("reported_business_ids", ())]


def duplicate_trade_ids(rows: list[dict]) -> set[int]:
    """Portfolio links whose entire position evidence belongs to another one."""
    reported = {tid for p in rows for tid in p.get("reported_trade_ids", ())}
    owned = {p["trade_id"] for p in rows if p.get("trade_id") is not None}
    return reported - owned


def totals(rows: list[dict]) -> dict:
    """Raw market P&L, including checkout-code results, as the legacy ledger did."""
    def finite(x):
        try:
            v = float(x)
            return v if math.isfinite(v) else 0.0
        except (ValueError, TypeError):
            return 0.0
    live = [p for p in rows if p.get("status") in LIVE and not p.get("gone_at")]
    return {"n": len(rows), "open": len(live),
            "pnl": sum(finite(p.get("realized_pnl") if p.get("realized_pnl") is not None else p.get("pnl_so_far")) for p in rows),
            "held": len({p["key"] for p in live if p.get("key") and p.get("hold") != "released"})}


def settled_results(trades: list[dict], rows: list[dict]) -> dict[int, float | None]:
    """Reconcile cached closed results only where duplicate evidence exists."""
    affected = {tid for p in rows if p.get("reports", 1) > 1 for tid in p.get("reported_trade_ids", ())}
    wanted = {t["id"] for t in trades if t["id"] in affected and t.get("realized_pnl") is not None}
    if not wanted:
        return {}
    from . import portfolio
    full = {}
    ids = sorted(wanted)
    for start in range(0, len(ids), 500):
        batch = ids[start:start + 500]
        full.update({t["id"]: t for t in db.q(f"SELECT * FROM trades WHERE id IN ({','.join('?' for _ in batch)})", batch)})
    evidence: dict[int, list] = defaultdict(list)
    for p in rows:
        for tid in p.get("reported_trade_ids", ()):
            if tid in wanted:
                evidence[tid].append(p)
    result = {}
    for tid in wanted:
        ps = evidence[tid]
        t = full.get(tid)
        keys = {str(ln["key"]) for ln in portfolio.placement_lines(portfolio._parse(t)) if ln.get("key")} if t else set()
        covered = set().union(*(_keys(p) for p in ps)) if ps else set()
        done = all(p.get("status") not in LIVE or p.get("gone_at") for p in ps)
        own = [p for p in ps if p.get("trade_id") == tid]
        meta = db.jload(t.get("meta"), {}) if t else {}
        if isinstance(meta, dict) and meta.get("closed_by"):
            result[tid] = next(r["realized_pnl"] for r in trades if r["id"] == tid) if len(own) == len(ps) else None
            continue
        if keys and keys <= covered and done and all(p.get("realized_pnl") is not None for p in own):
            result[tid] = sum(float(p["realized_pnl"]) for p in own)
        else:
            result[tid] = None
    return result
