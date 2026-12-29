from __future__ import annotations

import math
import statistics
import time
from typing import Any

from . import db, events, ledger, workflow_schema

DAY = 86400.0
TREND_DAYS = 90
FUNNEL_DAYS = 30
BURN_DAYS = 7
RUN_RATE_DAYS = 30
CLOSED_SHOWN = 10
POSITIONS_MAX = 100
CURVE_MAX = 60
PAST_SETTLE_S = DAY
SLOW_PACE = 1.5
SLOW_MIN_CLOSED = 3
ANNUAL_MIN_DAYS = 7
TREND_MIN_DAYS = 7
HALF_MIN = 3
HALF = 0.5
KEY_SHORT = 32
EPS = 1e-9
LIVE = ("committed", "open", "cancel_requested")
SOLD = ("settled", "closed")

db.register_schema("""
CREATE TABLE IF NOT EXISTS batch_samples (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  trade_id INTEGER NOT NULL,
  business_id TEXT NOT NULL,
  ts REAL NOT NULL,
  lines INTEGER NOT NULL DEFAULT 0,
  closed_lines INTEGER NOT NULL DEFAULT 0,
  cost REAL NOT NULL DEFAULT 0,
  closed_cost REAL NOT NULL DEFAULT 0,
  unseen_lines INTEGER NOT NULL DEFAULT 0,
  pnl_so_far REAL,
  realized REAL);
CREATE INDEX IF NOT EXISTS batch_samples_trade ON batch_samples(trade_id, ts);
""")
TABLES = ("batch_samples",)
workflow_schema.BUSINESS_TABLES = (*workflow_schema.BUSINESS_TABLES,
                                   *(t for t in TABLES if t not in workflow_schema.BUSINESS_TABLES))

WORDS = {
    "title": "Money at work",
    "error": "Money at work could not be read just now ({why}) — the other panels are unaffected.",
    "empty_headline": "Nothing placed yet — no capital at work",
    "no_money_headline": "No capital at work — {n} paid with a checkout code (no money)",
    "no_money": "paid with a checkout code — no money",
    "note_no_money": "{n} portfolio{s} paid with a checkout code — no money: listed with {its} positions and P&L "
                     "({pnl}), never in these totals.",
    "funnel_no_money": "{n} with a checkout code (no money)",
    "empty_text": "Once you place a portfolio, its capital at work, how fast its lines close (what the positions "
                  "monitor reports), its yield and what it earned appear here — in total, per market, per portfolio "
                  "and per position. Until then: what running the businesses costs, and how far the robots' "
                  "portfolios got.",
    "live_headline": "{capital} at work in {live} · {st} sold through · earned {earned} all-time",
    "idle_headline": "No capital at work now — earned {earned} all-time from {closed}",
    "idle_unreported": "; {n} more ended without a reported result",
    "idle_headline_none": "No capital at work now — {n} ended, none with a reported result yet",
    "live_text": "Batch accounting: a portfolio's capital comes back line by line as its positions close, as the "
                 "positions monitor reports them.",
    "slow_text": " {n} slow to close — {which}.",
    "tip_capital": "The cost of the placed lines of live portfolios that have not closed yet (qty × unit cost; a "
                   "line's money comes back when every position of it closes). Placed: the live portfolios' whole "
                   "cost. Market fees are not included.",
    "tip_sell_through": "Closed line cost ÷ placed cost, over the live portfolios (cost-weighted). A line no monitor "
                        "reported yet counts as open.",
    "tip_earned": "Σ realized P&L of the placed portfolios that ended (settled, closed, or cancelled after "
                  "placing). Unrealized: the open positions' P&L so far.",
    "tip_yield": "Realized ÷ cost over the portfolios that sold (settled or closed); a year: Σ realized ÷ Σ (cost × "
                 "days held) × 365. A portfolio cancelled after placing bought nothing: its result is in Earned, not "
                 "here.",
    "tip_revenue": "Sales proceeds: Σ (cost + realized) over the portfolios that sold (settled or closed — a "
                   "portfolio cancelled after placing bought nothing, its refund is no sale). Gross margin: realized ÷ "
                   "proceeds.",
    "tip_costs": "What running the businesses cost since they started: robots (credits) and P34 fits as P34 billed "
                 "each fit (P34 credits), counted as $1 per credit, as Markets potential counts them (a sponsored "
                 "market's metered fits apart, not subtracted; failed fits carry no price; practice fits cost "
                 "nothing). Product pictures are what OpenRouter took for them, on your own key.",
    "tip_net": "Earned all-time − running costs. Net margin: net ÷ sales proceeds.",
    "tip_turnover": "Capital placed in the last 30 days ÷ the average capital at work over them (time-weighted: "
                    "each portfolio's cost not closed yet × the time it was at work, so a portfolio placed and "
                    "closed within a day counts too).",
    "tip_run_rate": "The last 30 days' net (earned − running costs) × 365 ÷ 30. Product pictures are left out: they are "
                    "bought once.",
    "capital": "Capital at work", "sell_through": "Sold through", "earned": "Earned all-time",
    "yield": "Return on closed capital", "revenue": "Sales proceeds", "costs": "Running costs", "net": "Net",
    "turnover": "Capital turnover (30 days)", "run_rate": "Annual run-rate",
    "nothing_placed": "nothing placed yet",
    "capital_sub": "{live} · {placed} placed",
    "no_closed": "after the first portfolio sells",
    "after_30": "after 30 days of trading",
    "yield_sub": "{annual} a year, capital-weighted · held {days} on average",
    "yield_sub_short": "held {days} on average — too short to annualize",
    "annual_short": "held {days} — too short to annualize",
    "annual_short_avg": "held {days} on average — too short to annualize",
    "costs_sub": "robots {robots} · P34 fits {fits} · {burn} a day lately",
    "costs_sub_pictures": "robots {robots} · P34 fits {fits} · pictures {pictures} · {burn} a day lately without pictures",
    "net_sub": "net margin {margin}",
    "net_sub_empty": "earned − running costs",
    "revenue_sub": "gross margin {margin}",
    "turnover_none": "no capital at work in the last 30 days",
    "turnover_sub": "{placed} placed · {avg} at work on average",
    "unrealized_sub": "{n} ended · unrealized {u}",
    "unrealized_in_open": "realized in open portfolios {r}",
    "lines_label": "{k} of {n} lines closed",
    "cancelled_lines": "cancelled after placing — nothing sold",
    "unseen": "{u} not seen by the monitor yet",
    "slow_stale": "{n} position{s} with no update lately",
    "slow_settle": "{n} position{s} open more than a day past settlement",
    "slow_old": "nothing reported {days} days after placing",
    "slow_pace": "open {age} — over {x} × this market's median close ({median})",
    "slow_label": "Slow — {why}",
    "slow_none": "none slow",
    "no_live": "no live portfolio now",
    "slow_n": "{n} slow",
    "oldest": "oldest open {age}",
    "close_median": "closes in {d} (median of {n})",
    "close_none": "no portfolio ended yet",
    "half_median": "half sold through in {d} (median of {n})",
    "half_wait": "half sold through: after {k} portfolios get there",
    "placed": "placed",
    "batch_label": "Portfolio #{id} · placed {ago}",
    "batch_title": "Portfolio #{id}",
    "pnl_live": "{u} so far",
    "pnl_live_realized": "{u} so far ({r} realized)",
    "pnl_ended": "earned {r}",
    "pnl_unknown": "result not reported",
    "ret_so_far": "{r} so far",
    "not_linked": "not in a placed portfolio",
    "market_line": "{label}: {capital} at work in {live} · {st} sold through · {slow} · earned {earned} · running "
                   "costs {costs} · net {net}",
    "market_line_idle": "{label}: no capital at work now · earned {earned} from {ended} · running costs {costs} · "
                        "net {net}",
    "market_line_empty": "{label}: nothing placed · running costs {costs}",
    "slow_position": "slow",
    "funnel_label": "Last 30 days — from menu to placed portfolio",
    "funnel_menus": "Menus built", "funnel_fits": "P34 fits done", "funnel_picked": "Fits that picked",
    "funnel_proposed": "Portfolios proposed", "funnel_placed": "Placed",
    "funnel_menus_sub": "in {n}",
    "funnel_proposed_none": "none from a real P34 fit",
    "funnel_proposed_apart": "not in it: {what}",
    "funnel_apart": {"practice": "{n} from a practice fit", "local": "{n} from the app's local model",
                     "robot": "{n} with the robot's own figure (no P34 fit)"},
    "funnel_fits_sub": "{n} practice fit{s} not counted",
    "funnel_fits_unread": "{n} ended fit{s} not read yet",
    "funnel_picked_sub": "{p} of the fits",
    "funnel_proposed_sub": "P34 predicted {pred} on {cap} of capital",
    "funnel_placed_sub": "{cap} placed",
    "funnel_placed_none": "none placed",
    "trends_label": "Daily (UTC) since {day}",
    "trends_wait": "Trends appear once two days carry a figure — capital and earnings after the first placed "
                   "portfolio.",
    "trends_wait_placed": "Trends appear once two days carry a figure.",
    "trends_partial": "Daily (UTC) since {day} · capital at work and earnings appear once a portfolio is placed",
    "trends_placed": "Daily (UTC) since {day} · capital at work and earnings appear once two days carry a figure",
    "series_capital": "Capital at work, each day's average", "series_earned": "Earned, cumulative",
    "series_costs": "Running costs a day", "series_net": "Net, cumulative",
    "spark": "{what}, daily since {day}",
    "spark_capital": "Capital at work — each UTC day's time-weighted average, since {day}",
    "value_capital": "{v} now", "value_earned": "{v} all-time", "value_costs": "{v} today", "value_net": "{v} all-time",
    "run_rate_sub": "running costs {burn} a day lately",
    "note_currency": "{names} trade{s} in {cur} — listed in {cur}, left out of the $ totals.",
    "note_ipo": "Equity, valuation and IPO-level figures: not available — the app keeps no equity, valuation or "
                "market-account balance.",
    "note_metered": "P34 metered {x} for sponsored fits — whether they are billed to you is not confirmed (not "
                    "subtracted).",
    "note_no_price": "P34 reported no price for {n} fit{s} (failed fits carry none) — not counted.",
    "note_own_plan": "Runs on your own agent plan are not counted (they cost nothing here).",
    "note_unlinked": "{n} open position{s} outside a live portfolio — listed, not in the capital at work.",
    "note_install": "{x} of robot spend not tied to a business (the install's own) — not in the running costs.",
    "note_fees": "Costs are qty × unit cost of the placed lines; market fees are not included.",
    "markets_label": "Per market",
    "more": "More — {what}",
    "more_parts": {"tiles": "other figures", "markets": "per market", "funnel": "the funnel",
                   "batches": "portfolios", "positions": "positions"},
    "cfo_label": "CFO figures",
    "curve_label": "Portfolio #{id}: the share of its cost sold through since it was placed",
    "batches_label": "Placed portfolios — {live} live · {ended} ended",
    "batches_label_more": "Placed portfolios — {live} live · the newest {k} of {n} ended",
    "positions_label": "Open positions — {n}",
    "positions_label_more": "Open positions — the newest {k} of {n}",
    "columns": {
        "markets": {"market": "Business", "capital": "Capital at work", "live": "Live", "sell_through": "Sold through",
                    "slow": "Slow", "earned": "Earned", "ret": "Return", "costs": "Running costs", "net": "Net"},
        "batches": {"portfolio": "Portfolio", "market": "Business", "cost": "Cost", "sell_through": "Sold through",
                    "pnl": "P&L", "ret": "Return", "status": "Status"},
        "positions": {"position": "Position", "market": "Business", "portfolio": "Portfolio", "cost": "Cost",
                      "pnl": "P&L", "ret": "Return", "age": "Open for", "status": "Status"},
    },
}


