from __future__ import annotations

import hashlib
import json
import math
import os
import re
import statistics
import time
import urllib.error
import urllib.request
from typing import Any, Iterable

KIT_VERSION = 2
NO_KEY_TRIES, NO_KEY_S = 2, 2.0
EPS = 1e-9



def round_to_tick(price: float, tick: float | None = None, mode: str = "nearest") -> float:
    """`price` on the venue's tick (None or 0: two decimals)."""
    t = float(tick) if tick else 0.01
    n = price / t
    n = math.floor(n + EPS) if mode == "down" else math.ceil(n - EPS) if mode == "up" else math.floor(n + 0.5)
    return round(n * t, 10)


def bound(price: float, *, tick: float | None = None, floor: float | None = None, cap: float | None = None) -> float:
    p = round_to_tick(price, tick)
    if floor is not None and p < floor - EPS:
        p = round_to_tick(floor, tick, "up")
    if cap is not None and p > cap + EPS:
        p = round_to_tick(cap, tick, "down")
    return p



def aggressiveness(undercut_pct: float, pulse_minutes: float, cycle_minutes: float) -> dict:
    share = pulse_minutes / cycle_minutes if cycle_minutes else 0.0
    per_day = 1440.0 / cycle_minutes if cycle_minutes else 0.0
    return {"drop_pct": float(undercut_pct), "time_under_share": round(share, 6), "pulses_per_day": round(per_day, 6),
            "score": round(float(undercut_pct) * share * per_day, 6)}


def buy_box_step(now: float, memo: dict, rival: float | None, *, undercut_pct: float, restore_pct: float,
                 pulse_minutes: float, cycle_minutes: float, max_age_s: float | None = None,
                 missing: str = "wait", fallback: float | None = None, tick: float | None = None,
                 floor: float | None = None, cap: float | None = None) -> dict:
    memo = dict(memo or {})
    if rival is not None and rival > 0:
        memo["last_rival"], memo["last_rival_at"] = float(rival), now
    else:
        age = now - float(memo.get("last_rival_at") or -1e18)
        if memo.get("last_rival") and (max_age_s is None or age <= max_age_s):
            rival = float(memo["last_rival"])
        elif missing == "fallback_source" and fallback:
            rival = float(fallback)
        else:
            return {"ask": None, "phase": "hold", "rival": None, "memo": memo,
                    "reason": "no eligible rival price within its age bound: wait for the evidence"}
    start = memo.get("pulse_start")
    cyc, pul = cycle_minutes * 60.0, pulse_minutes * 60.0
    if start is None:
        start = now
    while now >= float(start) + cyc:
        start = float(start) + cyc
    memo["pulse_start"] = float(start)
    if now < float(start) + pul:
        ask = rival * (1 - undercut_pct / 100.0)
        phase, why = "under", f"pulse: {undercut_pct:g}% under the rival at {rival:g}"
    else:
        ask = rival * (1 + restore_pct / 100.0)
        phase, why = "restore", f"restored {restore_pct:g}% above the rival at {rival:g}"
    return {"ask": bound(ask, tick=tick, floor=floor, cap=cap), "phase": phase, "rival": rival, "reason": why,
            "memo": memo}



def pace_target(q0: float, elapsed_s: float, horizon_s: float, curve: str = "linear",
                custom: Any = None) -> float:
    """C(t): the cumulative units that should be sold by now."""
    if horizon_s <= 0:
        return float(q0)
    s = min(1.0, max(0.0, elapsed_s / horizon_s))
    if curve == "custom" and callable(custom):
        return float(q0) * min(1.0, max(0.0, float(custom(s))))
    if curve == "custom" and isinstance(custom, (list, tuple)) and custom:
        pts = sorted((float(a), float(b)) for a, b in custom)
        if s <= pts[0][0]:
            return float(q0) * pts[0][1]
        for (a0, b0), (a1, b1) in zip(pts, pts[1:]):
            if a0 <= s <= a1:
                return float(q0) * (b0 + (b1 - b0) * ((s - a0) / (a1 - a0) if a1 > a0 else 1.0))
        return float(q0) * pts[-1][1]
    return float(q0) * s


def pace_cut(q0: float, target: float, sold: float, prev_e: float, *, gain: float, acceleration: float,
             max_step_pct: float) -> tuple[float, float]:
    e = max(0.0, (float(target) - float(sold)) / float(q0)) if q0 else 0.0
    if e <= 0:
        return 0.0, 0.0
    cut = min(float(max_step_pct), float(gain) * e + float(acceleration) * max(0.0, e - float(prev_e or 0.0)))
    return round(cut, 10), e


