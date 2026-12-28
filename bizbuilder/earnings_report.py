from __future__ import annotations

import datetime
import hashlib
import json
import math
import os
import threading
import time
from typing import Any

from . import config, db, events, hub_store

db.register_schema("""
CREATE TABLE IF NOT EXISTS earnings_reports (
  market_id TEXT PRIMARY KEY,
  sig TEXT NOT NULL DEFAULT '',
  status TEXT NOT NULL DEFAULT '',
  sent_at REAL,
  code TEXT,
  why TEXT,
  next_at REAL,
  updated_at REAL NOT NULL DEFAULT 0
);
""")

EVERY_S = 3600
KEEPALIVE_S = 86400
RETRY_S = 300
OLD_HUB_HOLD_S = 6 * 3600
REFUSED_HOLD_S = 86400
DOWN_HOLD_S = 600
MAX_MARKETS = 500
MONTH_DAYS = 30.4375
STATE = "earnings_state"
FEATURE = "earnings"

MARKET_KEYS = ("market_id", "market_version", "kind", "businesses", "trading_businesses", "operator_months", "trades",
               "ended", "realized_pnl_usd", "capital_usd", "period", "excluded", "opportunity")
EXCLUDED_KEYS = ("practice", "no_money", "other_currency")
OPPORTUNITY_KEYS = ("label", "capacity_usd", "net_month_usd", "confidence", "estimated_at")

WORDS = {
    "telemetry_label": "Send market telemetry (market id and event — how many operators run each market) and each "
                       "market's earnings totals",
    "telemetry_tip": "Tell HyperC which markets are being run (market id and event) — it counts operators and "
                     "royalties — and, every hour, each market's totals: real-money trades placed and ended, the "
                     "capital and the realized profit, and the projection robot's estimate (never a trade line, a "
                     "business name or a key). Switching it off deletes those totals at HyperC. While it is on, "
                     "businesses you claim from now on from another member's market also share their anonymized "
                     "results (below). License checks are answered even with telemetry off: when you list or give "
                     "away the last license of a market on HyperC, HyperC asks this app which of your businesses use "
                     "it — their ids and market ids only, never names or data.",
    "telemetry_hint": "While it is on, a business you claim from now on from another member's market shares its "
                      "anonymized final results with that market's publisher — each business has its own switch on "
                      "its Settings tab; businesses claimed before share nothing until you switch them on. A business "
                      "whose switch you turn off is also left out of the market earnings totals.",
    "sent": "earnings totals of {n} market(s) sent to HyperC",
    "deleted": "earnings totals deleted at HyperC ({why})",
}


def _bg_on() -> bool:
    return os.environ.get("HCB_EARNINGS_REPORT", "on").strip().lower() not in ("off", "0", "false", "no")


def _setting_s(key: str, default: float) -> float:
    try:
        v = float(db.get_setting(key, default))
    except (TypeError, ValueError):
        return default
    return v if v > 0 else default


def every_s() -> float:
    return _setting_s("earnings_report_every_s", EVERY_S)


def keepalive_s() -> float:
    return _setting_s("earnings_keepalive_s", KEEPALIVE_S)


def _state() -> dict:
    st = db.get_setting(STATE, {}) or {}
    return dict(st) if isinstance(st, dict) else {}


_state_lock = threading.Lock()


def _save(**kv: Any) -> dict:
    with _state_lock:
        st = {**_state(), **kv}
        db.set_setting(STATE, st)
        return st


def sharing_on() -> bool:
    return bool(db.get_setting("telemetry", True))



def _num(v: Any) -> float | None:
    try:
        x = float(v)
    except (TypeError, ValueError):
        return None
    return x if x == x and abs(x) != float("inf") else None