def _f(v: Any) -> float | None:
    """A finite number, else None."""
    if isinstance(v, bool) or v is None:
        return None
    try:
        x = float(v)
    except (TypeError, ValueError):
        return None
    return x if math.isfinite(x) else None


def _s(n: int | float) -> str:
    return "" if int(n) == 1 else "s"


def _n(n: int, one: str, many: str | None = None) -> str:
    return f"{int(n):,} {one if int(n) == 1 else (many or one + 's')}"


def _marks(n: int) -> str:
    return ",".join("?" * n)


def _p():
    from . import projections
    return projections


def _cur(b: dict) -> str:
    if _p()._usd(b):
        return "USD"
    return str((b.get("params") or {}).get("currency") or "").strip()[:12] or "?"


def _money(v: Any, cur: str = "USD", *, signed: bool = False) -> str:
    text = _p().money_short(v, signed=signed, bare_zero=True)
    return text if cur == "USD" or text == "—" else f"{text.replace('$', '')} {cur}"


def short_name(label: str) -> str:
    return str(label or "").split(" — ", 1)[0].strip() or str(label or "")


def _exact(v: Any, cur: str = "USD", *, signed: bool = False) -> str:
    x = _f(v)
    if x is None:
        return "—"
    if abs(x) < 9.995:
        return _money(x, cur, signed=signed)
    sign = "−" if x < 0 else ("+" if signed and x > 0 else "")
    text = f"{sign}${abs(x):,.0f}"
    return text if cur == "USD" else f"{text.replace('$', '')} {cur}"


def _pct(v: Any) -> str:
    text = _p().pct(v)
    return "−" + text[1:] if text.startswith("-") else text


def _days(d: float | None) -> str:
    if d is None:
        return "—"
    if d < 1:
        return f"{max(1, round(d * 24))} h"
    text = f"{d:.1f}".removesuffix(".0") if d < 10 else f"{round(d):,}"
    return f"{text} day" if text == "1" else f"{text} days"


def _held(d: float | None) -> str:
    return _days(math.floor(d * 10) / 10 if d is not None and d >= 1 else d)


def _age(s: float) -> str:
    s = max(0.0, float(s))
    if s < 5400:
        return f"{max(1, round(s / 60))} min"
    if s < 2 * DAY:
        return f"{round(s / 3600)} h"
    return f"{round(s / DAY):,} days"


def _short_key(k: str) -> str:
    k = str(k or "")
    return k if len(k) <= KEY_SHORT else f"{k[:20]}…{k[-10:]}"


def _and(xs: list[str]) -> str:
    return xs[0] if len(xs) == 1 else ", ".join(xs[:-1]) + " and " + xs[-1] if xs else ""


def _median(xs: list[float]) -> float | None:
    return float(statistics.median(xs)) if xs else None


def _live_pos(p: dict) -> bool:
    return p.get("status") in ledger.LIVE and not p.get("gone_at")


def _done_pos(p: dict) -> bool:
    return p.get("status") in ledger.DONE or bool(p.get("gone_at"))


def _covers(p: dict) -> set[str]:
    """The line keys a position row speaks for: its key, else the lines of its order (`detail.keys`)."""
    return {str(p["key"])} if p.get("key") else ledger.order_keys(p)


def _detail(p: dict) -> dict:
    d = p.get("detail")
    d = db.jload(d, {}) if isinstance(d, str) else d
    return d if isinstance(d, dict) else {}


def _since(p: dict) -> float | None:
    """When a position opened as the app knows it: its first report (detail.first_seen_at), else opened_at."""
    from .cleanup import parse_ts
    return _f(_detail(p).get("first_seen_at")) or parse_ts(p.get("opened_at"))


POS_COLS = ("id, business_id, trade_id, key, status, qty, cost_basis, pnl_so_far, realized_pnl, opened_at, settles_at, "
            "detail, updated_at, source, hold, gone_at")
TRADE_COLS = "id, business_id, status, capital, expected_profit, realized_pnl, created_at, committed_at, closed_at"


def _dedupe(pos: list[dict], bid: str) -> list[dict]:
    """One row per market position (ledger.display_id): the newest report, the batch's own business's on a tie — two businesses on one market account report the same position under two table ids."""
    from . import position_accounting as pa
    return pa.dedupe(pos, preferred_bid=bid)


def _line_costs(t: dict, lines: list[dict]) -> list[float]:
    """qty × unit_cost of each placed line; lines without a unit cost share trades.capital by quantity when none has one (a robot that sent no unit costs)."""
    costs = []
    for ln in lines:
        q, u = _f(ln.get("qty")), _f(ln.get("unit_cost"))
        costs.append(q * u if q is not None and u is not None else None)
    if lines and all(c is None for c in costs):
        cap = _f(t.get("capital")) or 0.0
        qs = [max(0.0, _f(ln.get("qty")) or 0.0) for ln in lines]
        total = sum(qs)
        return [cap * q / total if total > 0 else cap / len(lines) for q in qs]
    return [c or 0.0 for c in costs]


def figures(t: dict, pos: list[dict]) -> dict:
    from . import portfolio
    t = portfolio._parse(t)
    lines = portfolio.placement_lines(t)
    costs = _line_costs(t, lines)
    ended = t["status"] not in LIVE
    rows = _dedupe(pos, t["business_id"])
    by_key: dict[str, list[dict]] = {}
    keyless: list[dict] = []
    for p in rows:
        cv = _covers(p)
        if not cv:
            keyless.append(p)
        for k in cv:
            by_key.setdefault(k, []).append(p)
    keys = list(dict.fromkeys(str(ln.get("key")) for ln in lines))
    state: dict[str, str] = {}
    for k in keys:
        ps = by_key.get(k)
        state[k] = "unseen" if not ps else ("closed" if all(_done_pos(p) for p in ps) else "open")
    unseen_keys = [k for k in keys if state[k] == "unseen"]
    if unseen_keys and keyless and len(keyless) >= len(keys):
        st = "closed" if all(_done_pos(p) for p in keyless) else "open"
        for k in unseen_keys:
            state[k] = st
    if t["status"] in SOLD:
        state = {k: "closed" for k in keys}
    out_lines = [{"key": str(ln.get("key")), "qty": ln.get("qty"), "unit_cost": _f(ln.get("unit_cost")), "cost": c,
                  "state": state.get(str(ln.get("key")), "unseen")} for ln, c in zip(lines, costs)]
    n = len(out_lines)
    closed = sum(1 for ln in out_lines if ln["state"] == "closed")
    unseen = sum(1 for ln in out_lines if ln["state"] == "unseen")
    cost = sum(costs)
    closed_cost = sum(ln["cost"] for ln in out_lines if ln["state"] == "closed")
    share = closed_cost / cost if cost > EPS else (closed / n if n else 0.0)
    live_rows = [p for p in rows if _live_pos(p)]
    pnls = [_f(p.get("pnl_so_far")) for p in live_rows]
    pnl = sum(x for x in pnls if x is not None) if any(x is not None for x in pnls) else None
    realized_closed = portfolio._realized([p for p in rows if _done_pos(p)])
    if ended:
        realized, pnl = _f(t.get("realized_pnl")), None
    else:
        realized = realized_closed
    line_cost: dict[str, float] = {}
    for ln in out_lines:
        line_cost[ln["key"]] = line_cost.get(ln["key"], 0.0) + ln["cost"]
    return {"lines": out_lines, "n": n, "closed": closed, "unseen": unseen, "open": n - closed - unseen,
            "cost": cost, "closed_cost": closed_cost, "share": share, "pnl_so_far": pnl, "realized": realized,
            "rows": rows, "live_rows": live_rows, "by_key": by_key, "line_cost": line_cost, "ended": ended}


