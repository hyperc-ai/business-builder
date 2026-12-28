"""Market history: the reconstruction of a market's past sessions."""
from __future__ import annotations

import concurrent.futures
import datetime as dt
import json
import math
import os
import pathlib
import sys
import threading
import time
from typing import Any

import httpx
from fastapi import APIRouter, HTTPException

from . import config, db, p34

router = APIRouter()

MARKETS = ("m15", "m45", "h2", "h10")
MIN_WINDOW, MAX_WINDOW = 8, 480
LIVE_TTL = 30.0
SETTLED_TTL = 6 * 3600.0
TAPE_SPAN, STATS_SPAN = 500, 400
KEEP_TICKS = 600

_transport: httpx.BaseTransport | None = None
_client: httpx.Client | None = None
_lock = threading.Lock()
_cache: dict[str, tuple[float, float, Any]] = {}
_rows: dict[tuple[str, str, int], tuple[float, Any]] = {}
_live: dict[tuple[str, int], tuple[float, int, dict]] = {}
_summaries: dict[tuple[str, str], tuple[tuple, bytes | str]] = {}
_gates: dict[str, threading.Lock] = {}
_failed: dict[str, tuple[float, tuple, int, str]] = {}
_pool = concurrent.futures.ThreadPoolExecutor(max_workers=6, thread_name_prefix="t5market")


def set_transport(transport: httpx.BaseTransport | None) -> None:
    """Send every exchange call through `transport` (tests use httpx.MockTransport); forgets the cache."""
    global _transport, _client
    with _lock:
        _transport, _client = transport, None
        _cache.clear()
        _rows.clear()
        _live.clear()
        _summaries.clear()


def _http() -> httpx.Client:
    global _client
    with _lock:
        if _client is None:
            _client = httpx.Client(transport=_transport, timeout=httpx.Timeout(20.0, connect=6.0), follow_redirects=True,
                                   headers={"User-Agent": config.USER_AGENT, "Accept": "application/json"})
        return _client


def _why(r: httpx.Response) -> str:
    try:
        d = r.json().get("detail")
    except (ValueError, AttributeError):
        d = None
    return f" — {str(d)[:200]}" if d else ""


def _host(base: str) -> str:
    return (httpx.URL(base).host or base) if base else "t5market"


def _get(path: str, params: dict | None = None, ttl: float = LIVE_TTL, tag: str = "", *,
         base: str | None = None) -> Any:
    """GET /api/v1/<path> of the exchange (JSON), cached `ttl` seconds (0 = not cached)."""
    root = (base or config.T5MARKET_URL).rstrip("/")
    who = _host(root) if base else "t5market"
    key = f"{root}|{path}?{sorted((params or {}).items())}#{tag}"
    hit = _cache.get(key)
    if hit and time.time() - hit[0] < hit[1]:
        return hit[2]
    try:
        r = _http().get(f"{root}/api/v1/{path}", params=params, **({"follow_redirects": False} if base else {}))
    except httpx.TimeoutException:
        raise HTTPException(502, f"{who}: the exchange did not answer in time — try again in a minute") from None
    except httpx.HTTPError as e:
        raise HTTPException(502, f"{who}: cannot reach the exchange ({type(e).__name__})") from None
    if r.status_code != 200:
        raise HTTPException(502, f"{who}: /{path} answered HTTP {r.status_code}{_why(r)}")
    try:
        data = r.json()
    except ValueError:
        raise HTTPException(502, f"{who}: /{path} did not answer JSON") from None
    if ttl > 0:
        with _lock:
            if len(_cache) > 64:
                now = time.time()
                for k in [k for k, v in _cache.items() if now - v[0] >= v[1]]:
                    _cache.pop(k, None)
                if len(_cache) > 500:
                    _cache.clear()
            _cache[key] = (time.time(), ttl, data)
    return data


def _settled_upto(st: dict) -> int:
    v = st.get("last_settled_tick")
    return int(v) if isinstance(v, (int, float)) else st["current_tick"] - 9


def _market(m: str) -> str:
    if m not in MARKETS:
        raise HTTPException(422, "market: m15 | m45 | h2 | h10")
    return m


def _status(m: str) -> dict:
    """The market's status."""
    key = f"status:{m}"
    hit = _cache.get(key)
    if not (hit and time.time() - hit[0] < hit[1]):
        st = _get(f"markets/{m}", ttl=0)
        if not isinstance(st, dict) or not isinstance(st.get("current_tick"), int):
            raise HTTPException(502, "t5market: unexpected market status")
        left = float(st.get("seconds_to_close") or 0)
        hit = (time.time(), max(1.0, min(LIVE_TTL, left + 1)), st)
        _cache[key] = hit
    st = dict(hit[2])
    st["seconds_to_close"] = max(0.0, float(st.get("seconds_to_close") or 0) - (time.time() - hit[0]))
    return st



def exchange_status(m: str, base: str | None = None) -> dict:
    st = _get(f"markets/{_market(m)}", ttl=LIVE_TTL, base=base)
    if not isinstance(st, dict) or not isinstance(st.get("current_tick"), int) or isinstance(st["current_tick"], bool):
        raise HTTPException(502, f"{_host(base) if base else 't5market'}: unexpected market status")
    return st


def exchange_history(m: str, tick: int, base: str | None = None) -> dict:
    return _get(f"markets/{_market(m)}/history", {"from_tick": int(tick), "to_tick": int(tick)}, ttl=0, base=base)