def pace_step(ask: float, q0: float, target: float, sold: float, prev_e: float, *, gain: float,
              acceleration: float, max_step_pct: float, tick: float | None = None, floor: float | None = None,
              cap: float | None = None) -> dict:
    """One pace review: {ask (unchanged when on pace), cut_pct, e (persist it), hold}."""
    cut, e = pace_cut(q0, target, sold, prev_e, gain=gain, acceleration=acceleration, max_step_pct=max_step_pct)
    if cut <= 0:
        return {"ask": ask, "cut_pct": 0.0, "e": e, "hold": True, "reason": "on pace or ahead: hold"}
    return {"ask": _cut_ask(ask, cut, tick, floor, cap), "cut_pct": cut, "e": e, "hold": False,
            "reason": f"behind pace (deficit {e:.3f} of the lot): cut {cut:g}%"}


def _cut_ask(ask: float, cut_pct: float, tick: float | None, floor: float | None, cap: float | None) -> float:
    t = float(tick) if tick else 0.01
    new = min(round_to_tick(ask * (1 - cut_pct / 100.0), t, "down"), round(ask - t, 10))
    return bound(max(new, t), tick=t, floor=floor, cap=cap)


def zero_order_step(ask: float, *, zero_cut_pct: float, tick: float | None = None, floor: float | None = None,
                    cap: float | None = None) -> dict:
    return {"ask": _cut_ask(ask, zero_cut_pct, tick, floor, cap), "cut_pct": float(zero_cut_pct)}



def _weighted_median(pairs: list[tuple[float, float]]) -> float:
    pairs = sorted((v, max(0.0, w)) for v, w in pairs)
    total = sum(w for _, w in pairs)
    if total <= 0:
        return statistics.median(v for v, _ in pairs)
    acc = 0.0
    for v, w in pairs:
        acc += w
        if acc >= total / 2 - EPS:
            return v
    return pairs[-1][0]


def quantile(values: list[float], q_pct: float) -> float:
    xs = sorted(values)
    if not xs:
        raise ValueError("no values")
    pos = (len(xs) - 1) * max(0.0, min(100.0, q_pct)) / 100.0
    lo, hi = int(math.floor(pos)), int(math.ceil(pos))
    return xs[lo] + (xs[hi] - xs[lo]) * (pos - lo)


def to_epoch(v: Any) -> float | None:
    import datetime as _dt
    if v is None or isinstance(v, bool):
        return None
    try:
        if v != v:
            return None
    except (TypeError, ValueError):
        return None
    if isinstance(v, _dt.datetime):
        try:
            return (v if v.tzinfo else v.replace(tzinfo=_dt.timezone.utc)).timestamp()
        except (ValueError, OverflowError):
            return None
    if isinstance(v, _dt.date):
        return _dt.datetime(v.year, v.month, v.day, tzinfo=_dt.timezone.utc).timestamp()
    try:
        f = float(v)
    except (TypeError, ValueError):
        f = None
    if f is None and isinstance(v, str) and v.strip():
        try:
            d = _dt.datetime.fromisoformat(v.strip().replace("Z", "+00:00"))
        except ValueError:
            return None
        return (d if d.tzinfo else d.replace(tzinfo=_dt.timezone.utc)).timestamp()
    if f is None or not math.isfinite(f) or f <= 0:
        return None
    return f / 1e6 if f > 1e14 else f / 1e3 if f > 1e11 else f