def _rnd(v: float | None) -> float | None:
    return None if v is None else round(float(v), 6)


def sample(trade_ids: Any, now: float | None = None) -> int:
    from . import portfolio, shadow
    now = now or time.time()
    wrote = 0
    for tid in sorted({portfolio._int(x) for x in (trade_ids or []) if portfolio._int(x) is not None}):
        try:
            with db._write_lock:
                t = db.q1("SELECT id, business_id, status, lines, meta, capital, realized_pnl, committed_at "
                          "FROM trades WHERE id=?", (tid,))
                if not t or not shadow.trade_placed(t):
                    continue
                f = figures(t, db.q(f"SELECT {POS_COLS} FROM positions WHERE trade_id=?", (tid,)))
                row = (f["n"], f["closed"], _rnd(f["cost"]), _rnd(f["closed_cost"]), f["unseen"],
                       _rnd(f["pnl_so_far"]), _rnd(f["realized"]))
                last = db.q1("SELECT lines, closed_lines, cost, closed_cost, unseen_lines, pnl_so_far, realized "
                             "FROM batch_samples WHERE trade_id=? ORDER BY ts DESC, id DESC LIMIT 1", (tid,))
                if last and (last["lines"], last["closed_lines"], _rnd(last["cost"]), _rnd(last["closed_cost"]),
                             last["unseen_lines"], _rnd(last["pnl_so_far"]), _rnd(last["realized"])) == row:
                    continue
                db.insert("batch_samples", {"trade_id": tid, "business_id": t["business_id"], "ts": now,
                                            "lines": row[0], "closed_lines": row[1], "cost": row[2] or 0.0,
                                            "closed_cost": row[3] or 0.0, "unseen_lines": row[4],
                                            "pnl_so_far": row[5], "realized": row[6]})
                wrote += 1
        except Exception as e:
            try:
                events.emit("error", f"the sell-through sample of portfolio #{tid} was not recorded: {e}")
            except Exception:
                pass
    return wrote


def prune(cut: float, dry: bool = False) -> int:
    """Samples older than `cut`, never a batch's newest (what its next sample is compared with): cleanup.prune_batch_samples."""
    keep = "id NOT IN (SELECT MAX(id) FROM batch_samples GROUP BY trade_id)"
    n = int((db.q1(f"SELECT COUNT(*) n FROM batch_samples WHERE ts<? AND {keep}", (cut,)) or {}).get("n") or 0)
    if n and not dry:
        db.x(f"DELETE FROM batch_samples WHERE ts<? AND {keep}", (cut,))
    return n


def curve(samples: list[dict], start: float) -> list[list[float]]:
    """[[hours since placed, share sold through]] — the samples' closed cost ÷ cost (by lines without a cost), from [0, 0] at placing, at most CURVE_MAX points (evenly thinned, the newest kept)."""
    pts: list[list[float]] = [[0.0, 0.0]]
    for s in samples:
        c = _f(s.get("cost")) or 0.0
        share = (_f(s.get("closed_cost")) or 0.0) / c if c > EPS else \
            ((s.get("closed_lines") or 0) / s["lines"] if s.get("lines") else 0.0)
        h = max(0.0, (float(s["ts"]) - start) / 3600)
        pts.append([round(h, 3), round(min(1.0, max(0.0, share)), 4)])
    if len(pts) > CURVE_MAX:
        step = (len(pts) - 1) / (CURVE_MAX - 1)
        pts = [pts[min(len(pts) - 1, round(i * step))] for i in range(CURVE_MAX)]
    return pts