def exchange_try(path: str, params: dict | None, base: str) -> tuple[str, Any]:
    root = base.rstrip("/")
    try:
        r = _http().get(f"{root}/api/v1/{path}", params=params, follow_redirects=False)
    except httpx.TimeoutException:
        return "network", f"{_host(root)} did not answer in time"
    except httpx.HTTPError as e:
        return "network", f"cannot reach {_host(root)} ({type(e).__name__})"
    if r.status_code >= 500 or r.status_code == 429:
        return "network", f"{_host(root)}: /{path} answered HTTP {r.status_code}{_why(r)}"
    if r.status_code != 200:
        return "answer", f"{_host(root)}: /{path} answered HTTP {r.status_code}{_why(r)}"
    try:
        return "ok", r.json()
    except ValueError:
        return "answer", f"{_host(root)}: /{path} did not answer JSON"


def _kept(m: str, kind: str, t: int) -> tuple[float, Any] | None:
    v = _rows.get((m, kind, t))
    return v if v and time.time() - v[0] < SETTLED_TTL else None


def _keep(m: str, kind: str, t: int, row: Any) -> None:
    _rows[(m, kind, t)] = (time.time(), row)


def _prune_rows() -> None:
    if len(_live) > len(MARKETS) * 40:
        now = time.time()
        for k in [k for k, v in list(_live.items()) if now - v[0] >= LIVE_TTL]:
            _live.pop(k, None)
    if len(_rows) <= len(MARKETS) * 2 * KEEP_TICKS:
        return
    with _lock:
        newest: dict[tuple[str, str], int] = {}
        for m, kind, t in list(_rows):
            newest[(m, kind)] = max(newest.get((m, kind), t), t)
        for k in [k for k in list(_rows) if k[2] < newest[(k[0], k[1])] - KEEP_TICKS]:
            _rows.pop(k, None)


def _tape(m: str, a: int, b: int, cur: int) -> list[dict]:
    """Session tape rows a..b while session `cur` is open."""
    if b < a:
        return []
    got: dict[int, dict] = {}
    now = time.time()
    for t in range(a, b + 1):
        v = _kept(m, "tape", t)
        lv = _live.get((m, t))
        if v:
            got[t] = v[1]
        elif lv and lv[1] == cur and now - lv[0] < LIVE_TTL:
            got[t] = lv[2]
    missing = [t for t in range(a, b + 1) if t not in got]
    if missing:
        for lo in range(missing[0], b + 1, TAPE_SPAN):
            hi = min(b, lo + TAPE_SPAN - 1)
            for r in (_get(f"markets/{m}/tape", {"from_tick": lo, "to_tick": hi}, ttl=0) or {}).get("rows") or []:
                t = r.get("tick") if isinstance(r, dict) else None
                if not isinstance(t, int) or not a <= t <= b:
                    continue
                got[t] = r
                if r.get("settled") and r.get("recorded"):
                    _keep(m, "tape", t, r)
                else:
                    _live[(m, t)] = (now, cur, r)
        _prune_rows()
    return [got[t] for t in range(a, b + 1) if t in got]


FAMILY_FIELDS = ("n", "sv", "mean_cost", "mean_margin", "house_n", "house_pnl", "user_n", "user_pnl",
                 "observed_profitable_rate", "regime_rate", "censored_rate")


def _compact_stats(r: dict) -> dict:
    fams = {}
    for c, f in (r.get("families") or {}).items():
        if isinstance(f, dict) and str(c).isdigit():
            fams[int(c)] = {k: f.get(k) for k in FAMILY_FIELDS}
    return {"tick": r["tick"], "families": fams}


def _stats(m: str, a: int, b: int) -> list[dict]:
    """Per-family statistics of the settled sessions a..b (compact)."""
    if b < a:
        return []
    got: dict[int, dict | None] = {}
    for t in range(a, b + 1):
        v = _kept(m, "stats", t)
        if v:
            got[t] = v[1]
    missing = [t for t in range(a, b + 1) if t not in got]
    if missing:
        for lo in range(missing[0], missing[-1] + 1, STATS_SPAN + 1):
            hi = min(missing[-1], lo + STATS_SPAN)
            data = _get(f"markets/{m}/stats", {"from_tick": lo, "to_tick": hi}, ttl=0) or {}
            rows = {r["tick"]: r for r in data.get("rows") or [] if isinstance(r, dict) and isinstance(r.get("tick"), int)}
            for t in range(lo, hi + 1):
                got[t] = _compact_stats(rows[t]) if t in rows else None
                _keep(m, "stats", t, got[t])
        _prune_rows()
    return [got[t] for t in range(a, b + 1) if got.get(t)]


def _names() -> dict[int, str]:
    data = _get("catalog", ttl=SETTLED_TTL) or {}
    return {int(f["cluster"]): str(f.get("name") or f"Family {f['cluster']}") for f in data.get("families") or []
            if isinstance(f, dict) and isinstance(f.get("cluster"), int)}


def _f(v: Any) -> float:
    return float(v) if isinstance(v, (int, float)) and math.isfinite(v) else 0.0


def _thin(series: list[float], n: int = 48) -> list[float]:
    if len(series) <= n:
        return series
    step = (len(series) - 1) / (n - 1)
    return [series[round(i * step)] for i in range(n)]