def comparable_estimate(comps: Iterable[dict], *, now: float, lookback_days: float, min_comps: int,
                        estimator: str = "median", quantile_pct: float | None = None, price_field: str = "price",
                        time_field: str = "ts", weight_field: str | None = None, source: str = "") -> dict:
    lo = now - float(lookback_days) * 86400.0
    rows = []
    unread = 0
    for c in comps:
        try:
            p = float(c[price_field])
            raw_t = c[time_field]
        except (KeyError, IndexError, TypeError, ValueError):
            continue
        try:
            t = to_epoch(raw_t)
        except (TypeError, ValueError, OverflowError):
            t = None
        if t is None:
            unread += 1
            continue
        if not math.isfinite(p) or p <= 0 or t > now or t < lo:
            continue
        try:
            w = float(c[weight_field] or 0) if weight_field else 1.0
        except (KeyError, IndexError, TypeError, ValueError):
            w = 0.0
        rows.append((p, t, w if math.isfinite(w) else 0.0))
    prov = {"source": source, "estimator": estimator, "lookback_days": lookback_days, "min_comps": min_comps,
            **({"quantile_pct": quantile_pct} if estimator == "quantile" else {})}
    if len(rows) < int(min_comps):
        return {"ok": False, "estimate": None, "n": len(rows), "observed_at": max((t for _, t, _ in rows), default=None),
                "provenance": prov, "why": f"{len(rows)} comparable sales in {lookback_days:g} days, fewer than "
                                              f"{min_comps}" + (f" ({unread} rows without a readable {time_field})"
                                                                if unread else "")}
    vals = [p for p, _, _ in rows]
    if estimator == "weighted_median":
        est = _weighted_median([(p, w) for p, _, w in rows])
    elif estimator == "quantile":
        if quantile_pct is None:
            raise ValueError("the quantile estimator needs quantile_pct")
        est = quantile(vals, float(quantile_pct))
    else:
        est = statistics.median(vals)
    return {"ok": True, "estimate": est, "n": len(rows), "observed_at": max(t for _, t, _ in rows),
            "provenance": prov, "why": ""}


def forecast_gap_decision(opening_profit: float, projected_profit: float, gap_amount: float, *,
                          hold_net: float | None = None, cut_net: float | None = None) -> dict:
    gap = float(opening_profit) - float(projected_profit)
    if gap <= float(gap_amount):
        return {"evaluate": False, "choice": "controller", "gap": gap}
    if hold_net is None or cut_net is None:
        return {"evaluate": True, "choice": "hold", "gap": gap}
    return {"evaluate": True, "choice": "cut" if float(cut_net) > float(hold_net) + EPS else "hold", "gap": gap}



def dealer_marginal_fill(tiers: list[tuple[float, float]], want: float) -> dict:
    """Marginal tiers [(qty, price), …] best price first: selling `want` units walks them."""
    left, gross, fills = float(want), 0.0, []
    for q, p in sorted(tiers, key=lambda x: -float(x[1])):
        if left <= EPS:
            break
        take = min(left, float(q))
        if take > EPS:
            fills.append((take, float(p)))
            gross += take * float(p)
            left -= take
    return {"qty": float(want) - left, "gross": round(gross, 10), "fills": fills}


def dealer_block_choice(blocks: list[dict], want: float, *, reserve: float | None = None) -> dict | None:
    """Alternative indivisible block quotes [{id, qty, price}]: ONE qualifying offer — its whole quantity within what we hold, at the reserve or above — the one with the highest gross."""
    ok = [b for b in blocks if float(b["qty"]) <= float(want) + EPS
          and (reserve is None or float(b["price"]) >= float(reserve) - EPS)]
    return max(ok, key=lambda b: (float(b["qty"]) * float(b["price"]), float(b["price"]))) if ok else None


class QuoteLedger:
    """What each firm quote (by id and version) has given already: re-reading an unchanged quote never mints more capacity; a new version of it is fresh capacity."""

    def __init__(self, used: dict | None = None):
        self.used: dict[str, float] = dict(used or {})

    @staticmethod
    def _k(quote_id: Any, version: Any) -> str:
        return f"{quote_id}#{version}"

    def available(self, quote_id: Any, version: Any, qty: float) -> float:
        return max(0.0, float(qty) - self.used.get(self._k(quote_id, version), 0.0))

    def consume(self, quote_id: Any, version: Any, qty: float, take: float) -> float:
        n = min(float(take), self.available(quote_id, version, qty))
        if n > EPS:
            k = self._k(quote_id, version)
            self.used[k] = self.used.get(k, 0.0) + n
        return n