def _running(bs: list[dict], now: float) -> dict:
    pj = _p()
    ids = [b["id"] for b in bs]
    out: dict[str, Any] = {"by": {}, "days": {}, "picture_days": {}, "install": 0.0, "t0": None}
    if not ids:
        return out
    m = _marks(len(ids))
    facts: dict[str, list[dict]] = {i: [] for i in ids}
    for f in db.q(f"SELECT business_id, engine, mock, gated, charge, status, submitted_at FROM projection_fit_facts "
                  f"WHERE business_id IN ({m})", ids):
        facts[f["business_id"]].append(f)
    robots: dict[str, float] = {i: 0.0 for i in ids}
    pictures: dict[str, float] = {}
    for r in db.q(f"SELECT business_id, CAST(ts / 86400 AS INTEGER) d, SUM(cost_usd) s FROM usage WHERE business_id IN "
                  f"({m}) AND source='image' GROUP BY business_id, d", ids):
        pictures[r["business_id"]] = pictures.get(r["business_id"], 0.0) + float(r["s"] or 0.0)
        out["picture_days"][int(r["d"])] = out["picture_days"].get(int(r["d"]), 0.0) + float(r["s"] or 0.0)
    first: dict[str, float] = {}
    first_cost: dict[str, float] = {}
    spent: list[dict] = []
    for some, but in (([i for i in ids if i not in pictures], ""), (list(pictures), "AND source!='image' ")):
        spent += db.q(f"SELECT business_id, CAST(ts / 86400 AS INTEGER) d, SUM(cost_usd) s, MIN(ts) t0, "
                      f"MIN(CASE WHEN cost_usd>0 THEN ts END) c0 FROM usage WHERE business_id IN ({_marks(len(some))}) "
                      f"{but}GROUP BY business_id, d", some) if some else []
    for r in spent:
        s = float(r["s"] or 0.0)
        robots[r["business_id"]] += s
        out["days"][int(r["d"])] = out["days"].get(int(r["d"]), 0.0) + s
        first[r["business_id"]] = min(first.get(r["business_id"], now), float(r["t0"]))
        if r["c0"] is not None:
            first_cost[r["business_id"]] = min(first_cost.get(r["business_id"], now), float(r["c0"]))
    own = {r["business_id"] for r in db.q(f"SELECT DISTINCT business_id FROM usage WHERE business_id IN ({m}) AND "
                                          "cost_usd=0 AND source='agent-own'", ids)}
    for b in bs:
        fs = facts[b["id"]]
        t0 = min([first.get(b["id"], now), *(float(f["submitted_at"]) for f in fs)] or [now])
        c = pj.costs(b, now, {"facts": fs, "t0": t0, "robots": robots[b["id"]], "own_plan": b["id"] in own})
        billed_on = not c["sponsored"] or bool(pj.SPONSORED_FITS_BILLED)
        firsts = [first_cost[b["id"]]] if b["id"] in first_cost else []
        if billed_on:
            for f in fs:
                if f["engine"] == "p34" and not f["mock"] and _f(f["charge"]) is not None:
                    d = int(float(f["submitted_at"]) // DAY)
                    out["days"][d] = out["days"].get(d, 0.0) + float(f["charge"])
                    firsts.append(float(f["submitted_at"]))
        if firsts:
            out["t0"] = min([*firsts, *([out["t0"]] if out["t0"] is not None else [])])
        pics = pictures.get(b["id"], 0.0)
        out["by"][b["id"]] = {"robots": float(c["robots_window"]), "billed": float(c["fits_billed"]), "pictures": pics,
                              "metered": float(c["fits_sponsored_metered"]), "no_price": int(c["fits_no_price"]),
                              "own_plan": b["id"] in own, "sponsored": bool(c["sponsored"]),
                              "total": float(c["robots_window"]) + float(c["fits_billed"]) + pics}
    r = db.q1("SELECT SUM(cost_usd) s FROM usage WHERE business_id IS NULL AND COALESCE(source,'') NOT LIKE 'bot.%'")
    out["install"] = float((r or {}).get("s") or 0.0)
    return out


def _live_bs(bs: list[dict]) -> list[dict]:
    return [b for b in bs if b.get("status") != "archived" and not (b.get("meta") or {}).get("demo")]


def _markets(bs: list[dict]) -> tuple[list[dict], dict[str, str]]:
    """The market rows (projections.market_groups' markets, split by currency: a non-USD business's money is listed in its own currency) and each business's row key."""
    rows: dict[str, dict] = {}
    of: dict[str, str] = {}
    byid = {b["id"]: b for b in bs}
    for g in _p().market_groups(bs):
        for bid in g["business_ids"]:
            cur = _cur(byid[bid])
            key = g["market_id"] if cur == "USD" else f"{g['market_id']}:{cur}"
            r = rows.setdefault(key, {"key": key, "market_id": g["market_id"], "currency": cur, "usd": cur == "USD",
                                      "label": g["label"] if cur == "USD" else f"{g['label']} ({cur})",
                                      "business_ids": [], "names": []})
            if bid not in r["business_ids"]:
                r["business_ids"].append(bid)
                if byid[bid].get("name"):
                    r["names"].append(byid[bid]["name"])
            of[bid] = key
    for r in rows.values():
        names = _and(r["names"]) or short_name(r["label"])
        r["short"] = names if r["usd"] else f"{names} ({r['currency']})"
    return list(rows.values()), of


def _compute(bs: list[dict], now: float) -> dict:
    """Everything the payload, the state review's screen line and its totals check read — one pass of grouped, indexed queries."""
    from . import portfolio, shadow, position_accounting as pa
    positions = pa.snapshot()
    duplicate_trades = pa.duplicate_trade_ids(positions)
    bs = _live_bs(bs)
    byid = {b["id"]: b for b in bs}
    markets, of = _markets(bs)
    ids = list(byid)
    m = _marks(len(ids)) if ids else ""
    from . import autopay
    placed = db.q(f"SELECT {TRADE_COLS}, {autopay.NO_MONEY_SQL} no_money FROM trades t WHERE business_id IN ({m}) "
                  f"AND {shadow.PLACED_TRADE_SQL} ORDER BY id", ids) if ids else []
    for t in placed:
        t["start"] = float(t.get("committed_at") or t.get("created_at") or now)
        t["live"] = t["status"] in LIVE
        t["sold"] = t["status"] in SOLD
        t["no_money"] = bool(t.get("no_money"))
        t["duplicate_positions"] = t["id"] in duplicate_trades
    ended = sorted([t for t in placed if not t["live"]], key=lambda t: -float(t.get("closed_at") or t["start"]))
    reconciled = pa.settled_results(ended, positions)
    for t in ended:
        if t["id"] in reconciled:
            t["realized_pnl"] = reconciled[t["id"]]
    shown_ids = [t["id"] for t in placed if t["live"]] + [t["id"] for t in ended[:CLOSED_SHOWN]]
    full: dict[int, dict] = {}
    pos_of: dict[int, list[dict]] = {}
    samples: dict[int, list[dict]] = {}
    live_ids = [t["id"] for t in placed if t["live"]]
    if shown_ids:
        for t in db.q(f"SELECT id, business_id, status, lines, meta, capital, realized_pnl FROM trades WHERE id IN "
                      f"({_marks(len(shown_ids))})", shown_ids):
            full[t["id"]] = t
    if live_ids:
        wanted = set(live_ids)
        for p in positions:
            if p.get("trade_id") in wanted:
                pos_of.setdefault(p["trade_id"], []).append(p)
    window = now - TREND_DAYS * DAY
    sample_ids = [t["id"] for t in placed if t["live"] or float(t.get("closed_at") or now) >= window
                  or t["id"] in shown_ids]
    if sample_ids:
        for s in db.q(f"SELECT trade_id, ts, lines, closed_lines, cost, closed_cost FROM batch_samples WHERE trade_id "
                      f"IN ({_marks(len(sample_ids))}) ORDER BY trade_id, ts, id", sample_ids):
            samples.setdefault(s["trade_id"], []).append(s)
    half: dict[int, float] = {}
    if placed:
        pids = [t["id"] for t in placed]
        for r in db.q(f"SELECT trade_id, MIN(ts) ts FROM batch_samples WHERE trade_id IN ({_marks(len(pids))}) AND "
                      f"cost>0 AND closed_cost>=cost*{HALF} GROUP BY trade_id", pids):
            half[r["trade_id"]] = float(r["ts"])
    order_days, _stale_days = ledger._rules()
    batches: list[dict] = []
    for t in placed:
        if t["id"] in full and t["id"] in reconciled:
            full[t["id"]]["realized_pnl"] = reconciled[t["id"]]
        f = figures(full[t["id"]], pos_of.get(t["id"], [])) if t["id"] in full else None
        cost = f["cost"] if f and f["cost"] > EPS else (_f(t.get("capital")) or (f["cost"] if f else 0.0))
        t["cost"] = cost
        t["f"] = f
        t["realized"] = _f(t.get("realized_pnl")) if not t["live"] else (f["realized"] if f else None)
        t["held_days"] = (float(t["closed_at"]) - t["start"]) / DAY if t.get("closed_at") and not t["live"] else None
        t["half_days"] = (half[t["id"]] - t["start"]) / DAY if t["id"] in half and t["status"] != "cancelled" \
            else None
        t["market"] = of.get(t["business_id"])
        batches.append(t)
    close_days: dict[str, list[float]] = {}
    for t in batches:
        if t["held_days"] is not None and t["sold"]:
            close_days.setdefault(t["market"], []).append(max(0.0, t["held_days"]))
    for t in batches:
        t["slow"] = []
        if not t["live"]:
            continue
        f = t["f"] or {"live_rows": [], "rows": []}
        stale = [p for p in f["live_rows"] if p.get("status") == "stale"]
        from .cleanup import parse_ts
        late = [p for p in f["live_rows"] if p.get("status") != "stale" and parse_ts(p.get("settles_at")) is not None
                and parse_ts(p.get("settles_at")) < now - PAST_SETTLE_S]
        if stale:
            t["slow"].append(("stale", WORDS["slow_stale"].format(n=len(stale), s=_s(len(stale)))))
        if late:
            t["slow"].append(("past_settles", WORDS["slow_settle"].format(n=len(late), s=_s(len(late)))))
        if ledger.old_order(t, bool(pos_of.get(t["id"])), now, order_days):
            t["slow"].append(("old_order", WORDS["slow_old"].format(days=f"{order_days:g}")))
        med = _median(close_days.get(t["market"], []))
        if len(close_days.get(t["market"], [])) >= SLOW_MIN_CLOSED and med is not None \
                and now - t["start"] > SLOW_PACE * max(med, 1 / 24) * DAY:
            t["slow"].append(("market_pace", WORDS["slow_pace"].format(age=_age(now - t["start"]), x=f"{SLOW_PACE:g}",
                                                                      median=_days(med))))
    run = _running(bs, now)
    return {"bs": bs, "byid": byid, "markets": markets, "of": of, "batches": batches, "pos_of": pos_of,
            "samples": samples, "close_days": close_days, "running": run, "now": now, "ended": ended,
            "shown": shown_ids, "positions": positions}


def _money_batches(ts: list[dict]) -> list[dict]:
    return [t for t in ts if not t.get("no_money") and not t.get("duplicate_positions")]


def _agg(ts: list[dict]) -> dict:
    ts = _money_batches(ts)
    live = [t for t in ts if t["live"]]
    ended = [t for t in ts if not t["live"]]
    cost = sum(t["cost"] for t in live)
    closed_cost = sum(t["f"]["closed_cost"] for t in live if t["f"])
    capital = cost - closed_cost
    lines = sum(t["f"]["n"] for t in live if t["f"])
    closed = sum(t["f"]["closed"] for t in live if t["f"])
    unseen = sum(t["f"]["unseen"] for t in live if t["f"])
    share = closed_cost / cost if cost > EPS else (closed / lines if lines else None)
    unreal = [t["f"]["pnl_so_far"] for t in live if t["f"] and t["f"]["pnl_so_far"] is not None]
    real_open = [t["f"]["realized"] for t in live if t["f"] and t["f"]["realized"] is not None]
    done = [t for t in ended if t["realized"] is not None]
    earned = sum(t["realized"] for t in done)
    sold = [t for t in done if t["sold"]]
    s_earned = sum(t["realized"] for t in sold)
    d_cost = sum(t["cost"] for t in sold)
    ret = s_earned / d_cost if sold and d_cost > EPS else None
    held_cost = sum(t["cost"] for t in sold if t["held_days"] is not None)
    held_avg = sum(t["cost"] * max(0.0, t["held_days"]) for t in sold if t["held_days"] is not None) / held_cost \
        if held_cost > EPS else None
    weight = sum(t["cost"] * max(1.0, t["held_days"] or 0) for t in sold)
    annual = s_earned / weight * 365 if held_avg is not None and held_avg >= ANNUAL_MIN_DAYS and weight > EPS \
        else None
    revenue = d_cost + s_earned if sold else None
    halves = [t["half_days"] for t in ts if t["half_days"] is not None]
    closes = [max(0.0, t["held_days"]) for t in ended if t["held_days"] is not None and t["sold"]]
    oldest = min((t["start"] for t in live), default=None)
    return {"live": len(live), "ended": len(ended), "with_result": len(done), "placed": cost, "capital": capital,
            "closed_cost": closed_cost, "lines": lines, "closed": closed, "unseen": unseen, "share": share,
            "unrealized": sum(unreal) if unreal else None, "realized_open": sum(real_open) if real_open else None,
            "earned": earned, "ended_cost": d_cost, "ret": ret, "annual": annual, "held_avg": held_avg,
            "revenue": revenue,
            "gross_margin": s_earned / revenue if revenue and abs(revenue) > EPS else None,
            "slow": sum(1 for t in live if t["slow"]), "half": _median(halves) if len(halves) >= HALF_MIN else None,
            "half_n": len(halves), "close": _median(closes), "close_n": len(closes), "oldest": oldest}


def _batch_row(c: dict, t: dict) -> dict:
    now = c["now"]
    b = c["byid"].get(t["business_id"]) or {}
    mk = next((r for r in c["markets"] if r["key"] == t["market"]), {})
    cur = mk.get("currency") or "USD"
    f = t["f"] or {"n": 0, "closed": 0, "unseen": 0, "share": 1.0 if not t["live"] else 0.0, "pnl_so_far": None,
                   "realized": None}
    cancelled = t["status"] == "cancelled"
    lines_label = WORDS["lines_label"].format(k=f["closed"], n=f["n"])
    if f["unseen"]:
        lines_label += " · " + WORDS["unseen"].format(u=f["unseen"])
    if cancelled:
        lines_label = WORDS["cancelled_lines"]
    if t["live"]:
        u, r = f["pnl_so_far"], f["realized"]
        pnl_label = (WORDS["pnl_live_realized"] if r is not None else WORDS["pnl_live"]).format(
            u=_money(u or 0.0, cur, signed=True), r=_money(r, cur, signed=True))
        so_far = (u or 0.0) + (r or 0.0)
        ret = so_far / t["cost"] if t["cost"] > EPS and (u is not None or r is not None) else None
        ret_label = WORDS["ret_so_far"].format(r=_pct(ret)) if ret is not None else "—"
        annual = None
    else:
        r = t["realized"]
        pnl_label = WORDS["pnl_ended"].format(r=_money(r, cur, signed=True)) if r is not None else WORDS["pnl_unknown"]
        ret = r / t["cost"] if r is not None and t["cost"] > EPS and t["sold"] else None
        days = t["held_days"]
        annual = ret * 365 / max(1.0, days) if ret is not None and days is not None and days >= ANNUAL_MIN_DAYS \
            else None
        ret_label = _pct(ret) if ret is not None else "—"
    st = t["status"]
    from . import portfolio
    status_label = portfolio.status_label({"status": st, "committed_at": t.get("committed_at"), "meta": {}})
    slow_label = WORDS["slow_label"].format(why="; ".join(w for _k, w in t["slow"])) if t["slow"] else ""
    no_money = WORDS["no_money"] if t.get("no_money") else ""
    pts = [] if cancelled else curve(c["samples"].get(t["id"], []), t["start"])
    share = None if cancelled else round(f["share"], 4)
    return {"id": t["id"], "business_id": t["business_id"], "business": b.get("name") or "", "market": t["market"],
            "market_label": b.get("name") or mk.get("short") or mk.get("label") or "",
            "market_tip": " · ".join(x for x in (mk.get("label"), b.get("name")) if x),
            "title": WORDS["batch_title"].format(id=t["id"]),
            "label": WORDS["batch_label"].format(id=t["id"], ago=_p()._ago_words(t["start"], now)),
            "placed_prefix": WORDS["placed"], "placed_at": t["start"], "closed_at": t.get("closed_at"),
            "href": f"#/b/{t['business_id']}/portfolios?p={t['id']}", "status": st, "status_label": status_label,
            "live": t["live"], "cost": round(t["cost"], 2), "cost_label": _money(t["cost"], cur),
            "lines": f["n"], "closed_lines": f["closed"], "unseen_lines": f["unseen"], "lines_label": lines_label,
            "sell_through": share, "sell_through_label": "—" if cancelled else _pct(f["share"]), "curve": pts,
            "curve_label": WORDS["curve_label"].format(id=t["id"]),
            "realized": t["realized"], "unrealized": f["pnl_so_far"] if t["live"] else None, "pnl_label": pnl_label,
            "ret": ret, "ret_label": ret_label, "annual": annual,
            "annual_label": f"{_pct(annual)} a year" if annual is not None else
            WORDS["annual_short"].format(days=_held(t["held_days"])) if ret is not None and t["held_days"] is not None
            else "",
            "days_held": t["held_days"], "slow": bool(t["slow"]), "slow_reasons": [k for k, _w in t["slow"]],
            "slow_label": slow_label, "currency": cur, "usd": cur == "USD",
            "no_money": bool(no_money), "no_money_label": no_money,
            "tip": f"{WORDS['batch_title'].format(id=t['id'])} of {b.get('name') or 'its business'}: "
                   f"{_exact(t['cost'], cur)} placed · {lines_label} · {pnl_label}" + (f" · {no_money}" if no_money
                                                                                       else "")}


def _pos_cost(f: dict, p: dict) -> float | None:
    cv = _covers(p)
    cb = _f(p.get("cost_basis"))
    lc = sum(f["line_cost"].get(k, 0.0) for k in cv)
    if not cv or lc <= EPS:
        return cb
    n_same = len(f["by_key"].get(next(iter(cv)), [])) if len(cv) == 1 else 1
    if n_same > 1:
        return cb if cb is not None else lc / n_same
    return lc


def _position_rows(c: dict) -> tuple[list[dict], int, int]:
    now = c["now"]
    out: list[dict] = []
    seen: set[str] = set()
    for t in c["batches"]:
        if not t["live"] or not t["f"]:
            continue
        for p in t["f"]["live_rows"]:
            seen.add(p["canonical_id"])
            out.append(_pos_row(c, p, t["market"], t["id"], _pos_cost(t["f"], p), now, owner=t["business_id"],
                                in_capital=not t["no_money"], no_money=t["no_money"]))
    ids = list(c["byid"])
    live_ids = [t["id"] for t in c["batches"] if t["live"]]
    outside = 0
    if ids:
        rows = [p for p in c["positions"] if p["business_id"] in ids and _live_pos(p) and p.get("trade_id") not in live_ids]
        tids = sorted({int(p["trade_id"]) for p in rows if p.get("trade_id") is not None})
        owners = {int(r["id"]): r["business_id"] for r in db.q(
            f"SELECT id, business_id FROM trades WHERE id IN ({_marks(len(tids))})", tids)} if tids else {}
        for p in rows:
            if p["canonical_id"] in seen:
                continue
            seen.add(p["canonical_id"])
            outside += 1
            tid = p.get("trade_id")
            owner = owners.get(int(tid)) if tid is not None else None
            out.append(_pos_row(c, p, c["of"].get(p["business_id"]), tid if owner else None, _f(p.get("cost_basis")),
                                now, in_capital=False, owner=owner))
    out.sort(key=lambda r: (-(r["since"] or 0), r["id"]))
    return out[:POSITIONS_MAX], outside, len(out)


def _pos_row(c: dict, p: dict, market: str | None, tid: int | None, cost: float | None, now: float, *,
             in_capital: bool = True, owner: str | None = None, no_money: bool = False) -> dict:
    from .cleanup import parse_ts
    mk = next((r for r in c["markets"] if r["key"] == market), {})
    cur = mk.get("currency") or "USD"
    b = c["byid"].get(p.get("reporting_business_id", p["business_id"])) or {}
    pnl = _f(p.get("realized_pnl")) if _f(p.get("realized_pnl")) is not None else _f(p.get("pnl_so_far"))
    ret = pnl / cost if pnl is not None and cost and cost > EPS else None
    since = _since(p)
    settles = parse_ts(p.get("settles_at"))
    slow = []
    if p.get("status") == "stale":
        slow.append(WORDS["slow_stale"].format(n=1, s=""))
    elif settles is not None and settles < now - PAST_SETTLE_S:
        slow.append(WORDS["slow_settle"].format(n=1, s=""))
    key = str(p.get("key") or "") or ", ".join(sorted(ledger.order_keys(p))[:3])
    return {"id": ledger.display_id(p), "business_id": p.get("reporting_business_id", p["business_id"]), "market": market,
            "market_label": b.get("name") or mk.get("short") or mk.get("label") or "",
            "market_tip": " · ".join(x for x in (mk.get("label"), b.get("name")) if x),
            "trade_id": tid, "in_capital": in_capital,
            "portfolio_label": WORDS["batch_title"].format(id=tid) if tid is not None else WORDS["not_linked"],
            "key": key, "key_short": _short_key(key), "cost": cost, "cost_label": _money(cost, cur),
            "pnl": pnl, "pnl_label": _money(pnl, cur, signed=True), "ret": ret, "ret_label": _pct(ret),
            "since": since, "age_days": (now - since) / DAY if since else None,
            "age_label": _age(now - since) if since else "—", "status": p.get("status"),
            "status_label": ledger.status_label(p), "slow": bool(slow),
            "slow_label": WORDS["slow_position"] if slow else "", "slow_tip": "; ".join(slow),
            "no_money_label": WORDS["no_money"] if no_money else "",
            "href": f"#/b/{owner}/portfolios?p={tid}" if tid is not None and owner else
            f"#/b/{p['business_id']}/positions",
            "currency": cur, "usd": cur == "USD"}


def _pace(a: dict, now: float) -> dict:
    out = {"oldest_label": WORDS["oldest"].format(age=_age(now - a["oldest"])) if a["oldest"] else "",
           "close_label": WORDS["close_median"].format(d=_days(a["close"]), n=a["close_n"])
           if a["close"] is not None else WORDS["close_none"],
           "half_label": WORDS["half_median"].format(d=_days(a["half"]), n=a["half_n"])
           if a["half"] is not None else WORDS["half_wait"].format(k=HALF_MIN)}
    out["pace_label"] = " · ".join(x for x in (out["oldest_label"], out["close_label"], out["half_label"]) if x)
    out["pace_tip"] = " · ".join(x for x in (out["close_label"], out["half_label"]) if x)
    return out


def _annual_label(a: dict) -> str:
    """A set of batches' yearly figure, or why there is none although a return is known (held too short)."""
    if a["annual"] is not None:
        return f"{_pct(a['annual'])} a year"
    if a["ret"] is not None and a["held_avg"] is not None:
        return WORDS["annual_short_avg"].format(days=_held(a["held_avg"]))
    return "—"


def _market_row(c: dict, r: dict, a: dict, costs: float) -> dict:
    cur = r["currency"]
    now = c["now"]
    net = a["earned"] - costs if r["usd"] else None
    slow_label = (WORDS["slow_n"].format(n=a["slow"]) if a["slow"] else WORDS["slow_none"]) if a["live"] else "—"
    lines = WORDS["lines_label"].format(k=a["closed"], n=a["lines"]) + (
        " · " + WORDS["unseen"].format(u=a["unseen"]) if a["unseen"] else "")
    short = r.get("short") or r["label"]
    if a["live"]:
        line = WORDS["market_line"].format(
            label=short, capital=_money(a["capital"], cur), live=_n(a["live"], "live portfolio"),
            st=_pct(a["share"]) if a["share"] is not None else "—", slow=slow_label,
            earned=_money(a["earned"], cur, signed=True), costs=_money(costs), net=_money(net, signed=True))
    elif a["ended"]:
        line = WORDS["market_line_idle"].format(label=short, earned=_money(a["earned"], cur, signed=True),
                                                ended=_n(a["with_result"] or a["ended"], "ended portfolio"),
                                                costs=_money(costs), net=_money(net, signed=True))
    else:
        line = WORDS["market_line_empty"].format(label=short, costs=_money(costs))
    pace = _pace(a, now)
    return {"key": r["key"], "market_id": r["market_id"], "label": short, "name": r["label"], "currency": cur,
            "usd": r["usd"], "business_ids": r["business_ids"], "names": (r.get("names") or []) if r["usd"] else [],
            "capital": a["capital"], "capital_label": _money(a["capital"], cur),
            "placed": a["placed"], "placed_label": _money(a["placed"], cur),
            "live": a["live"], "live_label": _n(a["live"], "live portfolio"),
            "ended": a["ended"], "sell_through": a["share"],
            "sell_through_label": _pct(a["share"]) if a["share"] is not None else "—", "lines_label": lines,
            "slow": a["slow"], "slow_label": slow_label, "close_days": a["close"], "half_days": a["half"],
            **pace, "slow_sub": pace["oldest_label"] if a["live"] else "",
            "slow_tip": pace["pace_tip"] if a["live"] or a["ended"] else "",
            "earned": a["earned"], "earned_label": _money(a["earned"], cur, signed=True),
            "unrealized": a["unrealized"], "unrealized_label": _money(a["unrealized"], cur, signed=True),
            "ret": a["ret"], "ret_label": _pct(a["ret"]) if a["ret"] is not None else "—",
            "annual": a["annual"], "annual_label": _annual_label(a), "held_avg": a["held_avg"],
            "costs": costs, "costs_label": _money(costs), "net": net,
            "net_label": _money(net, signed=True) if net is not None else "—", "line": line,
            "tip": f"{r['label']}: {_exact(a['placed'], cur)} placed in {_n(a['live'], 'live portfolio')}, "
                   f"{_exact(a['capital'], cur)} not back yet · {lines} · earned "
                   f"{_exact(a['earned'], cur, signed=True)} from {_n(a['with_result'], 'ended portfolio')} · "
                   f"running costs {_exact(costs)}"}


def _steps(t: dict, samples: list[dict], now: float) -> list[tuple[float, float, float]]:
    start = t["start"]
    stop = now if t["live"] else min(now, float(t.get("closed_at") or start))
    marks = [(start, float(t["cost"]))] + [(max(start, float(x["ts"])), float(x["cost"]) - float(x["closed_cost"]))
                                           for x in samples]
    out = []
    for i, (a, v) in enumerate(marks):
        b = min(stop, marks[i + 1][0]) if i + 1 < len(marks) else stop
        if b > a and abs(v) > EPS:
            out.append((a, b, v))
    return out


def _at_work(steps: list[tuple[float, float, float]], a: float, b: float) -> float:
    """Σ cost not closed yet × the seconds it was at work within [a, b]."""
    return sum(v * (min(y, b) - max(x, a)) for x, y, v in steps if y > a and x < b)


def _daily(c: dict, usd_batches: list[dict]) -> dict:
    now = c["now"]
    today = int(now // DAY)
    days = list(range(today - TREND_DAYS + 1, today + 1))
    run_days, bought = c["running"]["days"], c["running"]["picture_days"]
    run_days = {d: run_days.get(d, 0.0) + bought.get(d, 0.0) for d in {*run_days, *bought}} if bought else run_days
    cost_before = sum(v for d, v in run_days.items() if d < days[0])
    earned_ev = sorted((float(t["closed_at"] or t["start"]), t["realized"]) for t in usd_batches
                       if not t["live"] and t["realized"] is not None)
    steps = [s for t in usd_batches for s in _steps(t, c["samples"].get(t["id"], []), now)]
    by_day: dict[int, float] = {}
    for x, y, v in steps:
        d = max(int(x // DAY), days[0])
        while d * DAY < y and d <= today:
            lo, hi = max(x, d * DAY), min(y, (d + 1) * DAY)
            if hi > lo:
                by_day[d] = by_day.get(d, 0.0) + v * (hi - lo)
            d += 1
    cap, earned, costs, net = [], [], [], []
    cum_cost = cost_before
    for d in days:
        at = min(now, (d + 1) * DAY)
        v = by_day.get(d, 0.0) / max(1.0, at - d * DAY)
        e = sum(r for ts, r in earned_ev if ts <= at)
        day_cost = run_days.get(d, 0.0)
        cum_cost += day_cost
        ts = d * DAY
        cap.append([ts, round(v, 2)])
        earned.append([ts, round(e, 2)])
        costs.append([ts, round(day_cost, 4)])
        net.append([ts, round(e - cum_cost, 2)])
    return {"capital": cap, "earned": earned, "costs": costs, "net": net, "steps": steps}


def _per_day(points: list[list[float]], n: int, now: float, t0: float | None = None) -> float:
    tail = points[-n:]
    if not tail:
        return 0.0
    since = max(tail[0][0], t0) if t0 is not None else tail[0][0]
    return sum(v for _ts, v in tail) / max(1.0, (now - since) / DAY)


def _available(points: list[list[float]]) -> bool:
    return sum(1 for _ts, v in points if abs(v) > EPS) >= 2


def _funnel(c: dict, usd_ids: list[str]) -> dict:
    pj = _p()
    now = c["now"]
    cut = now - FUNNEL_DAYS * DAY
    ids = list(c["byid"])
    m = _marks(len(ids))
    mr = (db.q1(f"SELECT COUNT(*) n, COUNT(DISTINCT business_id) b FROM menus WHERE business_id IN ({m}) AND "
                "ready_at>=?", (*ids, cut)) or {}) if ids else {}
    menus, menu_bs = int(mr.get("n") or 0), int(mr.get("b") or 0)
    fits = db.q1(f"SELECT SUM(status='done' AND mock=0) done, SUM(status='done' AND mock=1) practice, "
                 f"SUM(status='done' AND mock=0 AND n_sel>0) picked FROM projection_fit_facts WHERE business_id IN "
                 f"({m}) AND submitted_at>=? AND engine IN ('p34','p34-mock')", (*ids, cut)) if ids else {}
    fits = fits or {}
    done, practice, picked = (int(fits.get(k) or 0) for k in ("done", "practice", "picked"))
    unread = sum(pj.uncounted(i, now) for i in ids)
    props = db.q(f"SELECT t.business_id, t.capital, t.expected_profit, CASE WHEN json_valid(t.meta) THEN "
                 f"json_extract(t.meta, '$.size.full') END size_full, t.fit_id, f.engine, CASE WHEN "
                 f"json_valid(f.params) THEN json_extract(f.params, '$.mock') END pmock FROM trades t LEFT JOIN fits f "
                 f"ON f.id=t.fit_id WHERE t.business_id IN ({m}) AND t.created_at>=?", (*ids, cut)) if ids else []
    pred = cap = 0.0
    apart: dict[str, int] = {}
    n_p34 = 0
    for t in props:
        if t["business_id"] not in usd_ids:
            continue
        kind = ("robot" if not t["fit_id"] else "local" if t["engine"] == "local" else
                "practice" if t["engine"] == "p34-mock" or t["pmock"] in (1, True, "true") else "p34")
        if kind != "p34":
            apart[kind] = apart.get(kind, 0) + 1
            continue
        n_p34 += 1
        cst, prf, _fees = pj.trade_line(t)
        cap += cst or 0.0
        pred += prf or 0.0
    placed = [t for t in c["batches"] if t["start"] >= cut]
    placed_cap = sum(t["cost"] for t in _money_batches(placed) if t["business_id"] in usd_ids)
    coded = len(placed) - len(_money_batches(placed))
    fit_sub = []
    if practice:
        fit_sub.append(WORDS["funnel_fits_sub"].format(n=practice, s=_s(practice)))
    if unread:
        fit_sub.append(WORDS["funnel_fits_unread"].format(n=unread, s=_s(unread)))
    prop_sub = [WORDS["funnel_proposed_sub"].format(pred=_money(pred, signed=True), cap=_money(cap))] if n_p34 else \
        [WORDS["funnel_proposed_none"]] if apart else []
    if apart:
        prop_sub.append(WORDS["funnel_proposed_apart"].format(what=", ".join(
            WORDS["funnel_apart"][k].format(n=apart[k]) for k in ("practice", "local", "robot") if apart.get(k))))
    rows = [
        {"id": "menus", "label": WORDS["funnel_menus"], "n": menus, "value": f"{menus:,}",
         "sub": WORDS["funnel_menus_sub"].format(n=_n(menu_bs, "business", "businesses")) if menus else ""},
        {"id": "fits", "label": WORDS["funnel_fits"], "n": done, "value": f"{done:,}", "sub": " · ".join(fit_sub)},
        {"id": "picked", "label": WORDS["funnel_picked"], "n": picked, "value": f"{picked:,}",
         "sub": WORDS["funnel_picked_sub"].format(p=_pct(picked / done)) if done else ""},
        {"id": "proposed", "label": WORDS["funnel_proposed"], "n": len(props), "value": f"{len(props):,}",
         "sub": " · ".join(prop_sub), "predicted": round(pred, 2), "capital": round(cap, 2), "p34": n_p34,
         "apart": apart},
        {"id": "placed", "label": WORDS["funnel_placed"], "n": len(placed), "value": f"{len(placed):,}",
         "sub": (WORDS["funnel_placed_sub"].format(cap=_money(placed_cap)) + (
             " · " + WORDS["funnel_no_money"].format(n=coded) if coded else "")) if placed
         else WORDS["funnel_placed_none"],
         "capital": round(placed_cap, 2), "no_money": coded},
    ]
    return {"label": WORDS["funnel_label"], "rows": rows}


def _tile(id_: str, value: str, sub: str = "", *, group: str = "main", raw: Any = None, series=None,
          what: str = "", spark: str = "", day: str = "", zero: bool = False) -> dict:
    """A tile; `series` its sparkline (since `day`), `zero` — the sparkline drawn from zero (a figure that goes below it: its fill hangs under the zero line)."""
    t = {"id": id_, "label": WORDS[id_], "value": value, "sub": sub, "tip": WORDS.get(f"tip_{id_}", ""),
         "group": group, "raw": raw}
    if series:
        t["series"] = series
        t["spark_label"] = (spark or WORDS["spark"]).format(what=what or WORDS[id_], day=day)
        if zero:
            t["spark_zero"] = True
    return t


def _trend_start(series: dict[str, list[list[float]]]) -> int:
    n = len(series["capital"])
    first = min((i for pts in series.values() for i, (_ts, v) in enumerate(pts) if abs(v) > EPS), default=n)
    return max(0, min(first, n - TREND_MIN_DAYS))


def view(bs: list[dict], now: float | None = None) -> dict:
    now = now or time.time()
    c = _compute(bs, now)
    run = c["running"]
    usd_rows = [r for r in c["markets"] if r["usd"]]
    usd_ids = [i for r in usd_rows for i in r["business_ids"]]
    usd_batches = _money_batches([t for t in c["batches"] if t["business_id"] in usd_ids])
    coded = [t for t in c["batches"] if t["no_money"]]
    tot = _agg(usd_batches)
    costs_by = {bid: v["total"] for bid, v in run["by"].items()}
    costs = sum(costs_by.values())
    markets = []
    for r in c["markets"]:
        a = _agg([t for t in c["batches"] if t["market"] == r["key"]])
        markets.append(_market_row(c, r, a, sum(costs_by.get(i, 0.0) for i in r["business_ids"])))
    series = _daily(c, usd_batches)
    steps = series.pop("steps")
    running = [[ts, v - run["picture_days"].get(int(ts // DAY), 0.0)] for ts, v in series["costs"]]
    burn = _per_day(running, BURN_DAYS, now, run["t0"])
    net = tot["earned"] - costs
    any_placed = bool(_money_batches(c["batches"]))
    robots = sum(v["robots"] for v in run["by"].values())
    fits = sum(v["billed"] for v in run["by"].values())
    pictures = sum(v["pictures"] for v in run["by"].values())
    trend_series = []
    labels = {"capital": WORDS["series_capital"], "earned": WORDS["series_earned"], "costs": WORDS["series_costs"],
              "net": WORDS["series_net"]}
    start = _trend_start(series)
    shown = {k: v[start:] for k, v in series.items()}
    since = _p()._day_words(shown["capital"][0][0]) if shown["capital"] else ""
    avail = {k: _available(v) for k, v in shown.items()}
    for k in ("capital", "earned", "costs", "net"):
        if avail[k]:
            last = tot["capital"] if k == "capital" else series[k][-1][1]
            trend_series.append({"id": k, "label": labels[k], "points": shown[k],
                                 "value_label": WORDS[f"value_{k}"].format(v=_money(last, signed=k == "net"))})
    usd_placed = bool(usd_batches)
    if not trend_series:
        trends_label = WORDS["trends_wait_placed" if usd_placed else "trends_wait"]
    elif not (avail["capital"] or avail["earned"]):
        trends_label = WORDS["trends_placed" if usd_placed else "trends_partial"].format(day=since)
    else:
        trends_label = WORDS["trends_label"].format(day=since)
    trends = {"available": bool(trend_series), "label": trends_label, "series": trend_series,
              "short": WORDS["trends_label"].format(day=since) if trend_series else trends_label,
              "since": shown["capital"][0][0] if shown["capital"] else None}
    spark = {s["id"]: s["points"] for s in trend_series}
    costs_sub = WORDS["costs_sub_pictures" if pictures > EPS else "costs_sub"].format(
        robots=_money(robots), fits=_money(fits), pictures=_money(pictures), burn=_money(burn))
    tiles = []
    if any_placed:
        tiles.append(_tile("capital", _money(tot["capital"]),
                           WORDS["capital_sub"].format(live=_n(tot["live"], "live portfolio"),
                                                       placed=_money(tot["placed"])),
                           raw=tot["capital"], series=spark.get("capital"), spark=WORDS["spark_capital"], day=since))
    pace = _pace(tot, now)
    if any_placed:
        st_sub = WORDS["lines_label"].format(k=tot["closed"], n=tot["lines"]) + " · " + (
            WORDS["slow_n"].format(n=tot["slow"]) if tot["slow"] else WORDS["slow_none"]) if tot["live"] else \
            WORDS["no_live"]
        tiles.append(_tile("sell_through", _pct(tot["share"]) if tot["share"] is not None else "—", st_sub,
                           raw=tot["share"]))
        tiles[-1]["tip"] += " " + pace["pace_label"] + "."
        e_sub = WORDS["unrealized_sub"].format(n=_n(tot["with_result"], "portfolio"),
                                               u=_money(tot["unrealized"] or 0.0, signed=True))
        if tot["realized_open"] is not None:
            e_sub += " · " + WORDS["unrealized_in_open"].format(r=_money(tot["realized_open"], signed=True))
        tiles.append(_tile("earned", _money(tot["earned"], signed=True), e_sub, raw=tot["earned"],
                           series=spark.get("earned"), what=WORDS["series_earned"], day=since))
        held = _days(tot["held_avg"]) if tot["held_avg"] is not None else ""
        y_sub = (WORDS["yield_sub"].format(annual=_pct(tot["annual"]), days=held) if tot["annual"] is not None else
                 WORDS["yield_sub_short"].format(days=_held(tot["held_avg"])) if held else "") \
            if tot["ret"] is not None else WORDS["no_closed"]
        tiles.append(_tile("yield", _pct(tot["ret"]) if tot["ret"] is not None else "—", y_sub, raw=tot["ret"]))
    tiles.append(_tile("costs", _money(costs), costs_sub, raw=costs, series=spark.get("costs"),
                       what=WORDS["series_costs"], day=since))
    margin = net / tot["revenue"] if tot["revenue"] and abs(tot["revenue"]) > EPS else None
    tiles.append(_tile("net", _money(net, signed=True),
                       WORDS["net_sub"].format(margin=_pct(margin)) if margin is not None else WORDS["net_sub_empty"],
                       raw=net, series=spark.get("net"), what=WORDS["series_net"], day=since, zero=True))
    lead = ("capital", "sell_through", "earned", "net") if any_placed else ("costs", "net")
    for t in tiles:
        if t["id"] in lead:
            t["lead"] = True
    if any_placed:
        tiles.append(_tile("revenue", _money(tot["revenue"]) if tot["revenue"] is not None else "—",
                           WORDS["revenue_sub"].format(margin=_pct(tot["gross_margin"]))
                           if tot["gross_margin"] is not None else WORDS["no_closed"], group="cfo",
                           raw=tot["revenue"]))
        cut = series["capital"][-RUN_RATE_DAYS][0]
        placed30 = sum(t["cost"] for t in usd_batches if t["start"] >= cut)
        avg = _at_work(steps, cut, now) / max(1.0, now - cut)
        turnover = placed30 / avg if avg > EPS else None
        tiles.append(_tile("turnover", f"{turnover:.1f}×" if turnover is not None else "—",
                           WORDS["turnover_sub"].format(placed=_money(placed30), avg=_money(avg))
                           if turnover is not None
                           else WORDS["turnover_none"], group="cfo", raw=turnover))
        first = min(t["start"] for t in _money_batches(c["batches"]))
        if now - first >= RUN_RATE_DAYS * DAY:
            earned30 = sum(t["realized"] for t in usd_batches if not t["live"] and t["realized"] is not None
                           and float(t.get("closed_at") or 0) >= cut)
            rate = (earned30 / max(1.0, (now - cut) / DAY) - _per_day(running, RUN_RATE_DAYS, now)) * 365
            tiles.append(_tile("run_rate", _money(rate, signed=True),
                               WORDS["run_rate_sub"].format(burn=_money(burn)), group="cfo", raw=rate))
        else:
            tiles.append(_tile("run_rate", "—", WORDS["after_30"], group="cfo", raw=None))
    batch_rows = [_batch_row(c, t) for t in sorted(c["batches"], key=lambda t: (-t["start"], -t["id"]))
                  if t["live"]]
    batch_rows += [_batch_row(c, t) for t in c["ended"][:CLOSED_SHOWN]]
    positions, unlinked, n_open = _position_rows(c)
    notes = []
    for r in c["markets"]:
        if not r["usd"]:
            names = [c["byid"][i]["name"] for i in r["business_ids"]]
            notes.append(WORDS["note_currency"].format(names=" and ".join(names), s="" if len(names) > 1 else "s",
                                                       cur=r["currency"]))
    metered = sum(v["metered"] for v in run["by"].values())
    if metered > EPS:
        notes.append(WORDS["note_metered"].format(x=_money(metered)))
    no_price = sum(v["no_price"] for v in run["by"].values())
    if no_price:
        notes.append(WORDS["note_no_price"].format(n=no_price, s=_s(no_price)))
    if any(v["own_plan"] for v in run["by"].values()):
        notes.append(WORDS["note_own_plan"])
    if run["install"] > EPS:
        notes.append(WORDS["note_install"].format(x=_money(run["install"])))
    if unlinked:
        notes.append(WORDS["note_unlinked"].format(n=unlinked, s=_s(unlinked)))
    if coded:
        pnl = sum((_f(t.get("realized")) or 0.0) + ((t["f"] or {}).get("pnl_so_far") or 0.0 if t["live"] else 0.0)
                  for t in coded)
        notes.append(WORDS["note_no_money"].format(n=len(coded), s=_s(len(coded)),
                                                   its="its" if len(coded) == 1 else "their",
                                                   pnl=_money(pnl, signed=True)))
    if any_placed:
        notes.append(WORDS["note_fees"])
    notes.append(WORDS["note_ipo"])
    if not any_placed:
        state, headline, text = "empty", WORDS["empty_headline"], WORDS["empty_text"]
        if coded:
            headline = WORDS["no_money_headline"].format(n=_n(len(coded), "portfolio"))
    else:
        state = "live"
        if tot["live"]:
            headline = WORDS["live_headline"].format(capital=_money(tot["capital"]),
                                                     live=_n(tot["live"], "portfolio"),
                                                     st=_pct(tot["share"]) if tot["share"] is not None else "—",
                                                     earned=_money(tot["earned"], signed=True))
        elif tot["with_result"]:
            headline = WORDS["idle_headline"].format(earned=_money(tot["earned"], signed=True),
                                                     closed=_n(tot["with_result"], "portfolio"))
            if tot["ended"] > tot["with_result"]:
                headline += WORDS["idle_unreported"].format(n=tot["ended"] - tot["with_result"])
        else:
            headline = WORDS["idle_headline_none"].format(n=_n(tot["ended"], "portfolio"))
        text = WORDS["live_text"]
        slow = [t for t in usd_batches if t["slow"]]
        if slow:
            which = "; ".join(f"#{t['id']}: {', '.join(w for _k, w in t['slow'])}" for t in slow[:3]) + (
                f" and {len(slow) - 3} more" if len(slow) > 3 else "")
            text += WORDS["slow_text"].format(n=_n(len(slow), "portfolio"), which=which)
    n_live, n_ended = sum(1 for t in c["batches"] if t["live"]), len(c["ended"])
    shown_ended = min(n_ended, CLOSED_SHOWN)
    funnel = _funnel(c, usd_ids)
    more = [WORDS["more_parts"][k] for k, there in (
        ("tiles", any(not t.get("lead") for t in tiles)), ("markets", bool(markets)), ("funnel", bool(funnel["rows"])),
        ("batches", bool(batch_rows)), ("positions", bool(positions))) if there]
    return {"title": WORDS["title"], "state": state, "headline": headline, "text": text, "tiles": tiles,
            "more_label": WORDS["more"].format(what=_and(more)) if more else "",
            "markets": markets, "batches": batch_rows, "positions": positions, "funnel": funnel,
            "trends": trends, "notes": notes,
            "markets_label": WORDS["markets_label"], "cfo_label": WORDS["cfo_label"], "columns": WORDS["columns"],
            "batches_label": (WORDS["batches_label"].format(live=n_live, ended=n_ended) if n_ended <= CLOSED_SHOWN
                              else WORDS["batches_label_more"].format(live=n_live, k=shown_ended, n=n_ended))
            if batch_rows else "",
            "positions_label": (WORDS["positions_label"].format(n=n_open) if n_open <= POSITIONS_MAX
                                else WORDS["positions_label_more"].format(k=POSITIONS_MAX, n=n_open))
            if positions else "",
            "totals": {"capital": tot["capital"], "placed": tot["placed"], "live": tot["live"], "ended": tot["ended"],
                       "sell_through": tot["share"], "slow": tot["slow"], "earned": tot["earned"],
                       "unrealized": tot["unrealized"], "realized_open": tot["realized_open"], "ret": tot["ret"],
                       "close_days": tot["close"], "half_days": tot["half"], **pace,
                       "annual": tot["annual"], "revenue": tot["revenue"], "gross_margin": tot["gross_margin"],
                       "costs": costs, "robots": robots, "fits": fits, "pictures": pictures, "metered": metered,
                       "burn": burn, "net": net, "net_margin": margin}}


def error(e: BaseException) -> dict:
    """The panel's error state (dashboard.py: a broken part never fails the route or the other parts)."""
    return {"title": WORDS["title"], "state": "error", "headline": "",
            "text": WORDS["error"].format(why=type(e).__name__), "tiles": [], "markets": [], "batches": [],
            "positions": [], "funnel": {"label": "", "rows": []}, "trends": {"available": False, "label": "",
                                                                             "series": []}, "notes": [],
            "markets_label": WORDS["markets_label"], "cfo_label": WORDS["cfo_label"], "columns": WORDS["columns"],
            "batches_label": "", "positions_label": "", "more_label": ""}


def screen_line(b: dict, now: float | None = None) -> str | None:
    if not _live_bs([b]):
        return None
    now = now or time.time()
    bs = [x for x in db.businesses() if x["market_id"] == b["market_id"]]
    v = view(bs, now)
    key = b["market_id"] if _cur(b) == "USD" else f"{b['market_id']}:{_cur(b)}"
    row = next((r for r in v["markets"] if r["key"] == key), None)
    return row["line"] if row else None


def totals_check(bs: list[dict], now: float | None = None) -> dict:
    now = now or time.time()
    c = _compute(bs, now)
    usd = {i for r in c["markets"] if r["usd"] for i in r["business_ids"]}
    by: dict[str, dict] = {}
    for bid in c["byid"]:
        ts = _money_batches([t for t in c["batches"] if t["business_id"] == bid])
        live = [t for t in ts if t["live"]]
        ended = [t for t in ts if not t["live"] and t["realized"] is not None]
        by[bid] = {"usd": bid in usd,
                   "capital_at_work": sum(t["cost"] - (t["f"]["closed_cost"] if t["f"] else 0.0) for t in live),
                   "live_capital": sum(_f(t.get("capital")) or 0.0 for t in live),
                   "closed_cost": sum(t["f"]["closed_cost"] for t in live if t["f"]),
                   "earned": sum(t["realized"] for t in ended),
                   "earned_settled_closed": sum(t["realized"] for t in ended if t["status"] in ("settled", "closed")),
                   "earned_cancelled": sum(t["realized"] for t in ended if t["status"] == "cancelled")}
    keys = ("capital_at_work", "live_capital", "closed_cost", "earned", "earned_settled_closed", "earned_cancelled")
    return {**{k: sum(v[k] for v in by.values() if v["usd"]) for k in keys}, "by_business": by}


def signature() -> str:
    """The terminal facts the panel reads, cheap (indexed or tiny): placed portfolios' changes, the samples, the newest position report, the fit facts read, menus built."""
    parts = []
    for sql in ("SELECT COUNT(*) n, MAX(updated_at) u FROM trades",
                "SELECT MAX(id) n FROM batch_samples",
                "SELECT COUNT(*) n, MAX(updated_at) u FROM positions",
                "SELECT COUNT(*) n FROM projection_fit_facts"):
        r = db.q1(sql) or {}
        parts.append(f"{r.get('n')}:{r.get('u')}")
    return "|".join(parts)