def family_rows(stats: list[dict], names: dict[int, str]) -> tuple[list[dict], dict]:
    """The terminal's families table over settled sessions (`_family_rows` in the exchange's xgames/web/manual.py)."""
    fam: dict[int, dict] = {}
    for st in stats:
        for c, f in st["families"].items():
            h = fam.setdefault(c, {"cluster": c, "name": names.get(c) or f"Family {c}", "sv": None, "sessions": 0, "listed": 0,
                                   "cost_w": 0.0, "margin_w": 0.0, "house_n": 0, "house_pnl": 0.0, "user_n": 0, "user_pnl": 0.0,
                                   "executed": 0, "profitable": 0.0, "downside": 0.0, "sold_out": 0.0, "cum": [], "run": 0.0})
            n, ex = int(_f(f.get("n"))), int(_f(f.get("house_n")) + _f(f.get("user_n")))
            h["sessions"] += 1
            h["listed"] += n
            h["cost_w"] += _f(f.get("mean_cost")) * n
            h["margin_w"] += _f(f.get("mean_margin")) * n
            h["house_n"] += int(_f(f.get("house_n")))
            h["house_pnl"] += _f(f.get("house_pnl"))
            h["user_n"] += int(_f(f.get("user_n")))
            h["user_pnl"] += _f(f.get("user_pnl"))
            h["executed"] += ex
            h["profitable"] += _f(f.get("observed_profitable_rate")) * ex
            h["downside"] += _f(f.get("regime_rate")) * ex
            h["sold_out"] += _f(f.get("censored_rate")) * ex
            if isinstance(f.get("sv"), (int, float)):
                h["sv"] = f["sv"]
            h["run"] += _f(f.get("house_pnl"))
            h["cum"].append(round(h["run"], 2))
    rows = []
    for h in fam.values():
        ex, listed = h["executed"], h["listed"]
        rows.append({"cluster": h["cluster"], "name": h["name"], "sv": h["sv"], "sessions": h["sessions"], "listed": listed,
                     "mean_cost": round(h["cost_w"] / listed, 3) if listed else None,
                     "mean_margin": round(h["margin_w"] / listed, 3) if listed else None,
                     "house_n": h["house_n"], "house_pnl": round(h["house_pnl"], 2),
                     "house_pnl_mean": round(h["house_pnl"] / max(h["house_n"], 1), 3),
                     "user_n": h["user_n"], "user_pnl": round(h["user_pnl"], 2), "executed": ex,
                     "exec_rate": round(ex / listed, 4) if listed else None,
                     "profitable": round(h["profitable"] / ex, 4) if ex else None,
                     "downside": round(h["downside"] / ex, 4) if ex else None,
                     "sold_out": round(h["sold_out"] / ex, 4) if ex else None,
                     "spark": _thin(h["cum"])})
    rows.sort(key=lambda r: -r["house_pnl_mean"])
    totals = {"sessions": len(stats), "listed": sum(r["listed"] for r in rows), "executed": sum(r["executed"] for r in rows),
              "house_n": sum(r["house_n"] for r in rows), "house_pnl": round(sum(r["house_pnl"] for r in rows), 2),
              "user_n": sum(r["user_n"] for r in rows), "user_pnl": round(sum(r["user_pnl"] for r in rows), 2),
              "from_tick": stats[0]["tick"] if stats else None, "to_tick": stats[-1]["tick"] if stats else None}
    return rows, totals


def _seq(key: str) -> int:
    tail = str(key).rsplit("-", 1)[-1]
    return int(tail) if tail.isdigit() else 0


def executions(trades: list[dict], names: dict[int, str]) -> list[dict]:
    """Time & sales of one session: the observable fields of each execution, newest listing first."""
    out = []
    for t in trades or []:
        if not isinstance(t, dict):
            continue
        c = t.get("cluster")
        settled = bool(t.get("settled"))
        qty, cost = _f(t.get("qty")), _f(t.get("unit_cost"))
        so_far = None
        if not settled and isinstance(t.get("revenue_so_far"), (int, float)):
            so_far = round(_f(t.get("revenue_so_far")) - _f(t.get("cost_basis")) - _f(t.get("holding_cost_so_far")), 2)
        out.append({"tick": t.get("tick"), "key": t.get("offer_key") or "", "seq": _seq(t.get("offer_key") or ""),
                    "cluster": c, "family": names.get(c) or (f"Family {c}" if c is not None else "—"),
                    "actor": "desk" if t.get("actor") == "house" else "holder", "qty": t.get("qty"),
                    "unit_cost": t.get("unit_cost"), "list_price": t.get("list_price"),
                    "margin": round(_f(t.get("list_price")) - cost, 4) if t.get("list_price") is not None else None,
                    "capital": round(qty * cost, 2), "settled": settled,
                    "revealed": t.get("revealed_ticks"), "horizon": t.get("horizon"),
                    "sold": t.get("units_sold") if settled else t.get("units_sold_so_far"),
                    "pnl": t.get("realized_pnl") if settled else None, "pnl_so_far": so_far,
                    "sold_out": t.get("sold_out"), "downside": t.get("regime"), "surcharge": t.get("surcharge")})
    out.sort(key=lambda r: -r["seq"])
    return out