def iso(ts: Any) -> str | None:
    x = _num(ts)
    if x is None:
        return None
    return datetime.datetime.fromtimestamp(x, datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _businesses() -> list[dict]:
    """Every business of the install, archived ones too (their history is their market's) — tests narrow it."""
    return db.businesses(include_archived=True)


def included(b: dict) -> bool:
    """A business whose results count: not the demo's, and not one whose sharing switch the member turned OFF."""
    if (b.get("meta") or {}).get("demo"):
        return False
    return b.get("share_outcomes") is None or bool(b.get("share_outcomes"))


def _entry(mid: str, cache: dict) -> dict | None:
    if mid not in cache:
        from . import markets
        try:
            cache[mid] = markets.get(mid)
        except Exception:
            cache[mid] = None
    return cache[mid]


def market_of(b: dict, cache: dict | None = None) -> tuple[str, str, int | None] | None:
    """(the market id the hub knows, kind, version) a business reports under — None when the hub has no id for it (an unpublished BYOM market, an unknown market)."""
    from . import appstore, publishing
    cache = cache if cache is not None else {}
    mid = str(b.get("market_id") or "")
    m = _entry(mid, cache)
    if mid.startswith("byom-") or (m is not None and appstore._is_byom(m)):
        cards = publishing._card_ids(b)
        if not cards:
            return None
        card = cards[0]
        meta = b.get("meta") or {}
        info = (meta.get("published_cards") or {}).get(card) if isinstance(meta.get("published_cards"), dict) else None
        pub = meta.get("publication") if isinstance(meta.get("publication"), dict) else {}
        ver = (info or {}).get("version") if isinstance(info, dict) else None
        if ver is None and pub.get("card_id") == card:
            ver = pub.get("version")
        return card, "own", _version(ver)
    if m is not None and appstore.is_registry(m):
        return mid, "registry", None
    if appstore.is_community(m) or mid.startswith("community-"):
        own = bool(((m or {}).get("viewer") or {}).get("owner")) if isinstance((m or {}).get("viewer"), dict) else False
        return mid, "own" if own else "community", _version(appstore.installed_version(b))
    return None


def _version(v: Any) -> int | None:
    return v if isinstance(v, int) and not isinstance(v, bool) and v >= 1 else None


def _practice(t: dict) -> bool:
    return t.get("engine") == "p34-mock" or t.get("pmock") in (1, True, "true", "1")


def _cost(t: dict) -> float:
    """A batch's cost: its placed lines' qty × unit cost (money._line_costs), else trades.capital."""
    from . import money, portfolio
    try:
        p = portfolio._parse(t)
        c = sum(money._line_costs(p, portfolio.placement_lines(p)))
    except Exception:
        c = 0.0
    return c if c > 1e-9 else (_num(t.get("capital")) or 0.0)


def _opportunity(ids: list[str]) -> dict | None:
    """The projection robot's newest estimate among `ids` (labelled an estimate), or None."""
    from . import projections
    if not ids:
        return None
    reps = projections._newest_reports(ids)
    fee = None
    best = None
    for r in sorted(reps.values(), key=lambda r: (-float(r.get("reported_at") or 0), -int(r.get("id") or 0))):
        prim = projections.robot_prim(r.get("doc"))
        if prim is None:
            continue
        best = r
        break
    if best is None:
        return None
    doc = best.get("doc") or {}
    costs = db.jload(best.get("costs"), {}) if isinstance(best.get("costs"), str) else (best.get("costs") or {})
    month = _num((costs or {}).get("month"))
    if month is None:
        b = db.business(best["business_id"])
        month = float(projections.costs(b, time.time())["month"]) if b else 0.0
    try:
        fee = projections.fee_pct()
    except Exception:
        fee = None
    figs = projections.figures(projections.robot_prim(doc), {"month": month}, fee_pct=fee)
    nets = [(figs.get(k) or {}).get("net") for k in ("low", "mid", "high")]
    if all(isinstance(x, (int, float)) for x in nets):
        nets = sorted(nets)
    cap = doc.get("capacity") if isinstance(doc.get("capacity"), dict) else {}
    capacity = _num(cap.get("capital"))
    net = {k: (round(float(v), 2) if isinstance(v, (int, float)) else None) for k, v in zip(("low", "mid", "high"), nets)}
    if capacity is None and net["mid"] is None:
        return None
    conf = doc.get("confidence") if isinstance(doc.get("confidence"), str) else None
    return {"label": "estimate", "capacity_usd": round(capacity, 2) if capacity is not None and capacity >= 0 else None,
            "net_month_usd": net, "confidence": conf, "estimated_at": iso(best.get("reported_at"))}


def snapshot(now: float | None = None) -> list[dict]:
    from . import autopay, projections, shadow
    now = now or time.time()
    cache: dict = {}
    bs = [b for b in _businesses() if included(b)]
    of: dict[str, tuple[str, str, int | None]] = {}
    for b in bs:
        x = market_of(b, cache)
        if x is not None:
            of[b["id"]] = x
    if not of:
        return []
    ids = list(of)
    marks = ",".join("?" * len(ids))
    rows = db.q(f"SELECT t.id, t.business_id, t.status, t.capital, t.realized_pnl, t.lines, t.meta, t.created_at, "
                f"t.committed_at, t.closed_at, t.settled_at, {autopay.NO_MONEY_SQL} no_money, f.engine engine, "
                f"CASE WHEN json_valid(f.params) THEN json_extract(f.params, '$.mock') END pmock FROM trades t "
                f"LEFT JOIN fits f ON f.id=t.fit_id WHERE t.business_id IN ({marks}) AND {shadow.PLACED_TRADE_SQL} "
                f"ORDER BY t.id", ids)
    byid = {b["id"]: b for b in bs}
    out: dict[str, dict] = {}
    for bid, (mid, kind, ver) in of.items():
        m = out.setdefault(mid, {"market_id": mid, "kinds": set(), "versions": set(), "bids": [], "live": 0,
                                 "trading": set(), "first": {}, "trades": 0, "ended": 0, "realized": 0.0,
                                 "capital": 0.0, "from": None, "to": None,
                                 "excluded": {k: 0 for k in EXCLUDED_KEYS}})
        m["kinds"].add(kind)
        if ver is not None:
            m["versions"].add(ver)
        m["bids"].append(bid)
        if byid[bid].get("status") != "archived":
            m["live"] += 1
    live_states = ("committed", "open", "cancel_requested")
    for t in rows:
        bid = t["business_id"]
        if bid not in of:
            continue
        m = out[of[bid][0]]
        if _practice(t):
            m["excluded"]["practice"] += 1
            continue
        if t.get("no_money"):
            m["excluded"]["no_money"] += 1
            continue
        if not projections._usd(byid[bid]):
            m["excluded"]["other_currency"] += 1
            continue
        start = _num(t.get("committed_at")) or _num(t.get("created_at")) or now
        m["trades"] += 1
        m["capital"] += _cost(t)
        m["trading"].add(bid)
        m["first"][bid] = min(m["first"].get(bid, start), start)
        m["from"] = start if m["from"] is None else min(m["from"], start)
        realized = _num(t.get("realized_pnl"))
        if t["status"] not in live_states and realized is not None:
            m["ended"] += 1
            m["realized"] += realized
            end = _num(t.get("closed_at")) or _num(t.get("settled_at"))
            if end is not None:
                m["to"] = end if m["to"] is None else max(m["to"], end)
    result = []
    for mid in sorted(out):
        m = out[mid]
        months = 0.0
        for bid, first in m["first"].items():
            b = byid[bid]
            end = now
            if b.get("status") == "archived":
                from . import archive
                end = _num(archive.info(b).get("at")) or _num(b.get("updated_at")) or now
            months += math.floor(max(0.0, min(now, end) - first) / 86400) / MONTH_DAYS
        kind = "own" if "own" in m["kinds"] else "registry" if "registry" in m["kinds"] else "community"
        to = m["to"] if m["to"] is not None and m["from"] is not None and m["to"] >= m["from"] else None
        result.append({
            "market_id": mid, "market_version": max(m["versions"]) if m["versions"] else None, "kind": kind,
            "businesses": m["live"], "trading_businesses": len(m["trading"]),
            "operator_months": round(months, 2), "trades": m["trades"], "ended": m["ended"],
            "realized_pnl_usd": round(m["realized"], 2), "capital_usd": round(max(0.0, m["capital"]), 2),
            "period": {"from": iso(m["from"]), "to": iso(to)}, "excluded": m["excluded"],
            "opportunity": _opportunity(m["bids"])})
    return result


def sig(market: dict) -> str:
    return hashlib.sha256(json.dumps(market, sort_keys=True, separators=(",", ":")).encode()).hexdigest()



def _install() -> str:
    from . import robot_models
    return robot_models.install()


def _held(st: dict, now: float) -> bool:
    return float(st.get("held_until") or 0) > now


def _hold(seconds: float, why: str, now: float) -> None:
    _save(held_until=now + seconds, why=why)


def _retry_after(e: hub_store.HubError) -> float:
    d = (e.data or {}).get("detail") if isinstance(e.data, dict) else None
    v = _num((d or {}).get("retry_after_seconds")) if isinstance(d, dict) else None
    return max(60.0, min(v if v is not None else 600.0, 6 * 3600.0))


def _delete(now: float, why: str) -> bool:
    """DELETE this install's rows at the hub; True when done (or nothing can be there: a hub without the route)."""
    try:
        r = hub_store.call("DELETE", "/v1/earnings", params={"install_id": _install()}, timeout=30,
                           headers={"X-HCB-Install": _install()})
        n = (hub_store.json_of(r) or {}).get("deleted")
    except hub_store.HubDown as e:
        if e.missing:
            n = 0
        else:
            _hold(DOWN_HOLD_S if not _state().get("delete_due") else RETRY_S, "hub_down", now)
            return False
    except hub_store.HubError as e:
        if e.status == 429:
            _hold(_retry_after(e), "too_many_reports", now)
        else:
            _hold(OLD_HUB_HOLD_S, e.code or f"hub_{e.status}", now)
        return False
    db.x("DELETE FROM earnings_reports")
    _save(delete_due=None, deleted_at=now)
    events.emit("system", WORDS["deleted"].format(why=why) + (f": {n} row(s)" if isinstance(n, int) else ""))
    return True


def _put(markets: list[dict], now: float) -> dict:
    body = {"schema": 1, "install_id": _install(), "app_version": config.VERSION, "as_of": iso(now),
            "markets": markets}
    r = hub_store.call("PUT", "/v1/earnings", json=body, timeout=60, headers={"X-HCB-Install": _install()})
    return hub_store.json_of(r)


def _record(markets: list[dict], answer: dict, now: float) -> dict:
    by = {m["market_id"]: m for m in markets}
    acc = [x for x in answer.get("accepted") or [] if isinstance(x, str) and x in by]
    ref = [x for x in answer.get("refused") or [] if isinstance(x, dict) and x.get("market_id") in by]
    for mid in acc:
        db.x("INSERT INTO earnings_reports(market_id, sig, status, sent_at, code, why, next_at, updated_at) "
             "VALUES(?,?,?,?,?,?,?,?) ON CONFLICT(market_id) DO UPDATE SET sig=excluded.sig, status=excluded.status, "
             "sent_at=excluded.sent_at, code=NULL, why=NULL, next_at=NULL, updated_at=excluded.updated_at",
             (mid, sig(by[mid]), "sent", now, None, None, None, now))
    for x in ref:
        mid = x["market_id"]
        db.x("INSERT INTO earnings_reports(market_id, sig, status, sent_at, code, why, next_at, updated_at) "
             "VALUES(?,?,?,?,?,?,?,?) ON CONFLICT(market_id) DO UPDATE SET sig=excluded.sig, status=excluded.status, "
             "code=excluded.code, why=excluded.why, next_at=excluded.next_at, updated_at=excluded.updated_at",
             (mid, sig(by[mid]), "refused", None, str(x.get("code") or "")[:40] or None,
              str(x.get("why") or "")[:300] or None, now + REFUSED_HOLD_S, now))
    return {"accepted": acc, "refused": [{"market_id": x["market_id"], "code": x.get("code")} for x in ref]}


def due(markets: list[dict], now: float) -> tuple[list[dict], list[str]]:
    """(the markets to send now, the market ids sent before that the snapshot no longer has)."""
    have = {r["market_id"]: r for r in db.q("SELECT * FROM earnings_reports")}
    keep = keepalive_s()
    out = []
    for m in markets:
        r = have.get(m["market_id"])
        if r is None:
            out.append(m)
            continue
        if r["status"] == "refused" and float(r["next_at"] or 0) > now:
            continue
        if r["status"] != "sent" or r["sig"] != sig(m) or now - float(r["sent_at"] or 0) >= keep:
            out.append(m)
    ids = {m["market_id"] for m in markets}
    gone = [mid for mid, r in have.items() if r["status"] == "sent" and mid not in ids]
    return out, gone


_lock = threading.Lock()


def run_pass(now: float | None = None) -> dict:
    if not _lock.acquire(blocking=False):
        return {"did": "busy"}
    try:
        return _pass(now or time.time())
    finally:
        _lock.release()


def _pass(now: float) -> dict:
    _save(last_at=now)
    if not hub_store.key():
        return {"did": "idle", "why": "no_key"}
    st = _state()
    if _held(st, now):
        return {"did": "held", "why": st.get("why"), "until": st.get("held_until")}
    if not hub_store.has(FEATURE):
        if (st.get("delete_due") or st.get("reset")) and not hub_store.health_doc().get("down"):
            _save(delete_due=None, reset=None)
        return {"did": "idle", "why": "hub_without_earnings"}
    out: dict[str, Any] = {}
    reset = bool(st.get("reset"))
    if st.get("delete_due") or (reset and sharing_on()):
        if not _delete(now, str(st.get("delete_due") or "a business left out")):
            return {"did": "held", "why": _state().get("why")}
        out["deleted"] = True
        _save(reset=None)
    if not sharing_on():
        if st.get("reset"):
            _save(reset=None)
        return {"did": "deleted" if out.get("deleted") else "idle", "why": "telemetry_off"}
    markets = snapshot(now)
    send, gone = due(markets, now)
    if gone and not out.get("deleted"):
        if not _delete(now, "a market left the report"):
            return {"did": "held", "why": _state().get("why")}
        out["deleted"] = True
        send, _ = due(markets, now)
    if not send:
        return {"did": "deleted" if out.get("deleted") else "nothing", "markets": len(markets), **out}
    send = send[:MAX_MARKETS]
    try:
        answer = _put(send, now)
    except hub_store.HubDown as e:
        _hold(OLD_HUB_HOLD_S if e.missing else DOWN_HOLD_S, "hub_old" if e.missing else "hub_down", now)
        return {"did": "held", "why": "hub_old" if e.missing else "hub_down", **out}
    except hub_store.HubError as e:
        if e.status == 429:
            _hold(_retry_after(e), "too_many_reports", now)
        elif e.status == 422:
            _hold(every_s(), e.code or "invalid", now)
        else:
            _hold(OLD_HUB_HOLD_S, e.code or f"hub_{e.status}", now)
        return {"did": "held", "why": _state().get("why"), "status": e.status, **out}
    rec = _record(send, answer, now)
    _save(held_until=None, why=None, sent_at=now, last={"accepted": len(rec["accepted"]),
                                                        "refused": len(rec["refused"])})
    if rec["accepted"]:
        events.emit("system", WORDS["sent"].format(n=len(rec["accepted"])))
    return {"did": "sent", "markets": len(markets), "sent": len(send), **rec, **out}



def sharing_changed(*, telemetry: bool | None = None, business_off: bool = False, why: str = "") -> None:
    """The member changed what is shared: telemetry off → this install's rows are deleted at the hub; telemetry on → everything is sent again; a business switched off → delete, then send the rest (G2)."""
    if telemetry is False:
        _save(delete_due=why or "telemetry switched off", reset=None, held_until=None)
    elif telemetry is True:
        db.x("DELETE FROM earnings_reports")
        _save(held_until=None)
    if business_off:
        _save(reset=True, held_until=None)
    _kick()


_bg: dict[str, Any] = {"thread": None, "last": 0.0}


def _pass_guarded() -> None:
    try:
        run_pass()
    except Exception as e:
        events.emit("error", f"earnings report failed: {type(e).__name__}: {str(e)[:300]}")


def _start() -> None:
    t = _bg["thread"]
    if t is not None and t.is_alive():
        return
    _bg["last"] = time.time()
    _bg["thread"] = threading.Thread(target=_pass_guarded, daemon=True, name="earnings-report")
    _bg["thread"].start()


def _kick() -> None:
    if _bg_on():
        _start()


def tick() -> None:
    """ops.tick: a pass every `earnings_report_every_s` in a background thread — every RETRY_S while a DELETE or a resend is due."""
    if not _bg_on():
        return
    now = time.time()
    st = _state()
    gap = RETRY_S if (st.get("delete_due") or st.get("reset")) else every_s()
    if now - _bg["last"] < gap:
        return
    _start()


def view() -> dict:
    """What was sent (support diagnostics, the state review): the switch, the last pass, each market's row."""
    st = _state()
    return {"on": sharing_on(), "state": {k: st.get(k) for k in ("held_until", "why", "delete_due", "reset", "sent_at",
                                                                   "last_at", "deleted_at", "last")},
            "markets": db.q("SELECT market_id, status, sent_at, code, why, next_at FROM earnings_reports ORDER BY "
                            "market_id")}