def ladder_rung(prices: list[float], now: float, opened_at: float, horizon_at: float, *, step_s: float) -> dict:
    """A dealer that accepts a ladder of prices: try from the max price down, one rung every step_s, and liquidate at the lowest rung once H is near (one step before it) or passed."""
    xs = sorted({float(p) for p in prices}, reverse=True)
    if not xs:
        raise ValueError("an empty ladder")
    if now >= horizon_at - step_s:
        return {"price": xs[-1], "rung": len(xs) - 1, "liquidate": True}
    i = min(len(xs) - 1, int(max(0.0, now - opened_at) // max(step_s, EPS)))
    return {"price": xs[i], "rung": i, "liquidate": False}



def book_sweep(bids: list[tuple[float, float]], balance: float, *, tolerance_pct: float = 0.0,
               limit: float | None = None) -> dict:
    """Walk the eligible bids [(price, qty)] best first within `tolerance_pct` below the best one (and at `limit` or above) until the balance is sold or the depth runs out; each fill booked on its own."""
    levels = sorted(((float(p), float(q)) for p, q in bids if float(q) > 0), key=lambda x: -x[0])
    if not levels:
        return {"fills": [], "sold": 0.0, "remaining": float(balance)}
    worst = levels[0][0] * (1 - float(tolerance_pct) / 100.0)
    left, fills = float(balance), []
    for p, q in levels:
        if left <= EPS or p < worst - EPS or (limit is not None and p < float(limit) - EPS):
            break
        take = min(left, q)
        fills.append((p, take))
        left -= take
    return {"fills": fills, "sold": float(balance) - left, "remaining": left}


class ArrivalTracker:
    """A shallow book, sold as fresh eligible bids arrive: each quote's identity and version is kept and what was taken from it subtracted — a bid seen again is not a new one."""

    def __init__(self, balance: float, memo: dict | None = None):
        memo = memo or {}
        self.balance = float(memo.get("balance", balance))
        self.executed = float(memo.get("executed", 0.0))
        self.ledger = QuoteLedger(memo.get("used"))

    def offer(self, quote_id: Any, version: Any, qty: float, price: float, *, min_price: float | None = None) -> float:
        """The size to execute against this bid now (0: none — seen before, below the limit, or nothing left)."""
        if self.balance <= EPS or (min_price is not None and float(price) < float(min_price) - EPS):
            return 0.0
        n = self.ledger.consume(quote_id, version, qty, self.balance)
        self.balance -= n
        self.executed += n
        return n

    def state(self) -> dict:
        return {"balance": self.balance, "executed": self.executed, "used": dict(self.ledger.used)}



def horizon_closeout(balance: float, *, outstanding: list[str] | None = None, accessible_qty: float | None = None,
                     final_price: float | None = None, costs: float = 0.0, residual: str = "write_off",
                     salvage: float | None = None, consumed: float = 0.0) -> dict:
    avail = max(0.0, float(balance) if accessible_qty is None else min(float(balance), float(accessible_qty)))
    avail = max(0.0, avail - float(consumed))
    sell = avail if final_price is not None and final_price > 0 else 0.0
    proceeds = sell * float(final_price or 0.0) - (float(costs) if sell > 0 else 0.0)
    rest = max(0.0, float(balance) - sell - float(consumed))
    per = float(salvage or 0.0) if residual == "net_salvage" else 0.0
    return {"cancel": list(outstanding or []), "sell_qty": sell, "proceeds": round(proceeds, 10),
            "residual_qty": rest, "residual_value": round(rest * per, 10),
            "net": round(proceeds + rest * per, 10)}



STOPWORDS = frozenset("a an and the of for in on at to with by from or x".split())
_WORD = re.compile(r"[a-z0-9]+(?:[.'][a-z0-9]+)*")


def tokens(text: Any) -> list[str]:
    """Lower-case words of ≥ 2 characters (numbers kept: sizes, years, set numbers), stop-words out, in order."""
    out = []
    for w in _WORD.findall(str(text or "").lower()):
        if (len(w) >= 2 or w.isdigit()) and w not in STOPWORDS and w not in out:
            out.append(w)
    return out


def keyword_scan(rows: Iterable[dict], keywords: Iterable[str] | str, fields: Iterable[str], *,
                 min_score: float = 1.0, required: Iterable[str] = (), excluded: Iterable[str] = ()) -> list[dict]:
    kws = tokens(" ".join(keywords) if not isinstance(keywords, str) else keywords)
    req, exc = tokens(" ".join(required)), tokens(" ".join(excluded))
    fields = list(fields)
    out = []
    for r in rows:
        words = set(tokens(" ".join(str(r.get(f) or "") for f in fields)))
        if any(w not in words for w in req) or any(w in words for w in exc):
            continue
        score = (sum(1 for w in kws if w in words) / len(kws)) if kws else (1.0 if req else 0.0)
        if score >= min_score - EPS:
            out.append({"row": r, "score": round(score, 6)})
    out.sort(key=lambda h: -h["score"])
    return out


def cosine(a: list[float], b: list[float]) -> float:
    na = math.sqrt(sum(x * x for x in a))
    nb = math.sqrt(sum(x * x for x in b))
    if na <= EPS or nb <= EPS:
        return 0.0
    return sum(x * y for x, y in zip(a, b)) / (na * nb)


def rank(query: list[float], docs: list[list[float]], *, top_k: int = 20, min_score: float = 0.0) -> list[dict]:
    """The documents most like the query by cosine similarity: [{i, score}] best first."""
    scored = [{"i": i, "score": round(cosine(query, d), 6)} for i, d in enumerate(docs)]
    scored = [s for s in scored if s["score"] >= min_score]
    scored.sort(key=lambda s: -s["score"])
    return scored[:top_k]



class AppError(Exception):
    def __init__(self, status: int, errors: list, *, unavailable: bool = False):
        super().__init__("; ".join(str(e) for e in errors) or f"HTTP {status}")
        self.status, self.errors, self.unavailable = status, errors, unavailable


def _home() -> str:
    return os.environ.get("HCB_HOME") or os.path.expanduser("~/.hyperc-business")


def call(cmd: str, body: dict | None = None, *, timeout: float = 60.0) -> Any:
    """POST /api/agent/<cmd> as the exit service (HCB_URL, HCB_HOME/agent.token, HCB_BUSINESS, HCB_SCRIPT)."""
    url = os.environ.get("HCB_URL", "http://127.0.0.1:8800").rstrip("/") + f"/api/agent/{cmd}"
    tok = (os.environ.get("HCB_AGENT_TOKEN") or "").strip()
    if not tok:
        with open(os.path.join(_home(), "agent.token"), encoding="utf-8") as fh:
            tok = fh.read().strip()
    req = urllib.request.Request(url, data=json.dumps(body or {}).encode(), method="POST", headers={
        "Content-Type": "application/json", "X-HCB-Token": tok, "X-HCB-Business": os.environ.get("HCB_BUSINESS", ""),
        "X-HCB-Run": os.environ.get("HCB_RUN", ""), "X-HCB-Script": os.environ.get("HCB_SCRIPT", "")})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return json.loads(r.read() or b"{}")
    except urllib.error.HTTPError as e:
        raw = e.read().decode(errors="replace")
        try:
            detail = json.loads(raw).get("detail")
        except ValueError:
            detail = raw
        errs = detail.get("errors") if isinstance(detail, dict) else None
        raise AppError(e.code, errs or [detail], unavailable=isinstance(detail, dict) and
                       bool(detail.get("unavailable"))) from None


def vault(name: str, field: str = "secret", *, refused: str = "") -> Any:
    """A Vault entry's field for the venue's API (never printed, never written to a file)."""
    ask = {"name": name, "field": field, **({"refused": hashlib.sha256(refused.encode()).hexdigest()[:16]} if refused else {})}
    for n in range(NO_KEY_TRIES, -1, -1):
        try:
            got = call("vault_get", ask).get("value") or ""
            return got if isinstance(got, dict) else str(got)
        except AppError as e:
            if not n or not e.unavailable:
                raise
            time.sleep(NO_KEY_S)
    raise AssertionError("unreachable")


QUERY_INSTRUCTION = "Instruct: Given a product title, retrieve listings of the same item\nQuery: {text}"


class EmbedUnavailable(AppError):
    """Embeddings cannot be had now (Robots switched off, a spending cap, no gateway, the gateway busy or a provider down): use keywords — nothing is wrong with the repricer."""


def embed(texts: list[str], *, query: bool = False, input_type: str | None = None,
          model: str | None = None) -> list[list[float]]:
    for i, t in enumerate(texts):
        if not isinstance(t, str) or not t.strip():
            raise AppError(422, [f"texts[{i}] is empty: every text must have content"])
    body = {"texts": [QUERY_INSTRUCTION.format(text=t) if query else t for t in texts],
            **({"input_type": input_type} if input_type else {}), **({"model": model} if model else {})}
    try:
        out = call("embed", body, timeout=120.0)
    except AppError as e:
        if e.unavailable or e.status in (403, 429, 503):
            raise EmbedUnavailable(e.status, e.errors, unavailable=True) from None
        raise
    return out.get("vectors") or []


def position_list() -> list[dict]:
    out = call("position_list")
    return out if isinstance(out, list) else (out or {}).get("positions") or []


def now() -> float:
    return time.time()