def menu_summary(rows: list[dict], names: dict[int, str], bins: int = 18) -> dict:
    """What a closed session's menu became: executed vs rejected deals, per family, and where on the cost axis the executed ones sat."""
    fam: dict[Any, dict] = {}
    count = {"observed": 0, "rejected": 0, "unrecorded": 0}
    costs, ex_costs = [], []
    for r in rows or []:
        if not isinstance(r, dict):
            continue
        s = r.get("status")
        count[s if s in count else "unrecorded"] += 1
        c = r.get("cluster")
        f = fam.setdefault(c, {"cluster": c, "name": names.get(c) or r.get("sku_family") or f"Family {c}", "listed": 0,
                               "executed": 0, "cost_ex": 0.0, "cost_rej": 0.0, "rejected": 0, "units": 0.0, "desk_pnl": 0.0,
                               "holder_pnl": 0.0, "settled_n": 0, "profitable": 0, "downside": 0, "margin": 0.0})
        f["listed"] += 1
        cost = r.get("unit_cost")
        if isinstance(cost, (int, float)):
            costs.append(cost)
        f["margin"] += _f(r.get("margin"))
        if s == "observed":
            f["executed"] += 1
            f["cost_ex"] += _f(cost)
            if isinstance(cost, (int, float)):
                ex_costs.append(cost)
            for t in r.get("trades") or []:
                f["units"] += _f(t.get("qty"))
                if t.get("settled"):
                    pnl = _f(t.get("realized_pnl"))
                    f["desk_pnl" if t.get("actor") == "house" else "holder_pnl"] += pnl
                    f["settled_n"] += 1
                    f["profitable"] += int(pnl > 0)
                    f["downside"] += int(bool(t.get("regime")))
        elif s == "rejected":
            f["rejected"] += 1
            f["cost_rej"] += _f(cost)
    fams = []
    for f in fam.values():
        fams.append({"cluster": f["cluster"], "name": f["name"], "listed": f["listed"], "executed": f["executed"],
                     "exec_rate": round(f["executed"] / f["listed"], 4) if f["listed"] else None,
                     "cost_executed": round(f["cost_ex"] / f["executed"], 3) if f["executed"] else None,
                     "cost_rejected": round(f["cost_rej"] / f["rejected"], 3) if f["rejected"] else None,
                     "margin_mean": round(f["margin"] / f["listed"], 3) if f["listed"] else None,
                     "units": f["units"], "desk_pnl": round(f["desk_pnl"], 2), "holder_pnl": round(f["holder_pnl"], 2),
                     "settled_n": f["settled_n"],
                     "profitable": round(f["profitable"] / f["settled_n"], 4) if f["settled_n"] else None,
                     "downside": round(f["downside"] / f["settled_n"], 4) if f["settled_n"] else None})
    fams.sort(key=lambda r: (-r["executed"], -r["listed"]))
    hist = None
    if costs:
        lo, hi = min(costs), max(costs)
        if hi - lo < 1e-9:
            hi = lo + 1.0
        width = (hi - lo) / bins
        listed, executed = [0] * bins, [0] * bins
        for v in costs:
            listed[min(bins - 1, int((v - lo) / width))] += 1
        for v in ex_costs:
            executed[min(bins - 1, int((v - lo) / width))] += 1
        hist = {"edges": [round(lo + i * width, 4) for i in range(bins + 1)], "listed": listed, "executed": executed}
    return {"listed": sum(count.values()), "executed": count["observed"], "rejected": count["rejected"],
            "unrecorded": count["unrecorded"], "families": fams, "cost_hist": hist}


def _gather(jobs: dict[str, Any]) -> tuple[dict, dict]:
    """Run independent exchange calls side by side; a failing part is reported, not fatal."""
    futs = {k: _pool.submit(fn) for k, fn in jobs.items()}
    out, errors = {}, {}
    for k, f in futs.items():
        try:
            out[k] = f.result(timeout=90)
        except HTTPException as e:
            errors[k] = str(e.detail)
        except Exception as e:
            errors[k] = f"t5market: {type(e).__name__}"
    return out, errors


STATUS_FIELDS = ("current_tick", "tick_opened_at", "tick_closes_at", "seconds_to_close", "last_settled_tick",
                 "settlement_horizon_ticks", "fulfilment_fee_per_unit", "holding_cost_per_unit_per_tick",
                 "leftover_writeoff_fraction", "quote", "menu_size", "max_qty", "quotes_velocity")


@router.get("/api/history/t5market/{market}")
def t5_terminal(market: str, window: int = 120):
    m = _market(market)
    if not MIN_WINDOW <= window <= MAX_WINDOW:
        raise HTTPException(422, f"window: {MIN_WINDOW} … {MAX_WINDOW} sessions")
    st = _status(m)
    cur = st["current_tick"]
    last_closed = cur - 1
    last_settled = min(_settled_upto(st), last_closed)
    lo = max(0, last_closed - window + 1)
    out, errors = _gather({
        "rows": lambda: _tape(m, lo, last_closed, cur),
        "coverage": lambda: _get(f"markets/{m}/coverage"),
        "book": lambda: _get(f"markets/{m}/book", {"levels": 12, "window": 48}, tag=str(cur)),
        "ticker": lambda: (_get("ticker") or {}).get("markets") or [],
        "names": _names,
        "stats": lambda: _stats(m, lo, last_settled),
        "trades": lambda: (_get(f"markets/{m}/trades", {"from_tick": last_closed, "to_tick": last_closed, "limit": 10000},
                                tag=str(cur)) or {}).get("trades") or [],
    })
    if "rows" in errors:
        raise HTTPException(502, errors["rows"])
    names = out.get("names") or {}
    fams, totals = family_rows(out.get("stats") or [], names)
    execs = executions(out.get("trades") or [], names)
    rows = out["rows"]
    return {"market": m, "label": st.get("label") or m, "interval": st.get("interval"),
            "interval_seconds": st.get("interval_seconds"), "status": {k: st.get(k) for k in STATUS_FIELDS},
            "window": window, "from_tick": lo, "last_closed": last_closed, "last_settled": last_settled,
            "rows": rows, "missing": sum(1 for r in rows if not r.get("recorded")),
            "coverage": out.get("coverage"), "book": out.get("book"), "ticker": out.get("ticker") or [],
            "last_close": {"tick": last_closed, "count": len(execs), "executions": execs[:60]},
            "families": fams, "family_totals": totals, "errors": errors,
            "url": f"{config.T5MARKET_URL}/explore/{m}", "fetched_at": time.time()}


@router.get("/api/history/t5market/{market}/session/{tick}")
def t5_session(market: str, tick: int):
    """One closed session: its tape row, every execution (time & sales) and what its menu became."""
    m = _market(market)
    st = _status(m)
    cur = st["current_tick"]
    if tick < 0 or tick >= cur:
        raise HTTPException(404, f"session #{tick} has not closed yet" if tick >= cur else "no such session")
    settled = tick <= _settled_upto(st)
    key = f"session:{m}:{tick}:{settled}"
    hit = _cache.get(key)
    if hit and time.time() - hit[0] < hit[1]:
        return hit[2]
    out, errors = _gather({
        "row": lambda: _tape(m, tick, tick, cur),
        "names": _names,
        "trades": lambda: (_get(f"markets/{m}/trades", {"from_tick": tick, "to_tick": tick, "limit": 10000}, ttl=0)
                           or {}).get("trades") or [],
        "menu": lambda: (_get(f"markets/{m}/history", {"from_tick": tick, "to_tick": tick}, ttl=0) or {}).get("rows") or [],
    })
    if "row" in errors and "trades" in errors:
        raise HTTPException(502, errors["row"])
    names = out.get("names") or {}
    rows = out.get("row") or []
    res = {"market": m, "label": st.get("label") or m, "tick": tick, "settled": settled, "current_tick": cur,
           "last_closed": cur - 1, "interval_seconds": st.get("interval_seconds"),
           "horizon": st.get("settlement_horizon_ticks"), "row": rows[0] if rows else None,
           "executions": executions(out.get("trades") or [], names),
           "menu": menu_summary(out["menu"], names) if "menu" in out else None,
           "errors": errors, "url": f"{config.T5MARKET_URL}/explore/{m}/tick/{tick}"}
    if not errors:
        _cache[key] = (time.time(), SETTLED_TTL if settled else LIVE_TTL, res)
    return res


@router.get("/api/orderbook")
def orderbook(market: str = "m15", cluster: str = "", levels: int = 12, window: int = 48):
    """The reconstructed book of one session market (kept for older links and robots)."""
    m = _market(market)
    if cluster and not cluster.isdigit():
        raise HTTPException(422, "cluster: a family number")
    params: dict[str, Any] = {"levels": max(2, min(levels, 40)), "window": max(8, min(window, 400))}
    if cluster:
        params["cluster"] = int(cluster)
    return _get(f"markets/{m}/book", params)



BUCKETS = ("auto", "day", "week", "session")
MAX_PERIODS = 400
ROLES = {
    "key": ("key", "sku", "asin", "item_id", "offer_key", "deal_id", "id"),
    "T": ("T", "t"),
    "menu": ("menu", "menu_id", "session", "tick"),
    "date": ("date", "menu_date", "decision_date", "day", "datetime", "timestamp", "ts", "time", "listed_at",
             "created_at", "snapshot_date"),
    "qty": ("qty", "quantity", "units", "volume", "order_qty"),
    "price": ("unit_price", "price", "list_price", "sale_price", "resale_price", "sell_price"),
    "cost": ("unit_cost", "lcogs", "cost", "landed_cost", "unit_landed_cost", "buy_price"),
    "chosen": ("historically_chosen", "chosen", "taken", "is_chosen", "executed", "selected"),
    "available": ("historically_available", "available", "is_available"),
    "profit": ("profit", "realized_profit", "realised_profit", "pnl", "realized_pnl"),
}
NUMERIC = ("T", "qty", "price", "cost", "profit")
_WANTED = {n.lower() for names in ROLES.values() for n in names}


def _numeric(s: pd.Series) -> pd.Series:
    import pandas as pd
    if pd.api.types.is_bool_dtype(s):
        return s.astype(float)
    return pd.to_numeric(s, errors="coerce")


def _as_dates(s: pd.Series) -> pd.Series | None:
    """The column as UTC timestamps, or None when it is not a date column."""
    import pandas as pd
    try:
        if pd.api.types.is_datetime64_any_dtype(s):
            d = pd.to_datetime(s, utc=True)
        elif pd.api.types.is_bool_dtype(s):
            return None
        elif pd.api.types.is_numeric_dtype(s):
            v = pd.to_numeric(s, errors="coerce")
            med = v.median()
            if not (isinstance(med, (int, float)) and math.isfinite(med)) or med < 1e8:
                return None
            d = pd.to_datetime(v, unit="ms" if med > 1e11 else "s", utc=True, errors="coerce")
        else:
            d = pd.to_datetime(s.astype("string"), utc=True, errors="coerce", format="mixed")
    except (ValueError, TypeError, OverflowError):
        return None
    return d if len(d) and d.notna().mean() >= 0.5 else None


def detect_columns(df: pd.DataFrame) -> dict[str, str]:
    """role -> column of `df` (see ROLES); a numeric role needs mostly numeric values."""
    import pandas as pd
    found: dict[str, str] = {}
    lower = {str(c).lower(): c for c in df.columns}
    sample = lambda c: df[c].dropna().head(5000)
    for role, names in ROLES.items():
        if role == "date":
            continue
        for n in names:
            c = n if n in df.columns else lower.get(n.lower())
            if c is None or c in found.values():
                continue
            if role in NUMERIC:
                s = sample(c)
                if len(s) and _numeric(s).notna().sum() < 0.5 * len(s):
                    continue
            found[role] = c
            break
    cands = [c for c in df.columns if pd.api.types.is_datetime64_any_dtype(df[c])]
    cands += [lower[n] for n in ROLES["date"] if n in lower and lower[n] not in cands]
    for c in cands:
        if c not in found.values() and _as_dates(sample(c)) is not None:
            found["date"] = c
            break
    return found


def _truthy(s: pd.Series) -> pd.Series:
    import pandas as pd
    if pd.api.types.is_bool_dtype(s):
        return s.fillna(False).astype(bool)
    v = pd.to_numeric(s, errors="coerce")
    if v.notna().any():
        return v.fillna(0) > 0
    return s.astype("string").str.strip().str.lower().isin(["true", "yes", "y", "t", "x"]).fillna(False).astype(bool)


def _clean(v: Any) -> Any:
    import numpy as np
    if v is None:
        return None
    if isinstance(v, np.integer):
        return int(v)
    if isinstance(v, (float, np.floating)):
        return None if not math.isfinite(float(v)) else round(float(v), 4)
    return v


def _period_keys(hist: pd.DataFrame, found: dict, bucket: str, cap: int) -> tuple[pd.Series, str]:
    import pandas as pd
    d = found.get("date")
    if d and bucket in ("auto", "day", "week"):
        days = _as_dates(hist[d]).dt.floor("D")
        use = bucket if bucket != "auto" else ("day" if days.nunique() <= cap else "week")
        if use == "week":
            days = days - pd.to_timedelta(days.dt.weekday, unit="D")
        return days, use
    if found.get("T"):
        return _numeric(hist[found["T"]]), "session"
    if found.get("menu"):
        v = _numeric(hist[found["menu"]])
        return (v if v.notna().mean() >= 0.5 else hist[found["menu"]].astype("string")), "session"
    return pd.Series(0, index=hist.index), "all"


def _label(p: Any, use: str, found: dict) -> tuple[str, Any]:
    import numpy as np
    import pandas as pd
    if use in ("day", "week"):
        ts = pd.Timestamp(p)
        return ts.strftime("%Y-%m-%d"), int(ts.timestamp())
    if use == "all":
        return "all", 0
    if isinstance(p, (int, float, np.integer, np.floating)):
        v = float(p)
        if found.get("T"):
            return (f"T{int(v)}" if v.is_integer() else f"T{v:g}"), v
        return f"menu {int(v) if v.is_integer() else v}", v
    return f"menu {p}", str(p)


def summarize(menus: pd.DataFrame | None, sales: pd.DataFrame | None = None, bucket: str = "auto",
              cap: int = MAX_PERIODS) -> dict:
    """The generic market history: per period (day, week or decision moment T) the options listed and taken, units, mean price and cost, realised profit and the labelled share."""
    out: dict[str, Any] = {"bucket": bucket, "bucket_used": None, "columns_found": {}, "missing": [], "notes": [],
                           "profit_basis": None, "rows": [], "totals": {}, "truncated": False, "periods_total": 0}
    if menus is None or not len(menus):
        out["missing"] = ["key", "T", "date", "qty", "price", "cost", "chosen", "profit"]
        return out
    import numpy as np
    import pandas as pd
    found = detect_columns(menus)
    out["columns_found"] = found
    out["missing"] = [r for r in ("key", "T", "date", "qty", "price", "cost", "chosen", "profit") if r not in found]
    task = pd.Series(False, index=menus.index)
    if found.get("T") and found.get("menu"):
        task = (_numeric(menus[found["T"]]) == 0) & (_numeric(menus[found["menu"]]) == 0)
    elif found.get("T"):
        task = _numeric(menus[found["T"]]) == 0
    task = task.fillna(False).astype(bool)
    hist = menus[~task]
    tot = out["totals"] = {"history_rows": int(len(hist)), "task_rows": int(task.sum())}
    if not len(hist):
        out["notes"].append("Only the current menu (T=0) is on disk so far — the history fills in as the robot "
                            "collects past menus.")
        return out
    keys, use = _period_keys(hist, found, bucket, cap)
    out["bucket_used"] = use
    if bucket in ("day", "week") and use != bucket:
        out["notes"].append("No date column in the menus, so the history is shown per decision moment (T) instead.")
    hist = hist.assign(_p=keys)
    hist = hist[hist["_p"].notna()]
    p = hist["_p"]
    res = pd.DataFrame({"listed": hist.groupby("_p", sort=True).size()})
    kc = found.get("key")
    deals = hist.drop_duplicates(["_p", kc]) if kc else hist
    if kc:
        res["keys"] = deals.groupby("_p", sort=True).size()
    for role, col in (("price", "price_mean"), ("cost", "cost_mean")):
        if found.get(role):
            res[col] = _numeric(deals[found[role]]).groupby(deals["_p"]).mean()
    chosen = _truthy(hist[found["chosen"]]) if found.get("chosen") else None
    qty = _numeric(hist[found["qty"]]) if found.get("qty") else None
    if chosen is not None:
        res["taken"] = chosen.groupby(p).sum()
        if qty is not None:
            res["units"] = qty.where(chosen).groupby(p).sum(min_count=1)
    else:
        out["notes"].append("No `historically_chosen` column: which options the business actually took is not recorded, "
                            "so “taken” and “units” stay empty.")
    profit = lab = basis = None
    if found.get("profit"):
        profit = _numeric(hist[found["profit"]])
        lab = profit.notna() & np.isfinite(profit.fillna(0))
        res["labelled"] = lab.astype(float).groupby(p).mean()
        on_taken = chosen is not None and bool((lab & chosen).any())
        basis = (lab & chosen) if on_taken else lab
        out["profit_basis"] = "taken" if on_taken else "labelled"
        if chosen is not None and not on_taken and lab.any():
            out["notes"].append("No taken option carries a profit, so the profit shown sums every labelled option.")
        res["profit_sum"] = profit.where(basis).groupby(p).sum(min_count=1)
        res["profitable"] = (profit > 0).astype(float).where(basis).groupby(p).mean()
    else:
        out["notes"].append("No `profit` column yet: realised outcomes appear once the robot labels the history.")
    sold_total = revenue_total = None
    if sales is not None and len(sales):
        sf = detect_columns(sales)
        skey = None
        if use in ("day", "week") and sf.get("date"):
            sd = _as_dates(sales[sf["date"]]).dt.floor("D")
            skey = sd - pd.to_timedelta(sd.dt.weekday, unit="D") if use == "week" else sd
        elif use == "session" and found.get("T") and sf.get("T"):
            skey = _numeric(sales[sf["T"]])
        if skey is not None and sf.get("qty"):
            sq = _numeric(sales[sf["qty"]])
            res["sold"] = sq.groupby(skey).sum().reindex(res.index)
            sold_total = float(sq.sum())
            if sf.get("price"):
                rev = sq * _numeric(sales[sf["price"]])
                res["revenue"] = rev.groupby(skey).sum(min_count=1).reindex(res.index)
                revenue_total = float(rev.sum())
    out["periods_total"] = int(len(res))
    if len(res) > cap:
        res = res.iloc[-cap:]
        out["truncated"] = True
        out["notes"].append(f"Showing the last {cap} of {out['periods_total']:,} periods.")
    cols = ("listed", "keys", "taken", "units", "price_mean", "cost_mean", "profit_sum", "profitable", "labelled", "sold",
            "revenue")
    for pk, r in res.iterrows():
        label, t = _label(pk, use, found)
        row = {"period": label, "t": t, **{c: _clean(r[c]) if c in res.columns else None for c in cols}}
        for c in ("listed", "keys", "taken"):
            row[c] = int(row[c]) if row[c] is not None else None
        out["rows"].append(row)
    tot.update(periods=out["periods_total"], listed=int(len(hist)), keys=int(hist[kc].nunique()) if kc else None,
               taken=int(chosen.sum()) if chosen is not None else None,
               units=_clean(qty.where(chosen).sum()) if chosen is not None and qty is not None else None,
               price_mean=_clean(_numeric(deals[found["price"]]).mean()) if found.get("price") else None,
               cost_mean=_clean(_numeric(deals[found["cost"]]).mean()) if found.get("cost") else None,
               labelled_rows=int(lab.sum()) if lab is not None else None,
               labelled=_clean(lab.mean()) if lab is not None else None,
               profit_sum=_clean(profit.where(basis).sum()) if profit is not None else None,
               sold=_clean(sold_total), revenue=_clean(revenue_total),
               first=out["rows"][0]["period"] if out["rows"] else None,
               last=out["rows"][-1]["period"] if out["rows"] else None)
    return out


def _sig(path: pathlib.Path | None) -> tuple | None:
    if not path:
        return None
    try:
        s = path.stat()
        return str(path), s.st_mtime_ns, s.st_size
    except OSError:
        return None


def read_table(path: pathlib.Path) -> pd.DataFrame | None:
    import pandas as pd
    try:
        if path.suffix == ".parquet":
            import pyarrow as pa
            import pyarrow.parquet as pq
            cols = [f.name for f in pq.read_schema(path)
                    if f.name.lower() in _WANTED or pa.types.is_timestamp(f.type) or pa.types.is_date(f.type)]
            return pq.ParquetFile(path, pre_buffer=False).read(columns=cols, use_threads=False).to_pandas(
                self_destruct=True)
        if path.suffix == ".csv":
            return pd.read_csv(path, usecols=lambda c: str(c).lower() in _WANTED, low_memory=False)
    except Exception:
        pass
    try:
        return p34.read_table(path)
    except Exception:
        return None


def summaries(menus: str | pathlib.Path | None, sales: str | pathlib.Path | None) -> dict[str, dict]:
    m = read_table(pathlib.Path(menus)) if menus else None
    s = read_table(pathlib.Path(sales)) if sales and m is not None and len(m) else None
    out: dict[str, dict] = {}
    for k in BUCKETS:
        try:
            out[k] = summarize(m, s, k)
        except MemoryError:
            raise
        except Exception as e:
            out[k] = {"error": f"{type(e).__name__}: {e}"[:300]}
    return out


def _plain(v: Any) -> Any:
    if isinstance(v, (dt.date, dt.time)):
        return v.isoformat()
    import numpy as np
    import pandas as pd
    if isinstance(v, np.generic):
        return v.item()
    if v is pd.NA:
        return None
    from fastapi.encoders import jsonable_encoder
    return jsonable_encoder(v)


def dumps(obj: Any) -> str:
    """Compact JSON that json.loads() reads back as the same values (_plain): the child's answer, the kept summaries."""
    return json.dumps(obj, default=_plain, separators=(",", ":"))



IN_PROCESS_BYTES = 1_000_000
WAIT_S = 45
TIMEOUT_S = 300
EXPECT_BASE, EXPECT_MIN, EXPECT_MAX, NEED_MIN = 192 << 20, 384 << 20, 1536 << 20, 256 << 20
PER_BYTE = 8
WORDS = {
    "no_memory": "This machine has no memory free to read it just now — try again in a minute.",
    "busy": "It is still being read for another request — try again in a minute.",
    "yielded": "The shared machine needed its memory back — try again in a minute.",
    "stopped": "Not read: {why}.",
    "timeout": "Reading it took longer than {minutes} minutes — try again later.",
    "oom": "Reading it ran out of memory — try again in a minute: the next read asks for more.",
    "failed": "Reading it failed ({why}) — try again; if it keeps failing, tell HyperC (Support).",
}


def child_mode() -> bool:
    """Tables of IN_PROCESS_BYTES or more are summarised in a child process (history_child) unless HCB_HISTORY_CHILD=off — then always in this process."""
    return os.environ.get("HCB_HISTORY_CHILD", "on").strip().lower() not in ("off", "0", "false", "no")


def _sizing(owner: str | None, name: str, size: int) -> dict:
    from . import ram
    if ram.estimate(ram.op_key(owner, "profile", name))["need"]:
        return {}
    expect = int(min(max(EXPECT_BASE + PER_BYTE * size, EXPECT_MIN), EXPECT_MAX))
    return {"expect": expect, "min_need": int(min(expect, NEED_MIN))}


def _in_child(b: dict, mp: pathlib.Path | None, sp: pathlib.Path | None, size: int) -> dict[str, dict]:
    from . import ram
    owner = None if b.get("status") in ("paused", "archived") else b["id"]
    name = "history-summary" + ("" if owner else f"-{b['id'][-6:]}")
    try:
        op = ram.wait_for(business_id=owner, kind="profile", name=name, command="history summary",
                          max_wait=WAIT_S, deadline=time.time() + WAIT_S, **_sizing(owner, name, size))
    except ram.Stopped as e:
        raise HTTPException(503, WORDS["stopped"].format(why=str(e) or "stopped")) from None
    except (ram.PastDeadline, ram.HostRefused):
        raise HTTPException(503, WORDS["no_memory"]) from None
    job = {"menus": str(mp) if mp else None, "sales": str(sp) if sp else None}
    res: dict = {}
    stopped = None
    try:
        res = ram.run_process(op, [sys.executable, "-m", "bizbuilder.history_child"], input_text=json.dumps(job),
                              timeout=TIMEOUT_S, cwd=str(pathlib.Path(__file__).resolve().parent.parent),
                              stderr_apart=True, keep=None)
    except ram.Stopped as e:
        stopped = str(e) or "stopped"
    finally:
        end = ram.finish(op, res.get("code"), maxrss=res.get("maxrss", 0),
                         outcome="timeout" if res.get("timed_out") else None if res else "failed",
                         reason="" if res else "the history summary could not start")
    if stopped is not None:
        raise HTTPException(503, WORDS["stopped"].format(why=stopped))
    if res.get("timed_out"):
        raise HTTPException(503, WORDS["timeout"].format(minutes=TIMEOUT_S // 60))
    if end.get("outcome") == "yielded":
        raise HTTPException(503, WORDS["yielded"])
    lines = [ln for ln in (res.get("out") or "").splitlines() if ln.strip()]
    try:
        out = json.loads(lines[-1]) if lines else None
    except ValueError:
        out = None
    if isinstance(out, dict) and isinstance(out.get("buckets"), dict):
        return out["buckets"]
    if (res.get("code") in (-9, 137) or end.get("outcome") == "killed_cap"
            or isinstance(out, dict) and out.get("kind") == "MemoryError"):
        raise HTTPException(503, WORDS["oom"])
    if end.get("outcome") in ram.STOPPED:
        raise HTTPException(503, WORDS["stopped"].format(why=end.get("reason") or "stopped"))
    why = (f"{out.get('kind') or 'error'}: {out.get('message') or ''}" if isinstance(out, dict) else
           f"exit {res.get('code')}: {(res.get('err') or '').strip()[-200:]}")
    raise HTTPException(500, WORDS["failed"].format(why=why.strip(": ")[:300]))


def _files(b: dict) -> tuple:
    mp, sp = p34.table_path(b["folder"], "menus"), p34.table_path(b["folder"], "sales")
    return mp, sp, (_sig(mp), _sig(sp))


def _answer(kept: bytes | str) -> dict:
    if isinstance(kept, str):
        raise HTTPException(500, kept)
    return json.loads(kept)


@router.get("/api/businesses/{bid}/history/summary")
def history_summary(bid: str, bucket: str = "auto"):
    """The market history the robot collected for this business (any market)."""
    b = db.business(bid)
    if not b:
        raise HTTPException(404, "unknown business")
    if bucket not in BUCKETS:
        raise HTTPException(422, "bucket: auto | day | week | session")
    mp, sp, sig = _files(b)
    hit = _summaries.get((bid, bucket))
    if hit and hit[0] == sig:
        return _answer(hit[1])
    asked = time.monotonic()
    with _lock:
        gate = _gates.setdefault(bid, threading.Lock())
    if not gate.acquire(timeout=WAIT_S):
        raise HTTPException(503, WORDS["busy"])
    try:
        b = db.business(bid) or b
        mp, sp, sig = _files(b)
        hit = _summaries.get((bid, bucket))
        if hit and hit[0] == sig:
            return _answer(hit[1])
        bad = _failed.get(bid)
        if bad and bad[0] >= asked and bad[1] == sig:
            raise HTTPException(bad[2], bad[3])
        size = sum(int(s[2]) for s in sig if s)
        heavy = mp is not None and child_mode() and size >= IN_PROCESS_BYTES
        try:
            out = _in_child(b, mp, sp, size) if heavy else summaries(mp, sp)
        except HTTPException as e:
            _failed[bid] = (time.monotonic(), sig, e.status_code, e.detail)
            raise
        _failed.pop(bid, None)
        body: dict[str, bytes | str] = {}
        for k in BUCKETS:
            res = out.get(k)
            if not isinstance(res, dict) or "error" in res:
                why = res.get("error") if isinstance(res, dict) else "no answer"
                body[k] = WORDS["failed"].format(why=str(why)[:300])
                continue
            res["file"] = f"data/{mp.name}" if mp else None
            res["sales_file"] = f"data/{sp.name}" if sp else None
            res["modified"] = sig[0][1] / 1e9 if sig[0] else None
            body[k] = dumps(res).encode()
        if len(_summaries) > 200:
            _summaries.clear()
        for k, v in body.items():
            _summaries[(bid, k)] = (sig, v)
    finally:
        gate.release()
    return _answer(body[bucket])
