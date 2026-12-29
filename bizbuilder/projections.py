from __future__ import annotations

import hashlib
import json
import math
import os
import re
import statistics
import threading
import time
import traceback
from typing import Any

from fastapi import APIRouter, Body, HTTPException, Query, Request

from . import account, caller, db, events, flags, safety, schemas, secretscan, vault, workflow_schema

router = APIRouter()

WINDOW_D = 30
DAY = 86400.0
MONTH = 365.25 / 12
FACTS_PER_PASS = 50
PRICES_PER_PASS = 3
PRICE_WAIT_S = DAY
REPORTS_KEPT = 26
AGENT_ASKS_PER_DAY = 2
AGENT_ASKS_KEPT = 10
RESERVE = 0.75
SCHEDULED_SHARE = 0.30
FAIL_MAX = 3
TICK_S = 60
PERIOD = {"weekly": 7 * DAY, "daily": DAY}
CADENCES = ("off", "weekly", "daily")
FIRST_GAP_S = 3600
INTERRUPTED_RETRY_S = 600
QUEUED_MAX_S = 12 * 3600
ACTIVE_SPAN_S = 3 * DAY
CHAIN_HOPS = 8
RESUME_WAIT_S = 48 * 3600
FAR_ABOVE = 0.60
TOTAL_OFF = 0.20
COST_DEFAULT = 0.10
PACK_MAX = 16 * 1024
PACK_TEXT_MAX = 2500
CARDS_KEPT = 64
SESSION_HOURS = {"m15": 0.25, "m45": 0.75, "h2": 2.0, "h10": 10.0}
BASIS_RANK = {"realized": 4, "shadow": 3, "predicted": 2, "market": 1, "none": 0}
APP_TRIGGERS = ("first", "schedule", "reconcile")
ROLE = "projection"
KEY_RE = re.compile(r"^(m15|m45|h2|h10)-\d+-\d+$")
CADENCE_RE = re.compile(r"\b(m15|m45|h2|h10)\b")
HOURS_RE = re.compile(r"(\d+(?:\.\d+)?)\s*(?:calendar\s+)?(h|hours?|days?|weeks?)\b", re.I)
SESSIONS_RE = re.compile(r"(\d+)\s*sessions?\b", re.I)
TOTAL_RE = re.compile(r"[$]\s?([\d.,]+)\s?([kKM]?)(.{0,16}?)(a month|per month|/mo|monthly|a year|per year|/yr|yearly|"
                      r"capital|on \$)", re.S)
SPONSORED_FITS_BILLED: bool | None = None

db.register_schema("""
CREATE TABLE IF NOT EXISTS projection_state (
  business_id TEXT PRIMARY KEY,
  excluded INTEGER NOT NULL DEFAULT 0,
  excluded_by TEXT NOT NULL DEFAULT '',
  excluded_at REAL,
  cadence TEXT NOT NULL DEFAULT 'weekly',
  cadence_by TEXT NOT NULL DEFAULT '',
  cadence_at REAL,
  run_id TEXT,
  run_root TEXT,
  run_judged INTEGER NOT NULL DEFAULT 1,
  attempt_at REAL,
  failures INTEGER NOT NULL DEFAULT 0,
  outcome TEXT NOT NULL DEFAULT '',
  last_error TEXT,
  last_error_at REAL,
  held TEXT NOT NULL DEFAULT '',
  pending_trigger TEXT NOT NULL DEFAULT '',
  pending_by TEXT NOT NULL DEFAULT '',
  pending_steer TEXT NOT NULL DEFAULT '',
  pending_at REAL,
  agent_asks TEXT NOT NULL DEFAULT '[]',
  updated_at REAL NOT NULL);

CREATE TABLE IF NOT EXISTS projection_fit_facts (
  fit_id TEXT PRIMARY KEY,
  business_id TEXT NOT NULL,
  engine TEXT NOT NULL,
  mock INTEGER NOT NULL DEFAULT 0,
  status TEXT NOT NULL,
  submitted_at REAL NOT NULL,
  ended_at REAL NOT NULL,
  menu_key TEXT NOT NULL,
  win TEXT,
  n_sel REAL, pred REAL,
  gated INTEGER NOT NULL DEFAULT 0,
  next_low REAL,
  sweep TEXT,
  applied REAL,
  model TEXT NOT NULL DEFAULT '',
  prefix TEXT,
  pricing_mode TEXT,
  charge REAL,
  fee_pct REAL,
  computed_at REAL NOT NULL);
CREATE INDEX IF NOT EXISTS projection_fit_facts_business ON projection_fit_facts(business_id, submitted_at);

CREATE TABLE IF NOT EXISTS projection_reports (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  business_id TEXT NOT NULL,
  run_id TEXT NOT NULL,
  reported_at REAL NOT NULL,
  doc TEXT NOT NULL,
  trigger TEXT NOT NULL DEFAULT '',
  requested_by TEXT NOT NULL DEFAULT '',
  steer TEXT NOT NULL DEFAULT '',
  inputs_sig TEXT NOT NULL DEFAULT '',
  baseline TEXT NOT NULL DEFAULT '{}',
  costs TEXT NOT NULL DEFAULT '{}',
  warnings TEXT NOT NULL DEFAULT '[]');
CREATE UNIQUE INDEX IF NOT EXISTS projection_reports_run ON projection_reports(run_id);
CREATE INDEX IF NOT EXISTS projection_reports_business ON projection_reports(business_id, id);
""")
TABLES = ("projection_state", "projection_reports", "projection_fit_facts")
workflow_schema.BUSINESS_TABLES = (*workflow_schema.BUSINESS_TABLES,
                                   *(t for t in TABLES if t not in workflow_schema.BUSINESS_TABLES))

NOT_A_PROMISE = "an estimate, never a promise"
WORDS = {
    "title": "Markets potential",
    "card_title": "Projections",
    "badge": "estimate · no trade placed yet",
    "badge_placed": "estimate · {n} placed portfolio{s} so far",
    "p34_label": "P34 as predicted — from P34's predictions — {placed}",
    "p34_bound": "an upper bound: every portfolio funded in full and every prediction realised",
    "robot_label": "Robot estimate, basis: {basis}",
    "basis_words": {"predicted": "P34's predictions", "shadow": "what unplaced portfolios would have made",
                    "realized": "realized results", "market": "the market's own record", "none": "none yet"},
    "basis_home": "Robots' estimates from P34's predictions — no trade has been placed yet, so none of it is proven.",
    "basis_home_p34": "From P34's predictions — {placed}, so none of it is proven.",
    "basis_home_p34_real": "From P34's predictions only — {placed}, not used in these figures.",
    "no_trade_placed": "no trade has been placed yet",
    "placed_no_result": "{placed} so far, no result yet",
    "placed_real": "{placed} so far, {n} with a real result",
    "not_started": "Not started — there is nothing to estimate from yet: start the business first.",
    "data_off": "The market is off (DATA off) — switch DATA on to estimate it.",
    "budget_pause": "Robot spend is paused for this install (token budget exhausted).",
    "machine": "Robots wait: the machine's resources are exhausted.",
    "agent_limit": f"Your agent asked for {AGENT_ASKS_PER_DAY} estimates of this market in the last 24 hours — the "
                   "member can ask for more on its Projections card.",
    "nothing_new": "Nothing new since the last estimate ({ago}): no P34 fit ended, no portfolio or tracked outcome "
                   "arrived. Add a comment saying what the robot should reconsider.",
    "already_queued": "A robot is already estimating this market — queued, it waits for a free robot slot.",
    "already_running": "A robot is already estimating this market — started {ago}.",
    "already_pending": "An estimate of this market is already waiting its turn (asked {ago}).",
    "agent_cadence": "An agent may only make the projection robot run less often (daily → weekly → off): the member "
                     "raises it on the business's Projections card.",
    "bad_cadence": "cadence: off, weekly or daily",
    "bad_settings": "Send excluded (true or false) or cadence (off, weekly or daily).",
    "bad_excluded": "excluded: true or false",
    "run_title": "Projection estimate",
    "only_projection": "only the projection robot reports an estimate — the member asks for one on the business's "
                       "Overview (Projections), or an agent with POST businesses/<id>/projection/evaluate",
    "refused": "the projection robot only estimates: `hcb {cmd}` is not its. It never submits P34 fits, changes menus, "
               "the schedule, parameters or the data status, proposes or reports portfolios or positions, writes "
               "memory, uses paid data calls or asks the member — state an assumption instead, and end with "
               "`hcb done --summary`.",
    "far_above": "far above what markets usually pay — read it as P34's optimism until placed trades confirm it",
    "fees_not_included": "fees not included — they lower the profit and raise the capital",
    "fee_known": "after P34's {pct} % fee on realized profit",
    "fee_unknown": "before P34's fee on realized profit (10–30 % on paid plans) — not known for this account",
    "needs_horizon": "needs the holding time — the robot's estimate states it",
    "needs_capital": "no portfolio of these picks yet — its capital is not known",
    "capital_unknown": "not known yet — {why}",
    "capital_unknown_portfolio": "{names} {has} no portfolio of {its} picks yet",
    "capital_unknown_horizon": "{names} {needs} the holding time",
    "yield_unknown_tip": "12 × a month after costs ÷ the capital needed, which is not known yet: {why}.",
    "own_plan": "runs on your own agent plan are not counted",
    "pictures_line": "pictures {cost}, on your OpenRouter key: spent, not projected to a month",
    "archived_card": "Archived — not counted in Markets potential.",
    "queued": "queued — waits for a free robot slot",
    "pending": "waits for the estimate of {name} to end",
    "running_request": "re-estimating — at your request",
    "running_schedule": "re-estimating — the {cadence} estimate",
    "still_counting": "{k} fit{s} still being counted — the figures follow within minutes",
    "none_headline": "Markets potential — not yet: no market has a P34 pick to estimate from. Each market's first "
                     "estimate follows its first pick.",
    "all_left_out": "Every market is left out of the projections — tick one below to count it.",
    "what_if_note": "What-if, not a forecast: each dollar earns the average predicted return — in the low case only "
                    "the capital its slower pace needs, the rest earns nothing; in practice P34's best picks come first "
                    "and a market may not fill larger orders. Running costs are paid every month.",
    "no_reinvest_cap": "reinvesting is not shown: neither P34's full picks, your budget nor the market's capacity is "
                       "known",
    "reinvest_nothing": "Reinvesting adds nothing here: the capital already covers what P34 picks at this pace",
    "reinvest_capped": "Reinvesting adds nothing here: the capital already reaches its cap — {cap}",
    "used_up": "the running costs would use the capital up by month {month}",
    "used_up_sum": "the sum still pays the running costs after that",
    "unplaced_line": "Unplaced portfolios so far: {words}",
    "against": "against P34's {x}",
    "against_practice": "against P34's practice fit's {x}", "against_practices": "against P34's practice fits' {x}",
    "interim": "interim",
    "interim_by": "interim — final by {day}",
    "so_far_note": "What the tracked portfolios the member did NOT place would have made so far, beside the prediction "
                   "for the same lines (`predicted`; the whole portfolio's in `predicted_portfolio`): evidence about "
                   "P34's predictions, never a realized result. `final: false` is an interim figure — the estimator's "
                   "estimate before the outcome is known (final around `knowable_at`); it may still change.",
    "shared_allowance": "its free sponsor allowance caps what these books trade together",
    "counted_again": "Counted in Markets potential again.",
    "counted_again_resumes": "Counted in Markets potential again — its {cadence} estimate resumes when something new "
                             "arrives.",
    "counted_again_data_off": "Counted in Markets potential again once DATA is back on — while DATA is off it is not "
                              "counted and no estimate runs.",
    "counted_again_not_started": "Counted in Markets potential once the business is started — until then it is not "
                                 "counted and no estimate runs.",
    "toggle": "Count in projections",
    "toggle_tip": "Ticked: this business's figures count in Markets potential. Unticked: left out — its figures stay on "
                  "its own card, and no scheduled estimate runs for it.",
    "evaluate_label": "Re-evaluate",
    "evaluate_all_label": "Re-evaluate…",
    "evaluate_all_title": "Re-evaluate the markets' projections",
    "placeholder_one": "Comment for the robot (optional) — e.g. “assume $1,000 a cycle”",
    "placeholder_all": "Comment for the robots (optional) — e.g. “assume $1,000 a cycle”",
    "more": "More figures",
    "phone_more": "More — {what}",
    "phone_parts": {"figures": "the figures", "markets": "each market"},
    "say_waits": "Waits for the estimate of {name} to end — one robot estimates at a time, after trading work.",
}
SPEND_WORDS = ("Today's robot spend for {what} is {spent} of {cap} — an estimate now could stop its trading robots "
               "for the day. Try later, or raise the cap in Settings.")


class Refused(Exception):

    def __init__(self, words: str, status: int = 409):
        super().__init__(words)
        self.words, self.status = words, status


def _plural(n: int | float, one: str, many: str | None = None) -> str:
    n = int(n)
    return f"{n:,} {one if n == 1 else (many or one + 's')}"


def _s(n: int | float) -> str:
    return "" if int(n) == 1 else "s"


def money_short(v: Any, *, signed: bool = False, bare_zero: bool = False) -> str:
    if not _ok(v):
        return "—"
    v = float(v)
    if bare_zero and abs(v) < 0.005:
        return "$0"
    sign = "−" if v < 0 else ("+" if signed and v > 0 else "")
    a = abs(v)
    if a >= 999.5:
        for div, suffix in ((1e3, "k"), (1e6, "M"), (1e9, "B")):
            x = a / div
            text = f"{x:.1f}" if x < 9.95 else f"{round(x):.0f}" if x < 99.5 else f"{round(x / 10) * 10:.0f}"
            if float(text) < 1000 or suffix == "B":
                return f"{sign}${text}{suffix}"
    if a >= 9.995:
        return f"{sign}${round(a):,.0f}"
    return f"{sign}${a:.2f}"


def pct(v: Any) -> str:
    if not _ok(v):
        return "—"
    x = float(v) * 100
    return f"{x:.1f} %".replace(".0 %", " %") if abs(x) < 10 else f"{x:,.0f} %"


def range_words(lo: Any, mid: Any, hi: Any) -> tuple[str, str]:
    vals = [x for x in (lo, mid, hi) if _ok(x)]
    signed = bool(vals) and min(vals) < 0 < max(vals)
    if not _ok(mid) and not _ok(hi):
        return "—", ""
    if not _ok(lo):
        return f"up to {money_short(hi if _ok(hi) else mid, signed=signed)}", ""
    if _ok(hi) and abs(float(hi) - float(lo)) < 0.005:
        return money_short(mid, signed=signed), ""
    return (f"{money_short(lo, signed=signed)} … {money_short(hi, signed=signed)}",
            f"mid {money_short(mid, signed=signed)}" if _ok(mid) else "")


def yield_words(y: Any) -> tuple[str, str | None, str | None]:
    if not _ok(y):
        return "—", None, None
    if float(y) > FAR_ABOVE:
        return f"> {pct(FAR_ABOVE)} a year", WORDS["far_above"], "far_above"
    return f"{pct(y)} a year", None, None


def cost_words(v: float) -> str:
    return safety.fmt_cost(v)


def cost_format() -> dict:
    """The client's `{prefix, suffix, digits}` for a count of runs × their cost (the two forms of safety.fmt_cost)."""
    if account.llm_provider() == "byok":
        return {"prefix": "$", "suffix": " on your own DeepSeek key", "digits": 2}
    return {"prefix": "", "suffix": " credits", "digits": 2}


def _ok(v: Any) -> bool:
    return isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v)


def _num(v: Any) -> float | None:
    return float(v) if _ok(v) else None


def _ago_words(ts: float | None, now: float) -> str:
    if not ts:
        return "never"
    s = max(0, now - float(ts))
    if s < 90:
        return "just now"
    if s < 5400:
        return f"{round(s / 60)} min ago"
    if s < 2 * DAY:
        return f"{round(s / 3600)} h ago"
    return f"{round(s / DAY)} days ago"


def _day_words(ts: float | None) -> str:
    return time.strftime("%a %d %b", time.gmtime(ts)) if ts else ""


def _quote(text: str, most: int = 60) -> str:
    text = " ".join(str(text or "").split())
    return f"“{text if len(text) <= most else text[:most - 1] + '…'}”"


STATE_DEFAULT = {"excluded": 0, "excluded_by": "", "excluded_at": None, "cadence": "weekly", "cadence_by": "",
                 "cadence_at": None, "run_id": None, "run_root": None, "run_judged": 1, "attempt_at": None,
                 "failures": 0, "outcome": "", "last_error": None, "last_error_at": None, "held": "",
                 "pending_trigger": "", "pending_by": "", "pending_steer": "", "pending_at": None,
                 "agent_asks": "[]", "updated_at": 0.0}


def state(bid: str) -> dict:
    """The business's projection settings and bookkeeping (the defaults while it has no row: counted, weekly)."""
    row = db.q1("SELECT * FROM projection_state WHERE business_id=?", (bid,))
    return {**STATE_DEFAULT, "business_id": bid, **(row or {})}


def _states(ids: list[str] | None = None) -> dict[str, dict]:
    rows = db.q("SELECT * FROM projection_state" + (f" WHERE business_id IN ({_marks(len(ids))})" if ids else ""),
                ids or ())
    return {r["business_id"]: {**STATE_DEFAULT, **r} for r in rows}


def _set_state(bid: str, **fields: Any) -> bool:
    cur = state(bid)
    changed = {k: v for k, v in fields.items() if cur.get(k) != v}
    if not changed:
        return False
    changed["updated_at"] = max(time.time(), float(cur.get("updated_at") or 0) + 1e-6)
    cols = ", ".join(changed)
    db.x(f"INSERT INTO projection_state(business_id, {cols}) VALUES(?, {_marks(len(changed))}) "
         f"ON CONFLICT(business_id) DO UPDATE SET " + ", ".join(f"{k}=excluded.{k}" for k in changed),
         (bid, *changed.values()))
    return True


def _marks(n: int) -> str:
    return ",".join("?" * n)


def _changed(bid: str | None) -> None:
    _VIEW.clear()
    if bid:
        _BIZ.pop(bid, None)
        events.state(bid, "projections")
    events.state(None, "projections")


def _fact_row(fid: str, now: float) -> dict | None:
    from . import contract
    f = db.q1("SELECT id, business_id, engine, status, model, submitted_at, COALESCE(changed_at, updated_at) ended_at, "
              "COALESCE(menu_id, id) menu_key, "
              "CASE WHEN json_valid(params) THEN json_extract(params, '$.window') END win, "
              "CASE WHEN json_valid(params) THEN json_extract(params, '$.mock') END pmock, "
              "json_valid(result) rv, json_valid(request) qv FROM fits WHERE id=?", (fid,))
    if not f:
        return None
    row = {"fit_id": f["id"], "business_id": f["business_id"], "engine": f["engine"],
           "mock": int(f["engine"] == "p34-mock" or f["pmock"] in (1, True, "true")), "status": f["status"],
           "submitted_at": float(f["submitted_at"]), "ended_at": float(f["ended_at"] or f["submitted_at"]),
           "menu_key": str(f["menu_key"]), "win": f["win"] if isinstance(f["win"], str) else None,
           "n_sel": None, "pred": None, "gated": 0, "next_low": None, "sweep": None, "applied": None,
           "model": f["model"] or "", "prefix": None, "pricing_mode": None, "charge": None, "fee_pct": None,
           "computed_at": now}
    try:
        q = db.q1("SELECT json_type(request, '$.billing') bt, json_extract(request, '$.billing.pricing_mode') pm, "
                  "json_extract(request, '$.billing.tokens_charged') tc, "
                  "json_extract(request, '$.billing.profit_fee.fee_pct') fee FROM fits WHERE id=?", (fid,)) \
            if f["qv"] else None
        q = q or {}
        row["fee_pct"] = _num(q.get("fee"))
        if not f["rv"] or f["status"] != "done":
            return row
        r = db.q1("SELECT json_type(result, '$.confidence_sweep') st, "
                  "json_type(result, '$.confidence_thresh_effective') te, json_type(result, '$.billing') bt, "
                  "json_extract(result, '$.billing.pricing_mode') pm, json_extract(result, '$.billing.runtime_tokens') rt, "
                  "json_extract(result, '$.billing.total_tokens') total, json_extract(result, '$.billing.settled') settled, "
                  "json_extract(result, '$.billing.tokens_charged') tc FROM fits WHERE id=?", (fid,)) or {}
        n_sel, pred = contract._selection_numbers([fid]).get(fid, (None, None))
        row["n_sel"], row["pred"] = _num(n_sel), _num(pred)
        row["gated"] = int(r.get("st") is None and r.get("te") is not None)
        if r.get("st") == "array":
            sweep = []
            applied = None
            for e in db.q("SELECT json_extract(value, '$.correction') c, json_extract(value, '$.total_predicted_profit') t, "
                          "json_extract(value, '$.applied') a FROM fits, json_each(fits.result, '$.confidence_sweep') "
                          "WHERE fits.id=?", (fid,)):
                if _ok(e["c"]) and _ok(e["t"]):
                    sweep.append([float(e["c"]), float(e["t"])])
                    if e["a"] in (1, True):
                        applied = float(e["c"])
            sweep.sort()
            row["sweep"] = json.dumps(sweep) if sweep else None
            row["applied"] = applied
            if applied is not None:
                higher = [t for c, t in sweep if c > applied]
                row["next_low"] = higher[0] if higher else None
        keys = [str(k["k"]) for k in db.q("SELECT json_extract(value, '$.key') k FROM fits, "
                                           "json_each(fits.result, '$.menu') WHERE fits.id=? LIMIT 50", (fid,))]
        prefixes = [m.group(1) for m in (KEY_RE.match(k) for k in keys) if m]
        if keys and prefixes:
            top = max(set(prefixes), key=prefixes.count)
            if prefixes.count(top) >= 0.8 * len(keys):
                row["prefix"] = top
        mode = r.get("pm") or q.get("pm") or ("runtime" if r.get("settled") is not None else None)
        if r.get("bt") == "object" or q.get("bt") == "object":
            row["pricing_mode"] = str(mode) if mode else None
            if mode == "runtime":
                rt = r.get("rt") if r.get("settled") is None else r.get("total") if r.get("settled") else None
                row["charge"] = _num(rt) if r.get("bt") == "object" else None
            else:
                row["charge"] = float(_num(q.get("tc")) or 0) + float(_num(r.get("tc")) or 0)
    except Exception:
        pass
    return row


def fill_facts(now: float | None = None, limit: int = FACTS_PER_PASS) -> int:
    now = now or time.time()
    cut = now - WINDOW_D * DAY
    want: dict[str, float] = {}
    for b in db.q("SELECT id FROM businesses"):
        for r in db.q("SELECT id, submitted_at FROM fits WHERE business_id=? AND submitted_at>=? AND "
                      "engine IN ('p34','p34-mock') AND status IN ('done','failed') AND NOT EXISTS "
                      "(SELECT 1 FROM projection_fit_facts x WHERE x.fit_id=fits.id)", (b["id"], cut)):
            want[r["id"]] = float(r["submitted_at"])
        r = db.q1("SELECT id, submitted_at FROM fits WHERE business_id=? AND engine IN ('p34','p34-mock') AND "
                  "status='done' ORDER BY submitted_at DESC LIMIT 1", (b["id"],))
        if r and not db.q1("SELECT 1 FROM projection_fit_facts WHERE fit_id=?", (r["id"],)):
            want[r["id"]] = float(r["submitted_at"])
    n = 0
    for fid in sorted(want, key=lambda k: -want[k])[:limit]:
        row = _fact_row(fid, now)
        if row:
            db.x(f"INSERT OR IGNORE INTO projection_fit_facts({', '.join(row)}) VALUES({_marks(len(row))})",
                 tuple(row.values()))
            n += 1
    return n


_price_asked: dict[str, float] = {}


def fill_prices(now: float | None = None, limit: int = PRICES_PER_PASS) -> int:
    from . import p34
    now = now or time.time()
    n = asked = 0
    for f in db.q("SELECT x.fit_id, x.ended_at, f.api FROM projection_fit_facts x JOIN fits f ON f.id=x.fit_id WHERE "
                  "x.charge IS NULL AND x.pricing_mode='runtime' AND x.engine='p34' AND x.mock=0 AND x.ended_at>=? "
                  "ORDER BY x.ended_at DESC", (now - PRICE_WAIT_S,)):
        fid, ended = f["fit_id"], float(f["ended_at"])
        last = _price_asked.get(fid, ended)
        if asked >= limit or now - last < max(TICK_S, last - ended):
            continue
        if (db.q1("SELECT json_extract(result, '$.billing.settled') s FROM fits WHERE id=?", (fid,)) or {}).get("s") != 0:
            _price_asked[fid] = now
            continue
        asked += 1
        _price_asked[fid] = now
        bill = p34.settled_bill(fid, f["api"])
        total = _num((bill or {}).get("total_tokens"))
        if total is not None:
            db.x("UPDATE projection_fit_facts SET charge=?, computed_at=? WHERE fit_id=? AND charge IS NULL",
                 (total, now, fid))
            n += 1
    for fid in [k for k, at in _price_asked.items() if now - at > PRICE_WAIT_S]:
        del _price_asked[fid]
    return n


def uncounted(bid: str, now: float) -> int:
    """Ended fits of the window whose facts the pass has not read yet (one indexed count each side)."""
    cut = now - WINDOW_D * DAY
    total = (db.q1("SELECT COUNT(*) n FROM fits WHERE business_id=? AND submitted_at>=? AND engine IN ('p34','p34-mock') "
                   "AND status IN ('done','failed')", (bid, cut)) or {}).get("n") or 0
    have = (db.q1("SELECT COUNT(*) n FROM projection_fit_facts WHERE business_id=? AND submitted_at>=?",
                  (bid, cut)) or {}).get("n") or 0
    return max(0, int(total) - int(have))


def _gather(bs: list[dict], now: float) -> dict[str, dict]:
    ids = [b["id"] for b in bs]
    out: dict[str, dict] = {i: {"facts": [], "first": None, "terminal": 0, "newest": None, "trades": [],
                                "robots": 0.0, "pictures": 0.0, "own_plan": False} for i in ids}
    if not ids:
        return out
    cut, m = now - WINDOW_D * DAY, _marks(len(ids))
    for f in db.q(f"SELECT * FROM projection_fit_facts WHERE business_id IN ({m}) AND submitted_at>=? "
                  "ORDER BY submitted_at", (*ids, cut)):
        out[f["business_id"]]["facts"].append(f)
    for r in db.q(f"""SELECT business_id, prefix, engine, mock FROM (SELECT business_id, prefix, engine, mock,
                      ROW_NUMBER() OVER (PARTITION BY business_id ORDER BY mock, submitted_at DESC) rn
                      FROM projection_fit_facts WHERE business_id IN ({m}) AND status='done') WHERE rn=1""", ids):
        out[r["business_id"]]["newest"] = r
    for r in db.q(f"SELECT business_id, MIN(submitted_at) t FROM fits WHERE business_id IN ({m}) AND "
                  "engine IN ('p34','p34-mock') GROUP BY business_id", ids):
        out[r["business_id"]]["first"] = r["t"]
    for r in db.q(f"SELECT business_id, COUNT(*) n FROM fits WHERE business_id IN ({m}) AND submitted_at>=? AND "
                  "engine IN ('p34','p34-mock') AND status IN ('done','failed') GROUP BY business_id", (*ids, cut)):
        out[r["business_id"]]["terminal"] = int(r["n"])
    fit_ids = [f["fit_id"] for g in out.values() for f in g["facts"] if f["status"] == "done"]
    for i in range(0, len(fit_ids), 400):
        chunk = fit_ids[i:i + 400]
        for t in db.q(f"SELECT business_id, id, fit_id, status, capital, expected_profit, realized_pnl, created_at, "
                      f"CASE WHEN json_valid(meta) THEN json_extract(meta, '$.size.full') END size_full FROM trades "
                      f"WHERE business_id IN ({m}) AND fit_id IN ({_marks(len(chunk))})", (*ids, *chunk)):
            out[t["business_id"]]["trades"].append(t)
    for b in bs:
        g = out[b["id"]]
        g["t0"] = max(now - WINDOW_D * DAY, float(g["first"] or b.get("created_at") or now))
        r = db.q1("SELECT (SELECT SUM(cost_usd) FROM usage WHERE business_id=? AND ts>=?) s, (SELECT SUM(cost_usd) FROM "
                  "usage WHERE business_id=? AND ts>=? AND source='image') p", (b["id"], g["t0"]) * 2) or {}
        g["pictures"] = float(r.get("p") or 0.0)
        g["robots"] = max(0.0, float(r.get("s") or 0.0) - g["pictures"])
        g["own_plan"] = bool(db.q1("SELECT 1 FROM usage WHERE business_id=? AND ts>=? AND cost_usd=0 AND "
                                   "source='agent-own' LIMIT 1", (b["id"], g["t0"])))
    return out


def fee_pct() -> float | None:
    r = db.q1("SELECT fee_pct FROM projection_fit_facts WHERE fee_pct IS NOT NULL ORDER BY submitted_at DESC LIMIT 1")
    v = _num((r or {}).get("fee_pct"))
    return v if v is not None and 0 < v < 100 else None


_SCHED: dict[tuple, dict | None] = {}


def _schedule(b: dict, t0: float, now: float) -> dict | None:
    """{per_day, window, source, cap} — menus a day the schedule starts (the coming week, capped by the daily fit cap) and the occurrences in [t0, now] under the version in force at each moment."""
    from . import schedule
    try:
        newest = db.q1("SELECT MAX(id) i FROM schedule_versions WHERE business_id=?", (b["id"],)) or {}
        key = (b["id"], newest.get("i"), b.get("cadence") or "", int(now // 3600), int(t0 // 3600))
        if key in _SCHED:
            return _SCHED[key]
        doc, source = schedule.effective(b)
        cap = int(schedule._fit_cap(b) or 0)
        out = {"per_day": None, "window": 0, "source": source, "cap": cap}
        if doc and source != "none":
            per_day = len(schedule._run_occ(doc, now, now + 7 * DAY)) / 7
            out["per_day"] = min(per_day, cap) if cap > 0 else per_day
            n = 0
            if source == "schedule":
                vs = db.q("SELECT doc, created_at FROM schedule_versions WHERE business_id=? ORDER BY id", (b["id"],))
                for i, v in enumerate(vs):
                    s = max(t0, float(v["created_at"]))
                    e = min(now, float(vs[i + 1]["created_at"]) if i + 1 < len(vs) else now)
                    if e > s:
                        n += len(schedule._run_occ(db.jload(v["doc"], {}) or {}, s, e))
            else:
                n = len(schedule._run_occ(doc, t0, now))
            if cap > 0:
                n = min(n, cap * max(1.0, (now - t0) / DAY))
            out["window"] = n
        if len(_SCHED) > 512:
            _SCHED.clear()
        _SCHED[key] = out
        return out
    except Exception:
        return None


def _book_prefix(b: dict, g: dict) -> str | None:
    newest = g.get("newest") or {}
    if newest.get("prefix"):
        return newest["prefix"]
    if b.get("market_id") == "t5market":
        m = CADENCE_RE.search(str((b.get("params") or {}).get("decision_cadence") or ""))
        if m:
            return m.group(1)
    return None


def horizon(b: dict, report: dict | None, *, layer: str, prefix: str | None = None,
            per_day: float | None = None) -> tuple[float | None, str, str]:
    """(hours | None, words, source) — the holding time from purchase to the outcome being closed."""
    if layer == "robot":
        h = _num((report or {}).get("horizon_hours"))
        return (h, f"{_hours(h)} — the robot's estimate", "robot") if h and 0 < h <= 8760 else \
            (None, WORDS["needs_horizon"], "")
    text = str((b.get("params") or {}).get("horizon") or "")
    src = _quote(text)
    m = HOURS_RE.search(text)
    if m:
        unit = m.group(2).lower()
        h = float(m.group(1)) * (1 if unit.startswith("h") else 24 if unit.startswith("d") else 168)
        if 0 < h <= 8760:
            return h, f"{_hours(h)} — read from your description's horizon ({src})", "description"
    m = SESSIONS_RE.search(text)
    if m:
        per = SESSION_HOURS.get(prefix or "") or (24 / per_day if per_day and per_day > 0 else None)
        h = int(m.group(1)) * per if per else None
        if h and 0 < h <= 8760:
            return h, f"{_hours(h)} — read from your description's horizon ({src})", "description"
    h = _num((report or {}).get("horizon_hours"))
    if h and 0 < h <= 8760:
        return h, f"{_hours(h)} — the robot's estimate (your description's horizon could not be read)", "robot"
    return None, WORDS["needs_horizon"], ""


def _hours(h: float | None) -> str:
    if not h:
        return "—"
    return f"{h:g} h" if h < 48 or h % 24 else f"{h:g} h ({h / 24:g} days)"


def costs(b: dict, now: float, g: dict | None = None) -> dict:
    try:
        g = g if g is not None else _gather([b], now)[b["id"]]
        days = max(1.0, (now - g["t0"]) / DAY)
        fits = [f for f in g["facts"] if f["engine"] == "p34" and not f["mock"]]
        sponsored = any(f["gated"] for f in g["facts"])
        priced = [f for f in fits if _ok(f["charge"])]
        billed = sum(float(f["charge"]) for f in priced) if not sponsored or SPONSORED_FITS_BILLED else 0.0
        metered = sum(float(f["charge"]) for f in priced) if sponsored and SPONSORED_FITS_BILLED is None else 0.0
        no_price = len(fits) - len(priced)
        robots, pictures = float(g["robots"]), float(g.get("pictures") or 0.0)
        month = (robots + billed) / days * MONTH
        per = MONTH / days
        n_billed = len(priced) if not sponsored or SPONSORED_FITS_BILLED else 0
        lines = [f"robots {money_short(robots * per)} · P34 fits {money_short(billed * per)} "
                 f"({_plural(n_billed, 'fit')}, as P34 billed each fit)"]
        if sponsored and SPONSORED_FITS_BILLED is None and metered:
            lines.append(f"P34 metered {money_short(metered * per)} a month for sponsored fits — whether they are "
                         "billed to you is not confirmed (not subtracted)")
        elif sponsored and SPONSORED_FITS_BILLED is False:
            lines.append("sponsored fits: free under the sponsor allowance")
        if no_price:
            lines.append(f"P34 reported no price for {_plural(no_price, 'fit')} (failed fits carry none) — not counted")
        if pictures:
            lines.append(WORDS["pictures_line"].format(cost=f"${pictures:,.2f}"))
        if g.get("own_plan"):
            lines.append(WORDS["own_plan"])
        n_days = round(days)
        lines.append(f"measured over {_plural(n_days, 'day')}" + (", including setup" if days < 14 else ""))
        return {"robots_window": round(robots, 4), "pictures_window": round(pictures, 4),
                "fits_billed": round(billed, 4), "fits_sponsored_metered": round(metered, 4), "fits_no_price": no_price, "sponsored": sponsored,
                "month": month, "robots_month": robots * per, "fits_month": billed * per,
                "metered_month": metered * per, "days": days, "lines": lines, "words": "; ".join(lines),
                "fee_pct": fee_pct()}
    except Exception as e:
        return {"robots_window": 0.0, "pictures_window": 0.0, "fits_billed": 0.0, "fits_sponsored_metered": 0.0,
                "fits_no_price": 0, "sponsored": False, "month": 0.0, "robots_month": 0.0, "fits_month": 0.0, "metered_month": 0.0,
                "days": float(WINDOW_D), "lines": [f"running costs could not be read ({type(e).__name__})"],
                "words": f"running costs could not be read ({type(e).__name__})", "fee_pct": None}


def _money_whole(v: Any) -> str:
    if not _ok(v):
        return "—"
    return ("−" if v < 0 else "") + f"${abs(float(v)):,.0f}"


def _jobj(v: Any) -> dict:
    if isinstance(v, dict):
        return v
    out = db.jload(v, {}) if isinstance(v, str) else {}
    return out if isinstance(out, dict) else {}


def trade_line(t: dict) -> tuple[float | None, float | None, bool]:
    full = _jobj(t.get("size_full"))
    fees_known = _ok(full.get("fees"))
    cost = _num(full.get("total")) if fees_known and _ok(full.get("total")) else _num(full.get("cost"))
    cost = cost if cost is not None else _num(t.get("capital"))
    profit = _num(full.get("expected_profit"))
    profit = profit if profit is not None else _num(t.get("expected_profit"))
    return cost, profit, fees_known


def p34_layer(b: dict, g: dict, now: float, report: dict | None = None) -> dict:
    days = max(1.0, (now - g["t0"]) / DAY)
    facts = g["facts"]
    mocks = [f for f in facts if f["mock"] or f["engine"] != "p34"]
    real = [f for f in facts if f["engine"] == "p34" and not f["mock"]]
    unreadable = [f for f in real if f["status"] == "done" and f["n_sel"] is None]
    newest: dict[str, dict] = {}
    for f in real:
        if f["status"] == "done" and f["n_sel"] is not None:
            if f["menu_key"] not in newest or f["submitted_at"] > newest[f["menu_key"]]["submitted_at"]:
                newest[f["menu_key"]] = f
    F = sorted(newest.values(), key=lambda f: f["submitted_at"])
    S = [f for f in F if (f["n_sel"] or 0) > 0]
    Z = [f for f in F if (f["n_sel"] or 0) <= 0]
    Zg = [f for f in Z if f["gated"]]
    prefix = _book_prefix(b, g)
    sched = _schedule(b, g["t0"], now)
    measured = len(F) / days
    menus_words = ""
    per_day = (sched or {}).get("per_day")
    window = float((sched or {}).get("window") or 0)
    if per_day and window > 0:
        completion = min(1.0, len(F) / window)
        mpd = per_day * completion
        menus_words = (f"{per_day:.2g} a day scheduled × {pct(completion)} fitted in {round(days)} days = "
                       f"{mpd:.2g} a day; measured {measured:.2g}")
    else:
        completion = None
        mpd = measured
        menus_words = f"no schedule — measured {measured:.2g} a day over {round(days)} days"
    sel = len(S) / len(F) if F else None
    preds = [float(f["pred"]) for f in S if _ok(f["pred"])]
    mid = sum(preds) / len(S) if S and preds else None
    low = (sum(float(f["next_low"]) for f in S) / len(S)) if S and all(_ok(f["next_low"]) for f in S) else None
    s_ids = {f["fit_id"] for f in S}
    by_fit: dict[str, dict] = {}
    for t in g["trades"]:
        if t["fit_id"] in s_ids and (t["fit_id"] not in by_fit or t["id"] > by_fit[t["fit_id"]]["id"]):
            by_fit[t["fit_id"]] = t
    T = []
    for t in by_fit.values():
        cost, profit, fees = trade_line(t)
        if cost is not None and cost > 0 and profit is not None:
            T.append({"id": t["id"], "fit_id": t["fit_id"], "cost": cost, "profit": profit, "fees_known": fees,
                      "status": t["status"], "created_at": t["created_at"]})
    psum = sum(t["profit"] for t in T)
    cpp = sum(t["cost"] for t in T) / psum if T and psum > 0 else None
    cap_mid = mid * cpp if mid is not None and cpp is not None else None
    h, h_words, h_src = horizon(b, report, layer="p34", prefix=prefix, per_day=per_day)
    prim = {"menus_per_day": mpd if F else None, "selection_rate": sel,
            "profit_per_portfolio": {"low": low, "mid": mid, "high": mid} if mid is not None else None,
            "capital_per_portfolio": {"mid": cap_mid} if cap_mid is not None else None,
            "horizon_hours": h, "capacity_capital": None}
    if not b.get("started"):
        st = "not_started"
    elif not F:
        st = "no_fit"
    elif not S:
        st = "no_pick"
    elif len(S) < 3:
        st = "early"
    else:
        st = "ok"
    lines: list[str] = []
    if menus_words and F:
        lines.append(f"Menus a day: {menus_words}.")
    gated_s = [f for f in S if f["gated"]]
    if gated_s:
        lines.append(f"{len(gated_s)} of {_plural(len(S), 'pick')} were cut by P34's sponsor allowance, which keeps the "
                     "lowest-profit picks: this is what the free allowance lets you trade, not what P34's model found.")
    if Zg:
        lines.append(f"The sponsor allowance served picks in {len(S)} of {len(F)} menus — {len(Zg)} came back empty "
                     "once the month's allowance was used.")
    swept = [f for f in reversed(S) if _ok(f["next_low"]) and f["sweep"]]
    if swept:
        f = swept[0]
        pairs = db.jload(f["sweep"], []) or []
        nxt = next((c for c, _t in pairs if f["applied"] is not None and c > f["applied"]), None)
        pts = round((nxt - f["applied"]) * 100) if nxt is not None else None
        lines.append(f"At {pts} more confidence points P34 predicted {_money_whole(f['next_low'])} instead of "
                     f"{_money_whole(f['pred'])} (fit {f['fit_id'][:8]}).")
    wins = list(dict.fromkeys(_win_setting(f["win"]) for f in F))
    if len(wins) > 1:
        more = len(wins) - WIN_SHOWN
        lines.append("Fits in this window used different amounts of history: "
                     + ", ".join(_win_words(w) for w in wins[:WIN_SHOWN]) + (f" and {more} more" if more > 0 else "")
                     + ".")
    if mocks:
        lines.append(f"{_plural(len(mocks), 'mock fit')} not counted.")
    if unreadable:
        lines.append(f"{_plural(len(unreadable), 'fit')} could not be read — not counted.")
    k = max(0, int(g.get("terminal") or 0) - len(facts))
    if k:
        lines.append(WORDS["still_counting"].format(k=k, s=_s(k)) + ".")
    if T:
        fees_n = sum(1 for t in T if not t["fees_known"])
        lines.append("Fees included as the portfolios state them." if not fees_n else
                     f"Fees not included in {fees_n} of {len(T)} portfolios — the capital is what the lines cost.")
        lo_c, hi_c = min(t["cost"] for t in T), max(t["cost"] for t in T)
        lines.append(f"{_plural(len(T), 'portfolio')} built in {round(days)} days: "
                     + (money_short(lo_c) if abs(hi_c - lo_c) < 0.5 else f"{money_short(lo_c)}–{money_short(hi_c)[1:]}")
                     + ".")
    failed = sum(1 for f in real if f["status"] == "failed")
    if st in ("no_fit", "no_pick") and k:
        words = _cap1(WORDS["still_counting"].format(k=k, s=_s(k))) + "."
    elif st == "no_fit" and failed:
        words = f"No P34 fit succeeded in the last 30 days — {_plural(failed, 'fit')} failed, nothing to project from yet."
    elif st == "no_fit":
        words = "No P34 fit finished in the last 30 days — nothing to project from yet."
    elif st == "no_pick":
        words = _no_pick_words(len(F), len(Z), len(Zg))
    elif st == "early":
        words = f"From only {_plural(len(S), 'pick')} — too few to trust."
    elif st == "not_started":
        words = WORDS["not_started"]
    else:
        words = ""
    return {"state": st, "words": words, "prim": prim, "fitted": len(F), "selecting": len(S),
            "served_zero_gated": len(Zg), "picked_zero": len(Z) - len(Zg), "measured": measured,
            "scheduled_per_day": per_day, "scheduled_window": window, "completion": completion, "days": days,
            "horizon": {"hours": h, "words": h_words, "source": h_src}, "portfolios": T,
            "fees_in_capital": bool(T) and all(t["fees_known"] for t in T), "facts": lines, "prefix": prefix,
            "sponsored": any(f["gated"] for f in facts), "mock": len(mocks), "unreadable": len(unreadable),
            "uncounted": k, "failed": failed,
            "spark": [[f["submitted_at"], f["pred"]] for f in S if _ok(f["pred"])][-30:],
            "fitted_menus": F}


def _no_pick_words(n: int, z: int, zg: int) -> str:
    if not zg:
        return f"P34 picked nothing in the {_plural(n, 'menu')} it fitted in 30 days."
    if zg == z:
        return (f"The sponsor allowance served picks in 0 of {_plural(n, 'menu')} in 30 days: on this sponsored market "
                "the free allowance (a monthly cap, split into slots) serves nothing once it is used up — this is not "
                "P34 finding nothing.")
    return (f"In 30 days P34 picked nothing in {z - zg} of {_plural(n, 'menu')}, and the sponsor allowance served "
            f"nothing in {zg} more once the month's allowance was used.")


WIN_SHOWN = 3


def _win_setting(w: str | None) -> str:
    try:
        from . import p34
        win = p34.norm_window(w or "")
    except Exception:
        return w or ""
    return json.dumps(p34.window_setting(win), sort_keys=True)


def _win_words(w: str) -> str:
    try:
        from . import fit_window
        return fit_window.short(db.jload(w) if w else None)
    except Exception:
        return "a custom amount"


SCEN = ("low", "mid", "high")


def _rng(v: Any, *, fill: bool = False) -> dict[str, float | None]:
    """A primitive as {low, mid, high}: a number is all three; a range's missing end stays unknown — or, with `fill`, is its mid (the robot's capital per portfolio, whose low and high are optional)."""
    if isinstance(v, dict):
        mid = _num(v.get("mid"))
        return {k: (_num(v.get(k)) if _num(v.get(k)) is not None else mid if fill else None) for k in SCEN}
    x = _num(v)
    return {k: x for k in SCEN}


def _fin(v: Any) -> float | None:
    return float(v) if _ok(v) else None


def figures(prim: dict | None, costs_month: Any, *, fee_pct: float | None = None, budget: float | None = None) -> dict:
    prim = prim or {}
    c = float(costs_month.get("month") if isinstance(costs_month, dict) else costs_month or 0)
    mpd = _num(prim.get("menus_per_day"))
    sr, pp, cp = _rng(prim.get("selection_rate")), _rng(prim.get("profit_per_portfolio")), \
        _rng(prim.get("capital_per_portfolio"), fill=True)
    hrs = _num(prim.get("horizon_hours"))
    hrs = hrs if hrs and hrs > 0 else None
    capacity = _num(prim.get("capacity_capital"))
    f = float(fee_pct) / 100 if _ok(fee_pct) and fee_pct else 0.0
    out: dict[str, Any] = {}
    for k in SCEN:
        p = mpd * sr[k] if mpd is not None and sr[k] is not None else None
        gross = p * pp[k] * MONTH if p is not None and pp[k] is not None else None
        flight = p * hrs / 24 if p is not None and hrs else None
        cap = cp[k] * max(1, math.ceil(flight - 1e-9)) if cp[k] is not None and flight is not None else None
        capped = False
        if capacity and cap and cap > capacity and gross is not None:
            gross, cap, capped = gross * capacity / cap, capacity, True
        if gross is not None and gross > 0:
            gross *= (1 - f)
        net = gross - c if gross is not None else None
        year = 12 * net if net is not None else None
        yld = year / cap if year is not None and cap else None
        ret = (pp[k] * ((1 - f) if pp[k] > 0 else 1) / cp[k]) if pp[k] is not None and cp[k] else None
        out[k] = {"per_day": _fin(p), "gross": _fin(gross), "in_flight": _fin(flight), "capital": _fin(cap),
                  "net": _fin(net), "year": _fin(year), "yield": _fin(yld), "ret": _fin(ret), "capped": capped}
    missing = [w for w, v in (("menus a day", mpd), ("the selection rate", sr["mid"]),
                              ("the profit per portfolio", pp["mid"]), ("the capital per portfolio", cp["mid"]),
                              ("the holding time", hrs)) if v is None]
    out.update({"costs_month": c, "fee_pct": float(fee_pct) if f else None, "missing": missing,
                "far_above": bool(_ok(out["mid"]["yield"]) and out["mid"]["yield"] > FAR_ABOVE), "budget": None})
    if _ok(budget) and budget > 0 and cp["mid"] and out["mid"]["in_flight"] is not None and out["mid"]["gross"] is not None:
        n = max(1, math.ceil(out["mid"]["in_flight"] - 1e-9))
        g_b = out["mid"]["gross"] * min(1.0, float(budget) / cp["mid"])
        out["budget"] = {"budget": float(budget), "capital": _fin(min(float(budget), cp["mid"]) * n),
                         "gross": _fin(g_b), "net": _fin(g_b - c), "in_flight": n}
    return out


def growth(prim: dict | None, figs: dict, costs_month: float, start: float | None,
           kmax: tuple | None = None) -> dict | None:
    if not _ok(start) or start <= 0:
        return None
    S, c = float(start), float(costs_month or 0)
    hd = (_num((prim or {}).get("horizon_hours")) or 0) / 24
    K = float(kmax[0]) if kmax and _ok(kmax[0]) and kmax[0] > 0 else S
    ramp = [min(1.0, max(0.0, (m * MONTH - hd) / MONTH)) for m in range(13)]
    curves: dict[str, list[float] | None] = {}
    unpaid: dict[str, float] = {}
    for k in ("mid", "low"):
        G, C = (figs.get(k) or {}).get("gross"), (figs.get(k) or {}).get("capital")
        if G is None or not C:
            curves[k] = None
            curves[k + "_w"] = None
            continue
        y = G / C
        Kk = min(K, C) if k == "low" else K
        w, r = [S], [S]
        uw = ur = 0.0
        for m in range(1, 13):
            nw = w[-1] + y * min(S, w[-1], Kk) * ramp[m] - c
            nr = r[-1] + y * min(r[-1], Kk) * ramp[m] - c
            uw, ur = uw + max(0.0, -nw), ur + max(0.0, -nr)
            w.append(max(0.0, nw))
            r.append(max(0.0, nr))
        curves[k + "_w"], curves[k] = w, r
        unpaid[k + "_w"], unpaid[k] = uw, ur
    if curves.get("mid") is None:
        return None
    months = ["now"] + [str(m) for m in range(1, 13)]
    series = [{"id": "withdraw_mid", "label": "Profits taken out (mid)", "y": [round(v, 2) for v in curves["mid_w"]]},
              {"id": "reinvest_mid", "label": "Profits reinvested (mid)", "y": [round(v, 2) for v in curves["mid"]]}]
    if curves.get("low") is not None:
        series.append({"id": "reinvest_low", "label": "Profits reinvested (low)", "y": [round(v, 2) for v in curves["low"]]})
    notes = []
    if not kmax:
        notes.append(WORDS["no_reinvest_cap"][:1].upper() + WORDS["no_reinvest_cap"][1:] + ".")
    elif S >= K:
        kind = kmax[2] if len(kmax) > 2 else None
        notes.append((WORDS["reinvest_nothing"] if kind == "p34" else WORDS["reinvest_capped"].format(cap=kmax[1]))
                     + ".")
    used_up: dict[str, int | None] = {}
    for s in series:
        zero = next((m for m, v in enumerate(s["y"]) if m and v <= 0), None)
        used_up[s["id"]] = zero
        if zero:
            notes.append(f"{s['label']}: {WORDS['used_up'].format(month=zero)}.")
    tips = []
    for m in range(13):
        parts = [f"{s['label']} {money_short(s['y'][m])}" for s in series]
        tips.append(("Now" if not m else f"Month {m}") + ": " + " · ".join(parts))
    rows = [[months[m]] + [money_short(s["y"][m]) for s in series] for m in range(13)]
    return {"label": "12-month what-if", "start": S, "start_label": f"Starting capital {money_short(S)}",
            "start_input": {"label": "Starting capital ($)",
                            "tip": "The capital you would put to work at the start — the curves follow it"},
            "aria": f"12-month what-if from {money_short(S)}: " + "; ".join(
                f"{s['label']} {money_short(s['y'][12])} after 12 months" for s in series),
            "months": months, "series": series,
            "cap": {"value": K, "label": kmax[1]} if kmax and _ok(kmax[0]) else None,
            "tips": tips, "note": WORDS["what_if_note"], "notes": notes,
            "table": {"title": "The numbers by month", "head": ["Month"] + [s["label"] for s in series], "rows": rows},
            "end": {s["id"]: s["y"][12] for s in series},
            "unpaid": {"withdraw_mid": round(unpaid["mid_w"], 2), "reinvest_mid": round(unpaid["mid"], 2),
                       **({"reinvest_low": round(unpaid["low"], 2)} if curves.get("low") is not None else {})},
            "used_up": used_up}


def _newest_reports(ids: list[str]) -> dict[str, dict]:
    if not ids:
        return {}
    rows = db.q(f"SELECT * FROM projection_reports WHERE id IN (SELECT MAX(id) FROM projection_reports WHERE "
                f"business_id IN ({_marks(len(ids))}) GROUP BY business_id)", ids)
    out = {}
    for r in rows:
        r["doc"] = db.jload(r["doc"], {}) or {}
        r["warnings"] = db.jload(r["warnings"], []) or []
        r["baseline"] = db.jload(r["baseline"], {}) or {}
        out[r["business_id"]] = r
    return out


def robot_prim(doc: dict | None) -> dict | None:
    """The robot's primitives as figures() reads them (None for a report with basis none)."""
    if not doc or doc.get("basis") == "none":
        return None
    cap = doc.get("capacity") if isinstance(doc.get("capacity"), dict) else {}
    return {"menus_per_day": doc.get("menus_per_day"), "selection_rate": doc.get("selection_rate"),
            "profit_per_portfolio": doc.get("profit_per_portfolio"), "capital_per_portfolio": doc.get("capital_per_portfolio"),
            "horizon_hours": doc.get("horizon_hours"), "capacity_capital": cap.get("capital")}


def _has(figs: dict | None) -> bool:
    return bool(figs) and figs["mid"]["gross"] is not None


def _market_name(market_id: str, byom: dict[str, str] | None = None) -> str:
    from . import markets
    if byom is None:
        byom = {r["id"]: r["name"] for r in db.q("SELECT id, name FROM byom_markets")}
    if byom.get(market_id):
        return byom[market_id]
    try:
        hit = markets._cache.get("catalog")
        for m in ((hit[1] or {}).get("markets") or []) if hit else []:
            if isinstance(m, dict) and m.get("id") == market_id and m.get("name"):
                return str(m["name"])
    except Exception:
        pass
    return market_id


def _usd(b: dict) -> bool:
    cur = str((b.get("params") or {}).get("currency") or "").strip()
    return not cur or "USD" in cur.upper() or "$" in cur


def layers(bs: list[dict], now: float, *, states: dict | None = None) -> dict[str, dict]:
    ids = [b["id"] for b in bs]
    gs = _gather(bs, now)
    reps = _newest_reports(ids)
    states = states if states is not None else _states(ids)
    fee = fee_pct()
    out: dict[str, dict] = {}
    for b in bs:
        g, st, rep = gs[b["id"]], states.get(b["id"]) or {**STATE_DEFAULT, "business_id": b["id"]}, reps.get(b["id"])
        doc = (rep or {}).get("doc") or None
        p34 = p34_layer(b, g, now, doc)
        cs = costs(b, now, g)
        budget = _num(b.get("portfolio_budget"))
        p34_figs = figures(p34["prim"], cs, fee_pct=fee, budget=budget) if p34["state"] in ("ok", "early") else None
        rprim = robot_prim(doc)
        if rprim is not None:
            h, _w, _s2 = horizon(b, doc, layer="robot")
            rprim = {**rprim, "horizon_hours": h}
        robot_figs = figures(rprim, cs, fee_pct=fee) if rprim else None
        out[b["id"]] = {"b": b, "st": st, "g": g, "p34": p34, "p34_figs": p34_figs if _has(p34_figs) else None,
                        "costs": cs, "report": rep, "doc": doc, "rprim": rprim,
                        "robot_figs": robot_figs if _has(robot_figs) else None, "fee_pct": fee,
                        "book": f"{b['market_id']}:{p34['prefix']}" if p34["prefix"] else
                        f"{b['market_id']}:fam:{b.get('family_id') or b['id']}",
                        "usd": _usd(b), "archived": b.get("status") == "archived",
                        "included": bool(b.get("started")) and flags.data_on(b) and not st["excluded"] and _usd(b)}
    return out


def books(L: dict[str, dict]) -> dict[str, list[str]]:
    parent = {bid: bid for bid in L}

    def find(x: str) -> str:
        while parent[x] != x:
            parent[x] = parent[parent[x]]
            x = parent[x]
        return x

    def union(a: str, c: str) -> None:
        ra, rc = find(a), find(c)
        if ra != rc:
            parent[max(ra, rc)] = min(ra, rc)

    first: dict[str, str] = {}
    for bid, x in L.items():
        if x["book"] in first:
            union(first[x["book"]], bid)
        else:
            first[x["book"]] = bid
    for bid, x in L.items():
        for other in (x["doc"] or {}).get("same_deals_as") or []:
            if isinstance(other, str) and other in L and other != bid and \
                    L[other]["b"]["market_id"] == x["b"]["market_id"]:
                union(bid, other)
    out: dict[str, list[str]] = {}
    for bid in L:
        out.setdefault(find(bid), []).append(bid)
    for k in out:
        out[k].sort(key=lambda i: (L[i]["b"]["created_at"], i))
    return out


def market_groups(bs: list[dict]) -> list[dict]:
    if not bs:
        return []
    ids = [b["id"] for b in bs]
    m = _marks(len(ids))
    newest: dict[str, dict] = {}
    docs: dict[str, dict] = {}
    try:
        for r in db.q(f"""SELECT business_id, prefix FROM (SELECT business_id, prefix,
                          ROW_NUMBER() OVER (PARTITION BY business_id ORDER BY mock, submitted_at DESC) rn
                          FROM projection_fit_facts WHERE business_id IN ({m}) AND status='done') WHERE rn=1""", ids):
            newest[r["business_id"]] = r
        docs = {k: v.get("doc") or {} for k, v in _newest_reports(ids).items()}
    except Exception:
        traceback.print_exc()
    L: dict[str, dict] = {}
    for b in bs:
        prefix = _book_prefix(b, {"newest": newest.get(b["id"])})
        L[b["id"]] = {"b": b, "doc": docs.get(b["id"]) or None, "prefix": prefix,
                      "book": f"{b['market_id']}:{prefix}" if prefix else
                      f"{b['market_id']}:fam:{b.get('family_id') or b['id']}"}
    try:
        groups = books(L)
    except Exception:
        traceback.print_exc()
        groups = {bid: [bid] for bid in L}
    try:
        byom = {r["id"]: r["name"] for r in db.q("SELECT id, name FROM byom_markets")}
    except Exception:
        byom = {}
    order = {b["id"]: i for i, b in enumerate(sorted(bs, key=lambda b: (b.get("created_at") or 0, b["id"])))}
    out: dict[str, dict] = {}
    for _root, members in sorted(groups.items(), key=lambda kv: min(order[i] for i in kv[1])):
        first = L[members[0]]
        mid = first["b"]["market_id"]
        g = out.setdefault(mid, {"market_id": mid, "label": _market_name(mid, byom), "business_ids": [], "books": []})
        g["business_ids"].extend(members)
        g["books"].append({"key": first["book"], "prefix": first["prefix"], "name": first["b"]["name"],
                           "business_ids": list(members)})
    for g in out.values():
        many = len(g["books"]) > 1
        for k in g["books"]:
            prefix, name = k.pop("prefix"), k.pop("name")
            k["label"] = prefix if many and prefix else name
    return list(out.values())


def representative(L: dict[str, dict], members: list[str], layer: str) -> str | None:
    cand = [i for i in members if L[i]["included"] and L[i]["robot_figs" if layer == "robot" else "p34_figs"]]
    if not cand:
        return None
    if layer == "robot":
        return min(cand, key=lambda i: (-BASIS_RANK.get((L[i]["doc"] or {}).get("basis"), 0), -L[i]["p34"]["fitted"],
                                        -float(L[i]["report"]["reported_at"]), L[i]["b"]["created_at"]))
    return min(cand, key=lambda i: (-L[i]["p34"]["fitted"], L[i]["b"]["created_at"]))


def _book_words(L: dict[str, dict], members: list[str], rep: str | None) -> str:
    if len(members) < 2:
        return ""
    names = [L[i]["b"]["name"] for i in members]
    keys = {L[i]["book"] for i in members}
    joined = " and ".join(names) if len(names) == 2 else ", ".join(names[:-1]) + " and " + names[-1]
    if len(keys) == 1 and ":fam:" not in next(iter(keys)):
        return f"counted once — {joined} trade the same {next(iter(keys)).split(':')[-1]} sessions"
    if len(keys) == 1:
        root = next((i for i in members if L[i]["b"]["id"] == (L[i]["b"].get("family_id") or "")), members[0])
        others = [L[i]["b"]["name"] for i in members if i != root]
        return f"counted once — {' and '.join(others)} {'is a variant' if len(others) == 1 else 'are variants'} of " \
               f"{L[root]['b']['name']}"
    claim = next((i for i in members if set((L[i]["doc"] or {}).get("same_deals_as") or []) & set(members)), members[0])
    others = [L[o]["b"]["name"] for o in members if o != claim]
    return f"counted once — the robot of {L[claim]['b']['name']} says it trades the same deals as {' and '.join(others)}"


KMAX_TIE = {"capacity": 0, "budget": 1, "p34": 2}


def _kmax(x: dict, layer: str) -> tuple[float, str, str] | None:
    figs = x["robot_figs"] if layer == "robot" else x["p34_figs"]
    cands = []
    if layer == "robot" and (x["doc"] or {}).get("capital_basis") == "full" and figs:
        if figs["mid"]["capital"]:
            cands.append((figs["mid"]["capital"], f"P34's full picks at this pace ({money_short(figs['mid']['capital'])})",
                          "p34"))
    elif x["p34_figs"] and x["p34_figs"]["mid"]["capital"]:
        c = x["p34_figs"]["mid"]["capital"]
        cands.append((c, f"P34's full picks at this pace ({money_short(c)})", "p34"))
    cap = _num((x["rprim"] or {}).get("capacity_capital")) if layer == "robot" else None
    if cap:
        cands.append((cap, f"the market's capacity ({money_short(cap)})", "capacity"))
    budget = _num(x["b"].get("portfolio_budget"))
    if budget and budget > 0 and figs and figs["mid"]["in_flight"] is not None:
        n = max(1, math.ceil(figs["mid"]["in_flight"] - 1e-9))
        cands.append((budget * n, f"your {money_short(budget)} budget × {n} in flight", "budget"))
    return min(cands, key=lambda c: (c[0], KMAX_TIE[c[2]])) if cands else None


def _growth_of(x: dict, layer: str, start: float | None = None, costs_month: float | None = None) -> dict | None:
    """The what-if of one business's layer; `costs_month`: the running costs it pays instead of its own (Home: every included variant of its book — the same costs its headline subtracts)."""
    figs = x["robot_figs"] if layer == "robot" else x["p34_figs"]
    prim = x["rprim"] if layer == "robot" else x["p34"]["prim"]
    if not figs:
        return None
    s = start if start is not None else figs["mid"]["capital"]
    c = x["costs"]["month"] if costs_month is None else costs_month
    return growth(prim, figs, c, s, _kmax(x, layer))


def _active(bid: str, now: float | None = None) -> list[dict]:
    """This business's projection runs queued or running — a bounded range read of the runs_business index (a projection run never lives ACTIVE_SPAN_S: a queued one of ours is stopped after QUEUED_MAX_S)."""
    now = now or time.time()
    return db.q("SELECT id, business_id, status, meta, created_at, started_at, parent_run FROM runs WHERE business_id=? "
                "AND created_at>=? AND role=? AND status IN ('queued','running') ORDER BY created_at",
                (bid, now - ACTIVE_SPAN_S, ROLE))


def _active_any(now: float | None = None) -> list[dict]:
    """Every projection run queued or running in the install (one _active per business — never active_runs)."""
    out: list[dict] = []
    for r in db.q("SELECT id FROM businesses"):
        out += _active(r["id"], now)
    return out


def _run(run_id: str | None) -> dict | None:
    if not run_id:
        return None
    return db.q1("SELECT id, business_id, role, status, meta, created_at, started_at, ended_at, parent_run, thread_id, "
                 "summary, signal_reason, error, cost_usd FROM runs WHERE id=?", (run_id,))


def _chain(run_id: str | None) -> list[dict]:
    """The run and its ancestors through parent_run (PK reads, at most CHAIN_HOPS), the run first."""
    out: list[dict] = []
    r = _run(run_id)
    while r and len(out) <= CHAIN_HOPS:
        out.append(r)
        if not r.get("parent_run") or r.get("role") != ROLE:
            break
        r = _run(r["parent_run"])
    return out


def _root(run_id: str | None) -> dict | None:
    """The run we queued (the chain's oldest projection run): its meta.projection says why and for whom."""
    ch = [r for r in _chain(run_id) if r.get("role") == ROLE]
    return ch[-1] if ch else None


def _provenance(run_id: str | None) -> dict:
    root = _root(run_id)
    p = (db.jload((root or {}).get("meta"), {}) or {}).get("projection")
    return p if isinstance(p, dict) else {}


def _origin(r: dict) -> tuple[dict, str | None]:
    root = _root(r["id"])
    p = (db.jload((root or {}).get("meta"), {}) or {}).get("projection")
    if isinstance(p, dict) and p:
        return p, root["id"]
    st = state(r["business_id"])
    sr = _run(st["run_root"]) if st["run_root"] and st["run_root"] != r["id"] else None
    if sr and sr["role"] == ROLE and sr["business_id"] == r["business_id"] and \
            float(sr["created_at"]) <= float(r["created_at"]) <= float(sr["created_at"]) + ACTIVE_SPAN_S:
        return _provenance(sr["id"]), sr["id"]
    return {}, (root or {}).get("id")


def _prov_of(r: dict) -> dict:
    return _origin(r)[0]


def _continues(r: dict, prev: dict) -> bool:
    if r["id"] == prev["id"] or r.get("parent_run"):
        return False
    meta = db.jload(r.get("meta"), {}) or {}
    if meta.get("projection"):
        return False
    return r["status"] in ("queued", "running") or bool(meta.get("compacted")) or \
        bool(r.get("thread_id") and r["thread_id"] == prev.get("thread_id"))


def _spend_words(what: str, spent: float, cap: float) -> str:
    sp = f"${spent:.2f}" if account.llm_provider() == "byok" else f"{spent:.2f}"
    return SPEND_WORDS.format(what=what, spent=sp, cap=safety.fmt_cost(cap))


def gate(b: dict, *, scheduled: bool) -> str | None:
    from . import ops
    if (db.get_setting("budget_state", {}) or {}).get("paused"):
        return WORDS["budget_pause"]
    if not ops.work_allowed():
        return WORDS["machine"]
    if not safety.setting("robots_enabled"):
        return "Robots are switched off for this install (Settings → Robots enabled)."
    for cap_key, bid, what in (("daily_llm_usd_per_business", b["id"], "this business"),
                               ("daily_llm_usd_total", None, "this install")):
        cap = float(safety.setting(cap_key) or 0)
        if cap <= 0:
            continue
        spent = safety.spent_today(bid)
        need = max(RESERVE, SCHEDULED_SHARE * cap) if scheduled else RESERVE
        if cap - spent < need:
            return _spend_words(what, spent, cap)
    return None


def refusal(b: dict | None, *, scheduled: bool) -> str | None:
    from . import archive
    if not b:
        return "unknown business"
    if b.get("status") == "archived":
        return archive.REFUSED
    if not b.get("started"):
        return WORDS["not_started"]
    if not flags.data_on(b):
        return WORDS["data_off"]
    ok, why = safety.allow("run", b)
    if not ok:
        return why[:1].upper() + why[1:] + ("" if why.endswith(".") else ".")
    return gate(b, scheduled=scheduled)


_SHADOW_TABLE: dict[str, bool] = {}


def _has_table(name: str) -> bool:
    if name not in _SHADOW_TABLE:
        _SHADOW_TABLE[name] = bool(db.q1("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (name,)))
    return _SHADOW_TABLE[name]


def newest_report_at(bid: str) -> float | None:
    r = db.q1("SELECT reported_at FROM projection_reports WHERE business_id=? ORDER BY id DESC LIMIT 1", (bid,))
    return float(r["reported_at"]) if r else None


def something_new(bid: str, since: float | None = None) -> bool:
    since = newest_report_at(bid) if since is None else since
    if since is None:
        return True
    if db.q1("SELECT 1 FROM projection_fit_facts WHERE business_id=? AND status='done' AND engine='p34' AND mock=0 "
             "AND ended_at>? LIMIT 1", (bid, since)):
        return True
    if db.q1("SELECT 1 FROM trades WHERE business_id=? AND created_at>? LIMIT 1", (bid, since)):
        return True
    if _has_table("shadow_tracks"):
        try:
            return bool(db.q1("SELECT 1 FROM shadow_tracks WHERE business_id=? AND changed_at>? LIMIT 1", (bid, since)))
        except Exception:
            return False
    return False


_queue_lock = threading.Lock()


def _who_words(by: str | None) -> str:
    return by or "the app's schedule"


def _agent_asks(st: dict, now: float) -> list[float]:
    asks = db.jload(st.get("agent_asks"), []) or []
    return [float(t) for t in asks if _ok(t) and now - float(t) < DAY][-AGENT_ASKS_KEPT:]


def ask(b: dict, *, trigger: str, by: str | None = None, steer: str | None = None, now: float | None = None,
        _turn: bool = False, requeued: bool = False, at_work: bool = False) -> dict:
    from . import codex_runner, orchestrator, prompts, watch
    now = now or time.time()
    request = trigger in ("member", "agent")
    steer = (steer or "").strip() or None
    with _queue_lock:
        b = db.business(b["id"]) or b
        bid = b["id"]
        why = refusal(b, scheduled=not request)
        if why:
            raise Refused(why, 409)
        st = state(bid)
        agent = request and not caller.is_member(by)
        if agent and not _turn:
            asks = _agent_asks(st, now)
            if len(asks) >= AGENT_ASKS_PER_DAY:
                raise Refused(WORDS["agent_limit"], 429)
            if not steer and not something_new(bid):
                raise Refused(WORDS["nothing_new"].format(ago=_ago_words(newest_report_at(bid), now)), 409)
        replaced = ""
        for r in _active(bid, now):
            prov = _prov_of(r)
            if r["status"] == "queued" and request and prov.get("trigger") in APP_TRIGGERS:
                if codex_runner.stop_if_active(r["id"], f"replaced by {_who_words(by)}'s request"):
                    _set_state(bid, outcome="stopped", run_judged=1)
                    continue
            raise Refused(WORDS["already_queued"] if r["status"] == "queued" else
                          WORDS["already_running"].format(ago=_ago_words(r.get("started_at") or r["created_at"], now)))
        if st["pending_trigger"] and not _turn:
            if not request:
                raise Refused("an estimate of this market is waiting its turn")
            if agent:
                raise Refused(WORDS["already_pending"].format(ago=_ago_words(st["pending_at"], now)))
            replaced = f" — it replaces the request waiting since {_ago_words(st['pending_at'], now)}"
        others = [r for r in _active_any(now) if r["business_id"] != bid]
        for r in others:
            prov = _prov_of(r)
            if r["status"] == "queued" and request and prov.get("trigger") in APP_TRIGGERS:
                if codex_runner.stop_if_active(r["id"], "a request of the member's goes first"):
                    _set_state(r["business_id"], outcome="stopped", run_judged=1)
                    _changed(r["business_id"])
                    continue
            if not request:
                raise Refused("another market's estimate works now — one at a time")
            asks = {"agent_asks": json.dumps(_agent_asks(st, now) + [now])} if agent and not _turn else {}
            _set_state(bid, pending_trigger=trigger, pending_by=by or "", pending_steer=steer or "",
                       pending_at=st["pending_at"] if _turn and st["pending_at"] else now, **asks)
            other = db.business(r["business_id"]) or {}
            _changed(bid)
            return {"run_id": None, "pending": True,
                    "said": WORDS["say_waits"].format(name=other.get("name") or "another market") + replaced}
        pack = inputs(b, now=now, request={"by": caller.third_person(by) if by else "", "steer": steer or ""})
        extra = pack_text(pack, last_error=st["last_error"] if st["outcome"] == "no_report" else None)
        meta = {"projection": {"trigger": trigger, "requested_by": by or "", "steer": steer or "",
                               "inputs_sig": pack["sig"], "queued_at": now, **({"requeued": True} if requeued else {})},
                **({orchestrator.WAS_WORKING: True} if at_work else {})}
        rid = orchestrator.queue_subtask(
            b, ROLE, WORDS["run_title"],
            prompts.action_prompt(ROLE, steer, extra, by=caller.third_person(by) if by else None),
            member=caller.is_member(by) if by else False, meta=meta)
        if not rid:
            raise Refused(WORDS["already_queued"])
        if steer and by:
            watch.mark_by(rid, by)
        fields: dict[str, Any] = {"run_id": rid, "run_root": rid, "run_judged": 0, "pending_trigger": "",
                                  "pending_by": "", "pending_steer": "", "pending_at": None, "outcome": ""}
        if trigger in APP_TRIGGERS:
            fields["attempt_at"] = now
        if agent and not _turn:
            fields["agent_asks"] = json.dumps(_agent_asks(st, now) + [now])
        _set_state(bid, **fields)
    if trigger in APP_TRIGGERS:
        what = {"first": "first projection estimate queued",
                "schedule": f"{state(bid)['cadence']} projection estimate queued — something new since the last one",
                "reconcile": "projection estimate queued by the state review — it was overdue"}[trigger]
        events.emit("supervisor", what, business_id=bid, run_id=rid)
    _changed(bid)
    cost = cost_each()
    said = (f"A robot is re-estimating {b['name']}{' with your comment' if steer else ''} — about "
            f"{cost_words(cost)}. Watch it in the console.") + replaced
    return {"run_id": rid, "pending": False, "said": said}


_COST = {"at": 0.0, "v": COST_DEFAULT}


def cost_each(now: float | None = None) -> float:
    now = now or time.time()
    if now - _COST["at"] < TICK_S:
        return _COST["v"]
    vals = []
    for r in db.q("SELECT run_id FROM projection_reports ORDER BY id DESC LIMIT 20"):
        c = (db.q1("SELECT cost_usd FROM runs WHERE id=?", (r["run_id"],)) or {}).get("cost_usd")
        if _ok(c) and c > 0:
            vals.append(float(c))
    _COST.update(at=now, v=statistics.median(vals) if len(vals) >= 3 else COST_DEFAULT)
    return _COST["v"]


def _iso(ts: float | None) -> str | None:
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(ts)) if ts else None


def _compact_figs(figs: dict | None) -> dict | None:
    if not figs:
        return None
    keys = ("net", "gross", "capital", "yield", "ret", "in_flight", "per_day")
    return {k: {s: (round(figs[s][k], 4) if _ok(figs[s][k]) else None) for s in SCEN} for k in keys} | \
        {"costs_month": round(figs["costs_month"], 2), "fee_pct": figs["fee_pct"], "missing": figs["missing"]}


SO_FAR_MAX = 10
DATA_SUMMARY_MAX = 600
DATA_QUOTE_MAX = 200
DATA_SOURCES_SHOWN = 2


def _so_far(bid: str) -> list[dict]:
    """shadow.so_far: what each tracked unplaced portfolio of the business would have made so far ([] when nothing is tracked, or the store cannot be read)."""
    try:
        from . import shadow as _shadow
        return _shadow.so_far(bid)
    except Exception:
        return []


def _so_far_total(tracks: list[dict]) -> dict | None:
    from . import shadow as _shadow
    p34 = [t for t in tracks if t["predicted_by"] == "p34"]
    s = _shadow.add_up([t for t in p34 if not t.get("practice_fit")])
    if s["n"]:
        return {**s, "practice": False}
    s = _shadow.add_up([t for t in p34 if t.get("practice_fit")])
    return {**s, "practice": True} if s["n"] else None


def _unplaced_words(tracks: list[dict]) -> str:
    s = _so_far_total(tracks) if tracks else None
    if not s:
        return ""
    v, lo, hi = s["value"], s["low"], s["high"]
    ms = lambda x: money_short(x, signed=True)
    if v is not None:
        fig = ms(v)
        if lo is not None and hi is not None:
            fig += f" ({ms(lo)} … {ms(hi)})" if abs(lo - v) > 0.005 or abs(hi - v) > 0.005 else ""
        elif lo is not None or hi is not None:
            fig += f" (at least {ms(lo)})" if lo is not None else f" (at most {ms(hi)})"
    elif lo is not None and hi is not None:
        fig = f"{ms(lo)} … {ms(hi)}"
    elif lo is not None or hi is not None:
        fig = f"at least {ms(lo)}" if lo is not None else f"at most {ms(hi)}"
    else:
        return ""
    whose = WORDS["against"] if not s.get("practice") else WORDS["against_practice" if s["n"] == 1 else
                                                                 "against_practices"]
    pred = f" {whose.format(x=ms(s['predicted']))}" if s["predicted"] is not None else ""
    tail = "" if not s["interim"] else f" ({WORDS['interim_by'].format(day=_day_words(s['knowable_at']))})" \
        if s["knowable_at"] else f" ({WORDS['interim']})"
    return f"would have made {fig}{pred}{tail}"


def _unplaced_line(tracks: list[dict]) -> str:
    words = _unplaced_words(tracks)
    return WORDS["unplaced_line"].format(words=words) if words else ""


def _data_status(bid: str) -> dict | None:
    row = db.q1("SELECT reported, reported_at FROM data_status WHERE business_id=?", (bid,))
    rep = db.jload(row.get("reported"), {}) if row else {}
    if not isinstance(rep, dict) or not rep:
        return None

    def txt(v: Any, most: int) -> str | None:
        if not isinstance(v, str) or not v.strip():
            return None
        v = vault.redact(" ".join(v.split()))
        return v if len(v) <= most else v[:most - 1] + "…"
    issues = rep.get("issues") if isinstance(rep.get("issues"), list) else []
    srcs = [s for s in rep.get("sources") or [] if isinstance(s, dict)] if isinstance(rep.get("sources"), list) else []
    return {"phase": txt(rep.get("phase"), 40), "summary": txt(rep.get("summary"), DATA_SUMMARY_MAX),
            "issues": [t for t in (txt(i, 240) for i in issues[:6]) if t],
            "simulated_sources": [t for t in (txt(s.get("name"), 120) for s in srcs if s.get("kind") == "simulated")
                                  if t][:6],
            "reported_at": _iso(_num(row.get("reported_at")))}


def inputs(b: dict, *, now: float | None = None, request: dict | None = None) -> dict:
    from . import fit_window
    from . import shadow as _shadow
    now = now or time.time()
    b = db.business(b["id"]) or b
    bid = b["id"]
    peers = [x for x in db.businesses() if x["market_id"] == b["market_id"] and x["id"] != bid]
    L = layers([b, *peers], now)
    x = L[bid]
    p34 = x["p34"]
    bk = books(L)
    mine = next(m for m in bk.values() if bid in m)
    try:
        fit_data = fit_window.short(db.jload(b.get("fit_data")) if b.get("fit_data") else None)
    except Exception:
        fit_data = "a custom amount"
    params = b.get("params") or {}
    sched = _schedule(b, x["g"]["t0"], now) or {}
    trades = db.q("SELECT id, status, capital, expected_profit, realized_pnl, created_at, committed_at, CASE WHEN "
                  "json_valid(meta) THEN json_extract(meta, '$.size.full') END size_full, CASE WHEN json_valid(meta) THEN "
                  "json_extract(meta, '$.expected_estimated') END est, CASE WHEN json_valid(lines) THEN "
                  "json_array_length(lines) END n_lines FROM trades WHERE business_id=? ORDER BY id DESC LIMIT 20", (bid,))
    portfolios = []
    for t in trades:
        cost, profit, fees = trade_line(t)
        placed = _shadow.trade_placed(t)
        row = {"id": t["id"], "status": t["status"], "capital": _num(t["capital"]), "cost": cost, "profit": profit,
               "fees_known": fees, "lines": t["n_lines"], "created_at": _iso(t["created_at"]), "placed": placed,
               "realized": _num(t["realized_pnl"])}
        if placed:
            row.update(cost=_num(t["capital"]), profit=_num(t["expected_profit"]), fees_known=False,
                       profit_estimated=bool(t["est"]))
            if _jobj(t["size_full"]):
                row.update(full_cost=cost, full_profit=profit, full_fees_known=fees)
        portfolios.append(row)
    closed, rvp = _realized_record(bid)
    shadow = None
    try:
        shadow = _shadow.summary(bid)
    except Exception:
        shadow = None
    so_far = _so_far(bid)
    rep = x["report"]
    previous = None
    if rep:
        d = rep["doc"]
        cap = d.get("capacity") if isinstance(d.get("capacity"), dict) else None
        previous = {"at": _iso(rep["reported_at"]), "summary": d.get("summary"), "basis": d.get("basis"),
                    "confidence": d.get("confidence"),
                    "primitives": {**{k: d.get(k) for k in ("menus_per_day", "selection_rate", "profit_per_portfolio",
                                                            "capital_per_portfolio", "horizon_hours")},
                                   "capacity": {"capital": _num(cap.get("capital")), "why": cap.get("why")}
                                   if cap else None},
                    "figures": _compact_figs(x["robot_figs"]), "warnings": rep["warnings"]}
    comments = [{"at": _iso(r["reported_at"]), "by": caller.third_person(r["requested_by"] or None), "text": r["steer"]}
                for r in db.q("SELECT reported_at, requested_by, steer FROM projection_reports WHERE business_id=? AND "
                              "steer!='' ORDER BY id DESC LIMIT 3", (bid,))]
    cs = x["costs"]
    pack: dict[str, Any] = {
        "now": _iso(now), "window_days": WINDOW_D, "span_days": round(p34["days"], 1),
        "business": {"id": bid, "name": b["name"], "market_id": b["market_id"], "market": _market_name(b["market_id"]),
                     "book": x["book"], "stage": b["stage"], "status": b["status"],
                     "data": "ON" if flags.data_on(b) else "OFF", "run": "ON" if flags.run_on(b) else "OFF",
                     "fit_data": fit_data, "portfolio_budget": _num(b.get("portfolio_budget")),
                     "sponsored": p34["sponsored"],
                     "params": {k: params.get(k, "") for k in ("horizon", "decision_cadence", "t_unit", "unit_fee",
                                                               "sales_commission", "holding_cost", "writeoff",
                                                               "budget_per_cycle", "currency")}},
        "schedule": {"scheduled_per_day": sched.get("per_day"), "scheduled_window": sched.get("window"),
                     "completion": p34["completion"], "menus_measured": round(p34["measured"], 3),
                     "fit_cap": sched.get("cap")},
        "p34": {"state": p34["state"], "words": p34["words"], "primitives": p34["prim"],
                "figures": _compact_figs(x["p34_figs"]), "horizon": p34["horizon"],
                "served_zero_gated": p34["served_zero_gated"], "picked_zero": p34["picked_zero"], "facts": p34["facts"]},
        "fitted_menus": [{"fit": f["fit_id"], "at": _iso(f["submitted_at"]), "ended": _iso(f["ended_at"]),
                          "selected": f["n_sel"], "predicted": f["pred"], "gated": bool(f["gated"]),
                          "sweep": db.jload(f["sweep"], None), "applied": f["applied"], "model": f["model"],
                          "fit_data": _win_words(f["win"] or "")} for f in p34["fitted_menus"][-30:]],
        "portfolios": portfolios,
        "realized": {"closed": int(closed or 0), "realized_vs_predicted": rvp},
        "unplaced_tracked": shadow,
        "unplaced_so_far": {
            "note": WORDS["so_far_note"], "sum": _unplaced_words(so_far) or None, "total": _so_far_total(so_far),
            "portfolios": [{**{k: t[k] for k in ("portfolio", "variant", "status", "final", "value", "low", "high",
                                                 "predicted", "predicted_portfolio", "predicted_by", "practice_fit",
                                                 "capital", "coverage")},
                            "ended": _iso(t["ended_at"]), "knowable_at": _iso(t["knowable_at"])}
                           for t in sorted(so_far, key=lambda t: not t["figure"])][:SO_FAR_MAX],
            "tracked": len(so_far)} if so_far else None,
        "data_status": _data_status(bid),
        "siblings": [{"id": o["id"], "name": o["name"], "book": L[o["id"]]["book"], "same_book": o["id"] in mine,
                      "stage": o["stage"], "status": o["status"], "excluded": bool(L[o["id"]]["st"]["excluded"])}
                     for o in peers],
        "previous": previous, "member_comments": comments,
        "costs": {"robots_window": cs["robots_window"], "fits_billed": cs["fits_billed"],
                  "fits_sponsored_metered": cs["fits_sponsored_metered"], "fits_no_price": cs["fits_no_price"],
                  "month": round(cs["month"], 2), "fee_pct": x["fee_pct"], "words": cs["words"]},
        "request": request or {},
    }
    while len(json.dumps(pack, default=str)) > PACK_MAX:
        if pack["fitted_menus"]:
            pack["fitted_menus"].pop(0)
        elif pack["portfolios"]:
            pack["portfolios"].pop()
        elif pack["unplaced_so_far"] and pack["unplaced_so_far"]["portfolios"]:
            pack["unplaced_so_far"]["portfolios"].pop()
        else:
            break
    body = {k: v for k, v in pack.items() if k not in ("now", "request")}
    pack["sig"] = hashlib.sha1(json.dumps(body, sort_keys=True, default=str).encode()).hexdigest()[:8]
    return pack


def pack_text(pack: dict, *, last_error: str | None = None) -> str:
    """The inputs in the run's prompt, in words (≤ PACK_TEXT_MAX characters); `hcb projection inputs` has them all."""
    p, prim = pack["p34"], pack["p34"]["primitives"] or {}
    fig = (p.get("figures") or {})
    lines = [f"The app's own figures for this business (P34 as predicted, over the last {pack['span_days']:g} days; "
             f"inputs {pack.get('sig', '')}):"]
    if p["state"] in ("no_fit", "no_pick", "not_started"):
        lines.append(f"- {p['words']}")
    sch = pack["schedule"]
    lines.append(f"- menus a day: {_g(prim.get('menus_per_day'))} (scheduled {_g(sch.get('scheduled_per_day'))} a day, "
                 f"measured {_g(sch.get('menus_measured'))})")
    sr = prim.get("selection_rate")
    lines.append(f"- selection rate: {pct(sr) if _ok(sr) else '—'} — {p['served_zero_gated']} menus came back empty from "
                 f"the sponsor allowance (`served_zero_gated`), {p['picked_zero']} where P34 picked nothing")
    pp = prim.get("profit_per_portfolio") or {}
    lines.append(f"- profit per portfolio as P34 predicted: {_money_whole(pp.get('mid'))}"
                 + (f" (at P34's next confidence step {_money_whole(pp.get('low'))})" if _ok(pp.get("low")) else ""))
    cp = (prim.get("capital_per_portfolio") or {}).get("mid")
    lines.append(f"- capital per portfolio: {_money_whole(cp)} (the portfolios' own cost per predicted dollar)" if _ok(cp)
                 else "- capital per portfolio: not known — no portfolio of these picks yet")
    lines.append(f"- holding time: {p['horizon']['words']}")
    c = pack["costs"]
    lines.append(f"- running costs: {money_short(c['month'])} a month — {c['words']}")
    fee = c.get("fee_pct")
    lines.append(f"- P34's fee on realized profit: {fee:g} %" if fee else "- P34's fee on realized profit: not known for "
                 "this account (10–30 % on paid plans)")
    if fig.get("net"):
        lines.append(f"- so the app reads, P34 as predicted: {money_short(fig['net']['mid'])} a month after running "
                     f"costs, {money_short((fig.get('capital') or {}).get('mid'))} tied up at once")
    for f in p["facts"][:4]:
        lines.append(f"- {f}")
    sf = pack.get("unplaced_so_far") or {}
    if sf.get("sum"):
        lines.append("- unplaced portfolios so far (`unplaced_so_far` — evidence, never a realized result): "
                     + sf["sum"])
    ds = pack.get("data_status") or {}
    if ds.get("summary"):
        sim = ds.get("simulated_sources") or []
        more = len(sim) - DATA_SOURCES_SHOWN
        lines.append(f"- the data robot's own status ({ds.get('phase') or '—'}, `data_status`): "
                     + _quote(ds["summary"], DATA_QUOTE_MAX)
                     + (f"; it calls these sources simulated: {', '.join(sim[:DATA_SOURCES_SHOWN])}"
                        + (f" and {more} more" if more > 0 else "") if sim else ""))
    prev = pack.get("previous")
    if prev:
        lines.append(f"Your previous estimate ({prev['at']}): {prev.get('summary') or ''} (basis {prev.get('basis')}, "
                     f"confidence {prev.get('confidence')})")
    if pack["member_comments"]:
        lines.append("Earlier comments on these estimates — still in force unless a newer one says otherwise: "
                     + "; ".join(f"{_quote(m['text'], 200)} ({m['by']}, {(m['at'] or '')[5:10]})"
                                 for m in pack["member_comments"]))
    same = [s["name"] for s in pack["siblings"] if s["same_book"]]
    if same:
        lines.append(f"Businesses of this install that trade the same deals: {', '.join(same)}.")
    err = f"Your last run ended without an accepted report: {last_error[:1000]}" if last_error else ""
    tail = "Run `hcb projection inputs` for every figure."
    text = "\n".join(lines)
    room = PACK_TEXT_MAX - len(tail) - 1 - (len(err) + 1 if err else 0)
    if len(text) > room:
        text = text[:room - 1] + "…"
    return text + ("\n" + err if err else "") + "\n" + tail


def _g(v: Any) -> str:
    return f"{float(v):.3g}" if _ok(v) else "—"


def _fail_words(st: dict) -> str:
    last = (st.get("last_error") or "").split("\n", 1)[0][:300]
    return (f"{FAIL_MAX} estimates in a row ended without a report — the last: {last} Re-evaluate to try again."
            if last else f"{FAIL_MAX} estimates in a row ended without a report. Re-evaluate to try again.")


def _judge(b: dict, st: dict, now: float) -> str | None:
    from . import codex_runner
    bid = b["id"]
    run = _run(st["run_id"])
    waits = False
    if run and run["status"] in ("queued", "running"):
        return None
    if run:
        later = db.q("SELECT id, parent_run, status, thread_id, meta FROM runs WHERE business_id=? AND created_at>=? "
                     "AND role=? ORDER BY created_at", (bid, run["created_at"], ROLE))
        nxt = [r for r in later if r["parent_run"] == run["id"] or _continues(r, run)]
        if nxt:
            _set_state(bid, run_id=nxt[-1]["id"])
            _changed(bid)
            return None
        meta = db.jload(run.get("meta"), {}) or {}
        side = (b.get("meta") or {}).get("upstream_side") or {}
        waits = bool(meta.get("limit_resume")) or any(
            isinstance(e, dict) and e.get("run") == run["id"] and e.get("at") for e in side.values()) or (
            run["status"] == "stopped" and "pause_resumed" not in meta and b.get("status") in ("budget", "resources"))
        if waits and now - float(run.get("ended_at") or run["created_at"]) <= RESUME_WAIT_S:
            return None
    chain = [r["id"] for r in _chain(st["run_id"])] or [st["run_id"]]
    if st.get("run_root") and st["run_root"] not in chain:
        chain.append(st["run_root"])
    reported = db.q1(f"SELECT 1 FROM projection_reports WHERE run_id IN ({_marks(len(chain))})", chain)
    root = _run(st.get("run_root"))
    if not reported and root:
        reported = db.q1("SELECT 1 FROM projection_reports WHERE business_id=? AND run_id IN (SELECT id FROM runs "
                         "WHERE business_id=? AND role=? AND created_at>=?) LIMIT 1",
                         (bid, bid, ROLE, root["created_at"]))
    fields: dict[str, Any] = {"run_judged": 1}
    prov = _provenance(st["run_id"]) or _provenance(st.get("run_root"))
    again = None
    asked = prov.get("trigger") in ("member", "agent")
    if reported:
        outcome = "reported"
    elif run and run["status"] == "stopped" and not waits:
        outcome = "stopped"
    elif run and run["status"] == "interrupted" and (asked or not codex_runner.memory_stopped(run)):
        outcome = "interrupted"
        if asked:
            if not prov.get("requeued"):
                again = prov
        else:
            gap = PERIOD.get(st["cadence"], PERIOD["weekly"]) if newest_report_at(bid) else FIRST_GAP_S
            fields["attempt_at"] = now + INTERRUPTED_RETRY_S - gap
    else:
        outcome = "no_report"
        if not run:
            why = "the run is gone"
        elif run["status"] not in ("done", "failed") and not codex_runner.memory_stopped(run):
            why = "never resumed"
        else:
            why = run.get("summary") or run.get("signal_reason") or run.get("error") or "it said nothing"
        reason = vault.redact(str(why))
        words = ("the robot ended without a report: " + reason)[:1500]
        fields.update(last_error=words, last_error_at=now)
        if b.get("status") == "archived":
            fields["last_error"] = "archived while estimating"
        else:
            fields["failures"] = int(st["failures"] or 0) + 1
            if fields["failures"] >= FAIL_MAX:
                fields["held"] = _fail_words({"last_error": words})
        events.emit("supervisor", f"the projection estimate ended without a report — {reason[:265]}",
                    business_id=bid, run_id=st["run_id"])
    fields["outcome"] = outcome
    _set_state(bid, **fields)
    if again:
        try:
            ask(b, trigger=again["trigger"], by=again.get("requested_by") or None, steer=again.get("steer") or None,
                now=now, _turn=True, requeued=True, at_work=bool(meta.get("app_stop")))
        except Refused as e:
            events.emit("supervisor", f"the estimate {_who_words(again.get('requested_by'))} asked for "
                                      f"{codex_runner.cut_words(run)} and is not asked again: {e.words}",
                        business_id=bid)
    _changed(bid)
    return outcome


def _due_core(b: dict, st: dict, now: float, *, busy: bool | None = None) -> str | None:
    from . import orchestrator
    if st["cadence"] not in PERIOD or st["excluded"] or int(st["failures"] or 0) >= FAIL_MAX:
        return None
    if not flags.data_on(b) or b.get("status") in ("budget", "resources", "archived"):
        return None
    if not db.q1("SELECT 1 FROM projection_fit_facts WHERE business_id=? AND status='done' AND engine='p34' AND mock=0 "
                 "LIMIT 1", (b["id"],)):
        return None
    if busy is None:
        busy = bool(_active_any(now)) or bool(db.q1("SELECT 1 FROM projection_state WHERE pending_trigger!='' LIMIT 1"))
    if busy:
        return None
    if uncounted(b["id"], now):
        return None
    last = newest_report_at(b["id"])
    if last is None:
        trig = "first" if now - float(st["attempt_at"] or 0) >= FIRST_GAP_S else None
    elif not something_new(b["id"], last):
        trig = None
    else:
        trig = "schedule" if now - max(last, float(st["attempt_at"] or 0)) >= PERIOD[st["cadence"]] else None
    if trig and orchestrator.main_active(b["id"]):
        return None
    return trig


def due(b: dict, st: dict | None = None, now: float | None = None) -> str | None:
    """The trigger of a scheduled estimate due now, the gate included: a refusal is stored as `held` (its words say why the estimate waits) and cleared when it passes."""
    now = now or time.time()
    st = st or state(b["id"])
    trig = _due_core(b, st, now)
    if not trig:
        return None
    why = gate(b, scheduled=True)
    if why:
        what = "first" if trig == "first" else st["cadence"]
        if _set_state(b["id"], held=f"The {what} estimate waits: {why}"):
            _changed(b["id"])
        return None
    if st["held"] and int(st["failures"] or 0) < FAIL_MAX and _set_state(b["id"], held=""):
        _changed(b["id"])
    return trig


def _stop_stale(b: dict, st: dict, now: float) -> None:
    from . import codex_runner
    if st["run_judged"] or not st["run_id"]:
        return
    run = _run(st["run_id"])
    if not run or run["status"] != "queued" or _prov_of(run).get("trigger") not in APP_TRIGGERS:
        return
    why, keep = gate(b, scheduled=True), True
    if not why and now - float(run["created_at"]) > QUEUED_MAX_S:
        why, keep = "it waited over 12 hours for a free robot slot", False
    elif not why and (st["excluded"] or not flags.data_on(b) or st["cadence"] == "off"):
        why, keep = ("the business was left out of the projections" if st["excluded"] else
                     "DATA is off" if not flags.data_on(b) else "its projection cadence is off"), False
    if why and codex_runner.stop_if_active(run["id"], f"projection estimate not started: {why}"):
        _set_state(b["id"], outcome="stopped", run_judged=1, **({} if keep else {"attempt_at": None}))
        events.emit("supervisor", f"the queued projection estimate was stopped: {why}", business_id=b["id"],
                    run_id=run["id"])
        _changed(b["id"])


def _refollow(b: dict, st: dict, now: float) -> None:
    if not st["run_judged"] or st["outcome"] != "stopped" or not st["run_id"]:
        return
    run = _run(st["run_id"])
    if not run:
        return
    nxt = [r for r in _active(b["id"], now) if float(r["created_at"]) >= float(run["created_at"]) and _continues(r, run)]
    if nxt:
        _set_state(b["id"], run_id=nxt[-1]["id"], run_judged=0, outcome="")
        _changed(b["id"])


_errors: dict[str, float] = {}


def _guarded(key: str, bid: str | None, fn, *a) -> Any:
    try:
        return fn(*a)
    except Exception as e:
        if time.time() - _errors.get(key, 0) > 600:
            _errors[key] = time.time()
            events.emit("error", f"projections ({key}) failed: {type(e).__name__}: {str(e)[:300]}", business_id=bid)
        return None


def run_pass(now: float | None = None) -> dict:
    now = now or time.time()
    out: dict[str, Any] = {"facts": 0, "queued": None, "served": None}
    for t in TABLES:
        _guarded("prune", None, db.x, f"DELETE FROM {t} WHERE NOT EXISTS (SELECT 1 FROM businesses WHERE "
                                      f"businesses.id = {t}.business_id)")
    out["facts"] = _guarded("facts", None, fill_facts, now) or 0
    out["prices"] = _guarded("prices", None, fill_prices, now) or 0
    for st in _states().values():
        if not st["run_judged"] and st["run_id"]:
            b = db.business(st["business_id"])
            if b:
                _guarded(f"judge:{b['id']}", b["id"], _judge, b, st, now)
    live = db.businesses()
    for b in live:
        _guarded(f"refollow:{b['id']}", b["id"], _refollow, b, state(b["id"]), now)
        _guarded(f"stale:{b['id']}", b["id"], _stop_stale, b, state(b["id"]), now)
    if not _active_any(now):
        for p in db.q("SELECT business_id, pending_trigger, pending_by, pending_steer FROM projection_state "
                      "WHERE pending_trigger!='' ORDER BY pending_at"):
            b = db.business(p["business_id"])
            try:
                if not b:
                    raise Refused("the business is gone")
                r = ask(b, trigger=p["pending_trigger"], by=p["pending_by"] or None, steer=p["pending_steer"] or None,
                        now=now, _turn=True)
                if r.get("run_id"):
                    out["served"] = r["run_id"]
                    break
            except Refused as e:
                _set_state(p["business_id"], pending_trigger="", pending_by="", pending_steer="", pending_at=None,
                           last_error=e.words, last_error_at=now)
                events.emit("supervisor", f"the estimate {_who_words(p['pending_by'])} asked for was not started: "
                                          f"{e.words}", business_id=p["business_id"])
                _changed(p["business_id"])
            except Exception as e:
                _guarded(f"serve:{p['business_id']}", p["business_id"], _raise, e)
        if not out["served"] and not db.q1("SELECT 1 FROM projection_state WHERE pending_trigger!='' LIMIT 1"):
            sts = _states()
            due_now = []
            for b in live:
                st = sts.get(b["id"]) or {**STATE_DEFAULT, "business_id": b["id"]}
                trig = _guarded(f"due:{b['id']}", b["id"], _due_scheduled, b, st, now)
                if trig:
                    due_now.append((newest_report_at(b["id"]) is not None, newest_report_at(b["id"]) or 0,
                                    b["created_at"], b, trig))
            for _new, _at, _c, b, trig in sorted(due_now, key=lambda d: d[:3]):
                try:
                    out["queued"] = ask(b, trigger=trig, now=now)["run_id"]
                    break
                except Refused:
                    continue
    _guarded("signal", None, _emit_moves, now)
    return out


def _raise(e: Exception) -> None:
    raise e


def _due_scheduled(b: dict, st: dict, now: float) -> str | None:
    trig = _due_core(b, st, now, busy=False)
    if not trig:
        if st["held"] and int(st["failures"] or 0) < FAIL_MAX and _set_state(b["id"], held=""):
            _changed(b["id"])
        return None
    return due(b, st, now)


_bg = {"running": False, "last": 0.0}
_bg_lock = threading.Lock()


def tick(now: float | None = None) -> None:
    """From ops.tick: the pass in the background at most every TICK_S (HCB_PROJECTIONS=off: never — the tests)."""
    from . import ops
    if os.environ.get("HCB_PROJECTIONS", "on") == "off" or not ops.work_allowed():
        return
    now = now or time.time()
    with _bg_lock:
        if _bg["running"] or now - _bg["last"] < TICK_S:
            return
        _bg.update(running=True, last=now)
    threading.Thread(target=_pass_guarded, daemon=True, name="projections-pass").start()


def _pass_guarded() -> None:
    try:
        run_pass()
    except Exception as e:
        _guarded("pass", None, _raise, e)
    finally:
        _bg["running"] = False


_LAST: dict[str, Any] = {"global": None, "biz": {}}


def _sig_parts() -> tuple[str, dict[str, str]]:
    per: dict[str, list] = {}

    def put(bid: str | None, *v: Any) -> None:
        per.setdefault(bid or "", []).append(v)

    for r in db.q("SELECT business_id, COUNT(*) n, MAX(computed_at) m FROM projection_fit_facts GROUP BY 1"):
        put(r["business_id"], "f", r["n"], r["m"])
    for r in db.q("SELECT business_id, status, COUNT(*) n, MAX(id) m FROM trades GROUP BY 1, 2"):
        put(r["business_id"], "t", r["status"], r["n"], r["m"])
    for r in db.q("SELECT business_id, MAX(id) m FROM projection_reports GROUP BY 1"):
        put(r["business_id"], "r", r["m"])
    for r in db.q("SELECT business_id, updated_at, run_id, run_judged FROM projection_state"):
        put(r["business_id"], "s", r["updated_at"])
        if not r["run_judged"] and r["run_id"]:
            put(r["business_id"], "run", r["run_id"], (_run(r["run_id"]) or {}).get("status"))
    for r in db.q("SELECT business_id, MAX(id) m FROM schedule_versions GROUP BY 1"):
        put(r["business_id"], "v", r["m"])
    if _has_table("shadow_tracks"):
        for r in db.q("SELECT business_id, COUNT(*) n, MAX(changed_at) c, MAX(CASE WHEN json_valid(detail) THEN "
                      "json_extract(detail, '$.shown_at') END) s FROM shadow_tracks GROUP BY 1"):
            put(r["business_id"], "u", r["n"], r["c"], r["s"])
    cols = {c[1] for c in db.connect().execute("PRAGMA table_info(businesses)").fetchall()}
    extra = ", portfolio_budget" if "portfolio_budget" in cols else ""
    for r in db.q(f"SELECT id, status, started, market_id, family_id, name, created_at, params, cadence{extra} "
                  f"FROM businesses"):
        put(r["id"], "b", *[r[k] for k in r if k != "id"])
    glob = [account.llm_provider(), SPONSORED_FITS_BILLED]
    out = {bid: hashlib.sha1(json.dumps(v, default=str).encode()).hexdigest()[:16] for bid, v in per.items() if bid}
    g = hashlib.sha1(json.dumps([sorted(out.items()), per.get(""), glob], default=str).encode()).hexdigest()[:16]
    return g, out


def signature(now: float | None = None, bid: str | None = None) -> str:
    now = now or time.time()
    g, per = _sig_parts()
    return hashlib.sha1(f"{g}:{per.get(bid, '') if bid else ''}:{int(now // 600)}".encode()).hexdigest()[:16]


def _emit_moves(now: float) -> None:
    g, per = _sig_parts()
    first = _LAST["global"] is None
    if g != _LAST["global"]:
        _VIEW.clear()
        events.state(None, "projections")
    if not first:
        for bid, s in per.items():
            if _LAST["biz"].get(bid) != s:
                _BIZ.pop(bid, None)
                events.state(bid, "projections")
    _LAST.update(**{"global": g, "biz": per})


def _stated_totals(summary: str) -> list[tuple[str, float, str]]:
    """(the words, the amount, its period: month | year | capital) of every total a summary states."""
    out = []
    for m in TOTAL_RE.finditer(summary or ""):
        try:
            v = float(m.group(1).replace(",", "").rstrip("."))
        except ValueError:
            continue
        v *= {"k": 1e3, "K": 1e3, "M": 1e6}.get(m.group(2), 1)
        word = m.group(4)
        period = "month" if "mo" in word else "year" if ("year" in word or "yr" in word) else "capital"
        out.append((m.group(0).strip(), v, period))
    return out


def cross_check(doc: dict, robot_figs: dict | None, x: dict, *, realized: bool) -> tuple[list[str], str | None]:
    warns: list[str] = []
    flag = None
    p34, pf = x["p34"], x["p34_figs"]
    if robot_figs and pf and _ok(pf["mid"]["gross"]) and pf["mid"]["gross"] > 0 and _ok(robot_figs["high"]["gross"]) \
            and robot_figs["high"]["gross"] > 2 * pf["mid"]["gross"]:
        warns.append(f"higher than P34's own predictions (×{robot_figs['high']['gross'] / pf['mid']['gross']:.1f}) — say "
                     "why in the assumptions or lower it")
        flag = ("The robot's high estimate is more than twice what P34 itself predicts — read its assumptions before "
                "you rely on it.")
    mpd = _num(doc.get("menus_per_day"))
    runs = max(p34["measured"] or 0, p34["scheduled_per_day"] or 0)
    if mpd is not None and runs > 0 and mpd > 1.5 * runs:
        warns.append(f"more menus a day than this business runs ({p34['measured']:.2g} measured, "
                     f"{_g(p34['scheduled_per_day'])} scheduled)")
    rc = _num((doc.get("capital_per_portfolio") or {}).get("mid")) if isinstance(doc.get("capital_per_portfolio"), dict) \
        else None
    pc = _num(((p34["prim"] or {}).get("capital_per_portfolio") or {}).get("mid"))
    if rc is not None and pc and doc.get("capital_basis") == "full" and rc < 0.5 * pc:
        warns.append("about half the capital of the portfolios P34's picks made")
    if doc.get("basis") == "predicted" and realized:
        warns.append("realized results exist — consider basis realized")
    rh = _num(doc.get("horizon_hours"))
    ph, _w, src = horizon(x["b"], None, layer="p34", prefix=p34["prefix"], per_day=p34["scheduled_per_day"])
    if rh and ph and src == "description" and abs(rh - ph) / ph > 0.5:
        warns.append(f"your holding time ({rh:g} h) differs from the description's ({ph:g} h, "
                     f"{_quote((x['b'].get('params') or {}).get('horizon') or '', 24)})")
    for words, amount, period in _stated_totals(str(doc.get("summary") or "")):
        mid, what = None, ""
        if robot_figs:
            m_ = robot_figs["mid"]
            cands = {"month": [(m_["net"], "a month after costs"), (m_["gross"], "a month before running costs")],
                     "year": [(m_["year"], "a year after costs"), (_mul(m_["gross"], 12), "a year before running costs")],
                     "capital": [(m_["capital"], "of capital")]}[period]
            cands = [c for c in cands if _ok(c[0])]
            if cands:
                mid, what = min(cands, key=lambda c: abs(c[0] - amount))
        text = f"the summary states a total ({words}) — leave totals to the app"
        if mid is not None:
            text += f" (its mid is {money_short(mid)} {what})"
            off = (amount - mid) / abs(mid) if mid else None
            if off is not None and abs(off) > TOTAL_OFF:
                text += (f" — it is {abs(off) * 100:.0f} % {'above' if off > 0 else 'below'} the app's mid: the summary "
                         "and the tiles would disagree")
        warns.append(text)
    return warns, flag


def _mul(v: Any, k: float) -> float | None:
    return float(v) * k if _ok(v) else None


def _strings(doc: Any, path: str = "") -> list[tuple[str, str]]:
    """(path, text) of every string in a report — `caveats[2]`, `trend.why`."""
    if isinstance(doc, str):
        return [(path, doc)]
    if isinstance(doc, dict):
        return [s for k, v in doc.items() for s in _strings(v, f"{path}.{k}" if path else str(k))]
    if isinstance(doc, list):
        return [s for i, v in enumerate(doc) for s in _strings(v, f"{path}[{i}]")]
    return []


def schema_rules() -> list[str]:
    return [
        "summary (1–300 characters): what drives the estimate and how far to trust it — NO monthly, yearly or capital "
        "totals (the app computes them the same way for every market)",
        "market_label (1–60), basis: predicted | shadow | realized | market | none, confidence: low | medium | high, "
        "confidence_why (1–240), trend {direction: up | flat | down | unknown, why 1–240}, assumptions and caveats "
        "(1–8 texts of 1–240 each) are always required",
        "unless basis is none: horizon_hours (0 < h ≤ 8760, purchase to the outcome being closed), menus_per_day "
        "(0–1440), selection_rate {low, mid, high} in [0, 1], profit_per_portfolio {low, mid, high} AFTER the "
        "market's fees, commissions, holding and write-off and BEFORE P34's own fee on realized profit (|x| ≤ 1e9, a "
        "loss may be negative), capital_per_portfolio {mid; low, high optional} INCLUDING fees paid at purchase "
        "(0 < x ≤ 1e10), capital_basis: full | budget, fees {included: true|false, words 1–200}",
        "low ≤ mid ≤ high in every range; high = P34 as predicted, low = what survives if P34 is too optimistic, mid = "
        "your best view",
        "optional: capacity {capital (> 0, or null), why 1–240} — the most capital the market absorbs at once; "
        "realization {factor −5…5 or null, coverage ≤ 160, source none | shadow | realized}; sources (≤ 8 texts "
        "≤ 160); same_deals_as (≤ 10 ids of ≤ 40 characters: businesses on THIS market that trade the same deals); "
        "inputs_sig (≤ 40)",
        "trend, fees, capacity and realization take only the keys named here (an unknown key is refused)",
        "basis realized needs a placed portfolio with a realized result; basis shadow needs a tracked unplaced "
        "portfolio with a final figure (an interim one is evidence to weigh, not a basis); capital_basis budget needs "
        "the member's portfolio budget",
        "real numbers only (no NaN, infinity, true/false or quoted numbers); the whole report ≤ 32 KB; never a "
        "credential",
    ]


def _has_realized(bid: str) -> bool:
    """A placed portfolio of this business has a realized result (its own, or its positions')."""
    return _realized_record(bid)[0] > 0


def _realized_record(bid: str) -> tuple[int, float | None]:
    from . import contract, position_accounting
    canonical = position_accounting.snapshot()
    position_results: dict[int, list[float]] = {}
    for p in position_accounting.for_business(bid, canonical):
        value = _num(p.get("realized_pnl"))
        if p["business_id"] == bid and p.get("trade_id") is not None and value is not None:
            position_results.setdefault(p["trade_id"], []).append(value)
    n, real, exp = 0, 0.0, 0.0
    trades = db.q(f"SELECT t.id, t.status, t.expected_profit, t.realized_pnl FROM trades t WHERE "
                  f"t.business_id=? AND t.status IN ({_marks(len(contract.PLACED))})", (bid, *contract.PLACED))
    duplicates = position_accounting.duplicate_trade_ids(canonical)
    trades = [t for t in trades if t["id"] not in duplicates]
    reconciled = position_accounting.settled_results(
        [t for t in trades if t["status"] in contract.CLOSED_PORTFOLIOS], canonical)
    for t in trades:
        values = position_results.get(t["id"])
        r = _num(reconciled[t["id"]] if t["id"] in reconciled else
                 t["realized_pnl"] if t["realized_pnl"] is not None else (sum(values) if values else None))
        if r is None:
            continue
        n += 1
        e = _num(t["expected_profit"])
        if t["status"] in contract.CLOSED_PORTFOLIOS and e is not None:
            real, exp = real + r, exp + e
    return n, (round(real / exp, 2) if exp > 0 else None)


def _used_shadow(doc: dict | None) -> bool:
    """A report that used what unplaced portfolios would have made: its basis, or its realization factor's source."""
    d = doc or {}
    rz = d.get("realization")
    return d.get("basis") == "shadow" or (isinstance(rz, dict) and rz.get("source") == "shadow")


def _shadow_checked(L: dict[str, dict], reps: dict[str, str | None]) -> int:
    n = 0
    for rep in reps.values():
        if not rep or not L[rep]["included"] or not _used_shadow(L[rep]["doc"]):
            continue
        try:
            from . import shadow as _shadow
            n += int((_shadow.summary(rep) or {}).get("tracks_known") or 0)
        except Exception:
            continue
    return n


BASIS_ORDER = ("predicted", "market", "shadow", "realized")


def _basis_line(L: dict[str, dict], reps: dict[str, str | None], n_shadow: int, n_placed: int, n_real: int) -> str:
    bases = sorted({b for r in reps.values() if r and L[r]["included"]
                    for b in [(L[r]["doc"] or {}).get("basis")] if b in BASIS_ORDER}, key=BASIS_ORDER.index)
    if set(bases) <= {"predicted"} and not n_placed and not n_shadow:
        return WORDS["basis_home"]
    src = [WORDS["basis_words"][b] for b in bases if b in ("predicted", "market")]
    checked = ""
    if "shadow" in bases:
        src.append(f"what {_plural(n_shadow, 'unplaced portfolio')} would have made" if n_shadow
                   else WORDS["basis_words"]["shadow"])
    elif n_shadow:
        checked = f", checked against what {_plural(n_shadow, 'unplaced portfolio')} would have made"
    if "realized" in bases and not n_real:
        src.append(WORDS["basis_words"]["realized"])
    if n_real:
        real = _real_results(n_real)
        if checked and src:
            return f"Robots' estimates from {_names(src)}{checked} and {real}."
        return f"Robots' estimates from {_names([*src, real])}{checked}."
    return (f"Robots' estimates from {_names(src or [WORDS['basis_words']['predicted']])}{checked} — "
            f"{_placed_words(n_placed, 0)}, so none of it is proven.")


def _shadow_known(bid: str) -> int:
    try:
        from . import shadow as _shadow
        return int((_shadow.summary(bid) or {}).get("known") or 0)
    except Exception:
        return 0


def db_errors(b: dict, doc: dict) -> list[str]:
    errs = []
    if doc.get("basis") == "realized" and not _has_realized(b["id"]):
        errs.append("basis realized: no placed portfolio of this business has a realized result yet — use predicted "
                    "(or shadow when a tracked unplaced portfolio has a final figure)")
    if doc.get("basis") == "shadow" and _shadow_known(b["id"]) <= 0:
        errs.append("basis shadow: no tracked unplaced portfolio of this business has a final figure yet — an interim "
                    "one (`unplaced_so_far`, final: false) is evidence to weigh, not a basis: use predicted")
    if doc.get("capital_basis") == "budget" and not (_num(b.get("portfolio_budget")) or 0) > 0:
        errs.append("capital_basis: budget, but no portfolio budget is set — use full")
    for i, other in enumerate(doc.get("same_deals_as") or []):
        if not isinstance(other, str):
            continue
        if other == b["id"]:
            errs.append(f"same_deals_as[{i}]: {other} is this business")
            continue
        o = db.q1("SELECT id, market_id, status FROM businesses WHERE id=?", (other,))
        if not o or o["status"] == "archived":
            errs.append(f"same_deals_as[{i}]: {other} is not a business of this install (archived ones do not count)")
        elif o["market_id"] != b["market_id"]:
            errs.append(f"same_deals_as[{i}]: {other} is on another market ({o['market_id']}), so it cannot trade the "
                        "same deals")
    return errs


def report(ctx: dict, b: dict, doc: Any, *, now: float | None = None) -> dict:
    from .agent_api import Bad, _emit, _run_row
    now = now or time.time()
    bid = b["id"]
    run = _run_row(ctx, b)
    if not run or run["role"] != ROLE:
        raise Bad(WORDS["only_projection"])
    errors = schemas.validate_projection(doc)
    values = secretscan.own_values()
    if isinstance(doc, dict):
        errors += db_errors(b, doc)
        for path, text in _strings(doc):
            hits = secretscan.find(text, values=values)
            if hits:
                errors.append(secretscan.words(hits[0], path) + " — never put a credential in a report")
    if errors:
        _set_state(bid, last_error="\n".join(errors)[:1500], last_error_at=now)
        _emit(ctx, "error", "projection report rejected:\n" + "\n".join(errors[:20]))
        _changed(bid)
        raise Bad(schemas.cap_errors(errors))
    peers = [o for o in db.businesses() if o["market_id"] == b["market_id"] and o["id"] != bid]
    L = layers([b, *peers], now)
    x = L[bid]
    rprim = robot_prim(doc)
    if rprim:
        rprim["horizon_hours"] = horizon(b, doc, layer="robot")[0]
    figs = figures(rprim, x["costs"], fee_pct=x["fee_pct"]) if rprim else None
    warns, flag = cross_check(doc, figs if _has(figs) else None, x, realized=_has_realized(bid))
    prov, root_id = _origin(_run(run["id"]) or {**run, "business_id": bid, "created_at": now})
    baseline = {"state": x["p34"]["state"], "primitives": x["p34"]["prim"], "figures": _compact_figs(x["p34_figs"]),
                "flag": flag}
    cs = {k: x["costs"][k] for k in ("robots_window", "fits_billed", "fits_sponsored_metered", "fits_no_price",
                                     "month", "days")}
    db.x("INSERT INTO projection_reports(business_id, run_id, reported_at, doc, trigger, requested_by, steer, inputs_sig, "
         "baseline, costs, warnings) VALUES(?,?,?,?,?,?,?,?,?,?,?) ON CONFLICT(run_id) DO UPDATE SET doc=excluded.doc, "
         "reported_at=excluded.reported_at, warnings=excluded.warnings, baseline=excluded.baseline, costs=excluded.costs",
         (bid, run["id"], now, json.dumps(doc), prov.get("trigger") or "", prov.get("requested_by") or "",
          prov.get("steer") or "", str(prov.get("inputs_sig") or doc.get("inputs_sig") or ""), json.dumps(baseline),
          json.dumps(cs), json.dumps(warns)))
    db.x("DELETE FROM projection_reports WHERE business_id=? AND id NOT IN (SELECT id FROM projection_reports WHERE "
         "business_id=? ORDER BY id DESC LIMIT ?)", (bid, bid, REPORTS_KEPT))
    st = state(bid)
    fields: dict[str, Any] = {"failures": 0, "outcome": "reported", "last_error": None, "held": ""}
    if st["run_id"] != run["id"] and run["id"] not in [r["id"] for r in _chain(st["run_id"])]:
        fields.update(run_id=run["id"], run_root=root_id or run["id"], run_judged=1)
    _set_state(bid, **fields)
    out_figs = {k: {s: (figs[s][key] if figs else None) for s in SCEN} for k, key in
                (("net_month", "net"), ("gross_month", "gross"), ("capital", "capital"), ("yield_year", "yield"),
                 ("return_per_portfolio", "ret"))}
    if figs:
        lo, mid, hi = (figs[s]["net"] for s in SCEN)
        line = (f"projection estimate: {money_short(lo)} … {money_short(hi)} a month after running costs (mid "
                f"{money_short(mid)}), capital {money_short(figs['mid']['capital'])} — basis {doc['basis']}")
    else:
        line = f"projection estimate: no figures — basis {doc['basis']}: {doc['summary'][:200]}"
    _emit(ctx, "tool", secretscan.mask(line, values=values))
    _changed(bid)
    return {"ok": True, "accepted": True, "figures": out_figs, "costs_month": round(x["costs"]["month"], 2),
            "warnings": warns}


PROJECTION_COMMANDS = frozenset((
    "projection_inputs", "projection_schema", "projection_report", "whoami", "context", "progress", "note", "notes",
    "done", "blocked", "trade_list", "position_list", "menu_show", "menu_list", "data_versions", "schedule_show",
    "collector_list", "monitor_list", "checklist_list", "memory_show", "skill_list", "status_schema", "p34_status",
    "p34_result", "p34_models", "web_search", "web_fetch", "ram_status", "ram_acquire", "ram_attach", "ram_release",
    "ram_cancel"))


def command_refusal(cmd: str, body: Any, ctx: dict) -> str | None:
    if cmd in PROJECTION_COMMANDS or not ctx.get("run_id"):
        return None
    r = db.q1("SELECT role FROM runs WHERE id=?", (ctx["run_id"],))
    if r and r["role"] == ROLE:
        return WORDS["refused"].format(cmd=cmd.replace("_", " "))
    return None


def register_agent_commands() -> None:
    """The robots' `hcb projection inputs | schema | report` (app.py calls it once, after every module is imported)."""
    from .agent_api import _b, handler

    @handler("projection_inputs")
    def projection_inputs(ctx, body):
        b = _b(ctx)
        return {"ok": True, **inputs(b)}

    @handler("projection_schema")
    def projection_schema(ctx, body):
        return {"ok": True, "example": schemas.PROJECTION_EXAMPLE, "rules": schema_rules()}

    @handler("projection_report")
    def projection_report(ctx, body):
        b = _b(ctx)
        return report(ctx, b, (body or {}).get("doc"))


_VIEW: dict[str, Any] = {}
_BIZ: dict[str, tuple[str, dict]] = {}
PLACED = ("committed", "open", "cancel_requested", "settled", "closed")


def _who_did(by: str, at: float | None) -> str:
    who = by or caller.MEMBER
    return f"{who}, {_day_words(at)}" if at else who


def _sum(vals: list[Any]) -> float | None:
    return None if not vals or any(not _ok(v) for v in vals) else float(sum(vals))


def _totals(L: dict, bk: dict, reps: dict, sel: list[str], layer: str) -> dict:
    key = "robot_figs" if layer == "robot" else "p34_figs"
    counted = [book for book in sel if reps.get(book)]
    out: dict[str, Any] = {"books": counted, "gross": {}, "capital": {}, "net": {}}
    costs = sum(L[m]["costs"]["month"] for book in counted for m in bk[book] if L[m]["included"])
    robots = sum(L[m]["costs"]["robots_month"] for book in counted for m in bk[book] if L[m]["included"])
    fits = sum(L[m]["costs"]["fits_month"] for book in counted for m in bk[book] if L[m]["included"])
    for s in SCEN:
        g = _sum([L[reps[book]][key][s]["gross"] for book in counted])
        out["gross"][s] = g
        out["capital"][s] = _sum([L[reps[book]][key][s]["capital"] for book in counted])
        out["net"][s] = g - costs if g is not None else None
    out.update(costs=costs, robots=robots, fits=fits)
    cm = out["capital"]["mid"]
    out["yield"] = 12 * out["net"]["mid"] / cm if cm and out["net"]["mid"] is not None else None
    out["yields"] = {s: (12 * out["net"][s] / out["capital"][s] if out["capital"][s] and out["net"][s] is not None
                         else None) for s in SCEN}
    return out


def _capital_why(L: dict, reps: dict, counted: list[str], layer: str) -> tuple[str, float, int]:
    key = "robot_figs" if layer == "robot" else "p34_figs"
    no_pf, no_h = [], []
    known, n = 0.0, 0
    for book in counted:
        x = L[reps[book]]
        f = x[key] or {}
        cap = (f.get("mid") or {}).get("capital")
        if _ok(cap):
            known, n = known + float(cap), n + 1
            continue
        missing = f.get("missing") or []
        if "the capital per portfolio" in missing:
            no_pf.append(x["b"]["name"])
        if "the holding time" in missing or "the capital per portfolio" not in missing:
            no_h.append(x["b"]["name"])
    parts = []
    if no_pf:
        one = len(no_pf) == 1
        parts.append(WORDS["capital_unknown_portfolio"].format(names=_names(no_pf), has="has" if one else "have",
                                                               its="its" if one else "their"))
    if no_h:
        parts.append(WORDS["capital_unknown_horizon"].format(names=_names(no_h),
                                                             needs="needs" if len(no_h) == 1 else "need"))
    return "; ".join(parts), known, n


def _range_line(t: dict) -> tuple[str, str]:
    return range_words(t["net"]["low"], t["net"]["mid"], t["net"]["high"])


def _fig_value(x: dict, layer: str) -> str:
    f = x["robot_figs"] if layer == "robot" else x["p34_figs"]
    if not f:
        return ""
    v, sub = range_words(f["low"]["net"], f["mid"]["net"], f["high"]["net"])
    return v + " a month" + (f" ({sub})" if sub else "")


def _placed_count(ids: list[str]) -> int:
    if not ids:
        return 0
    return int((db.q1(f"SELECT COUNT(*) n FROM trades WHERE business_id IN ({_marks(len(ids))}) AND status IN "
                      f"({_marks(len(PLACED))})", (*ids, *PLACED)) or {}).get("n") or 0)


def _realized_count(ids: list[str]) -> int:
    """Placed portfolios of these businesses with a realized result — their own, or their positions' (the count _realized_record makes for one business), in one read."""
    if not ids:
        return 0
    return int((db.q1(f"SELECT COUNT(*) n FROM trades t WHERE t.business_id IN ({_marks(len(ids))}) AND t.status IN "
                      f"({_marks(len(PLACED))}) AND (t.realized_pnl IS NOT NULL OR EXISTS (SELECT 1 FROM positions p "
                      f"WHERE p.trade_id=t.id AND p.business_id=t.business_id AND p.realized_pnl IS NOT NULL))",
                      (*ids, *PLACED)) or {}).get("n") or 0)


def _badge(n_placed: int) -> str:
    return WORDS["badge_placed"].format(n=n_placed, s=_s(n_placed)) if n_placed else WORDS["badge"]


def _placed_words(n_placed: int, n_real: int) -> str:
    if not n_placed:
        return WORDS["no_trade_placed"]
    placed = _plural(n_placed, "placed portfolio")
    return WORDS["placed_real"].format(placed=placed, n=n_real) if n_real else \
        WORDS["placed_no_result"].format(placed=placed)


def _real_results(n: int) -> str:
    return _plural(n, "placed portfolio") + ("'s real result" if n == 1 else "' real results")


def _names(names: list[str]) -> str:
    return names[0] if len(names) == 1 else ", ".join(names[:-1]) + " and " + names[-1] if names else ""


def _why_uncounted(x: dict, layer: str) -> str:
    p = x["p34"]
    if layer == "robot" and x["p34_figs"]:
        return "no estimate yet"
    if layer == "robot" and x["report"]:
        return "the robot found no basis yet"
    failed = p["failed"]
    if p["state"] == "no_fit" and not failed:
        return "no P34 fit in 30 days"
    if p["state"] in ("no_fit", "no_pick"):
        return "no P34 pick yet" + (f" ({_plural(p['fitted'] + failed, 'fit')}: {failed} failed)" if failed else "")
    return "no estimate yet"


def _build_all(now: float) -> dict:
    bs = db.businesses()
    if not bs:
        return {"state": "hidden"}
    n_archived = int((db.q1("SELECT COUNT(*) n FROM businesses WHERE status='archived'") or {}).get("n") or 0)
    L = layers(bs, now)
    bk = books(L)
    book_of = {m: book for book, ms in bk.items() for m in ms}
    rep_r = {book: representative(L, ms, "robot") for book, ms in bk.items()}
    rep_p = {book: representative(L, ms, "p34") for book, ms in bk.items()}
    included = [i for i in L if L[i]["included"]]
    byom = {r["id"]: r["name"] for r in db.q("SELECT id, name FROM byom_markets")}
    market_ids = sorted({x["b"]["market_id"] for x in L.values()},
                        key=lambda m: (_market_name(m, byom).lower(), m))
    mk_inc = [m for m in market_ids if any(L[i]["b"]["market_id"] == m for i in included)]
    if not included and any(L[i]["st"]["excluded"] for i in L):
        st = "all_left_out"
    elif any(rep_r.values()):
        st = "estimates"
    elif any(rep_p.values()):
        st = "baseline_only"
    else:
        st = "none"
    layer = "robot" if st == "estimates" else "p34"
    reps = rep_r if layer == "robot" else rep_p
    tot = _totals(L, bk, reps, list(bk), layer)
    tot_p = _totals(L, bk, rep_p, list(bk), "p34")
    k_mk = [m for m in mk_inc if any(reps.get(book_of[i]) for i in included if L[i]["b"]["market_id"] == m)]
    k_p = [m for m in mk_inc if any(rep_p.get(book_of[i]) for i in included if L[i]["b"]["market_id"] == m)]
    n_mk = len(mk_inc)
    fee = fee_pct()
    fee_words = WORDS["fee_known"].format(pct=f"{fee:g}") if fee else WORDS["fee_unknown"]
    cost_each_v = cost_each(now)
    n_placed = _placed_count(list(L))
    n_real = _realized_count(list(L)) if n_placed else 0
    payload: dict[str, Any] = {"computed_at": now, "state": st, "title": WORDS["title"],
                               "badge": _badge(n_placed), "layer": layer}
    if st == "estimates":
        lo, hi, mid = (money_short(tot["net"][s], signed=_crosses(tot["net"])) for s in ("low", "high", "mid"))
        cap = tot["capital"]["mid"]
        cover = f"for all {n_mk} markets" if len(k_mk) == n_mk else f"for {len(k_mk)} of {n_mk} markets so far"
        payload["headline"] = (f"Your markets could make {lo} to {hi} a month after running costs (mid {mid})"
                               + (f", on about {money_short(cap)} of capital" if cap else "")
                               + f" — robots' estimates {cover}.")
        payload["basis"] = _basis_line(L, reps, _shadow_checked(L, reps), n_placed, n_real)
    elif st == "baseline_only":
        payload["headline"] = (f"P34 predicts up to {money_short(tot['net']['mid'], signed=True)} a month after running "
                               f"costs ({money_short(tot['gross']['mid'])} before) if every portfolio it picks were "
                               "placed in full and made what it predicted — an upper bound, not an estimate, from "
                               f"{len(k_mk)} of {n_mk} markets. The robots' estimates follow.")
        payload["basis"] = WORDS["basis_home_p34_real" if n_real else "basis_home_p34"].format(
            placed=_placed_words(n_placed, n_real))
    elif st == "none":
        payload["headline"] = WORDS["none_headline"]
        payload["basis"] = ""
    else:
        payload["headline"] = WORDS["all_left_out"]
        payload["basis"] = ""
    v, sub = _range_line(tot) if tot["books"] else ("—", "")
    cap_why, cap_known, cap_n = _capital_why(L, reps, tot["books"], layer) if tot["books"] else ("", 0.0, 0)
    payload["tiles"] = [] if st in ("none", "all_left_out") else [
        {"id": "month", "label": "A month, after costs" + ("" if layer == "robot" else " (P34 as predicted)"),
         "value": v, "sub": sub,
         "tip": (f"Profit a month after the running costs of the businesses counted ({money_short(tot['costs'])} a "
                 f"month), {fee_words}. " + (f"Robots' estimates: low … high, mid their best view — {NOT_A_PROMISE}."
                                             if layer == "robot"
                                             else WORDS["p34_bound"][:1].upper() + WORDS["p34_bound"][1:] + "."))},
        {"id": "capital", "label": "Capital needed", "value": money_short(tot["capital"]["mid"]),
         "sub": (WORDS["capital_unknown"].format(why=cap_why) if cap_why
                 else f"+ running costs ≈ {money_short(tot['costs'])} a month"),
         "tip": ("Tied up at once at this pace: each portfolio's capital × the portfolios in flight over the holding "
                 "time, added over the markets (the peaks of different markets need not coincide)."
                 + (f" Known so far: {money_short(cap_known)} for {cap_n} of {len(tot['books'])} books."
                    if cap_why and cap_n else "")
                 + (f" P34's full picks would need {money_short(tot_p['capital']['mid'])}."
                    if layer == "robot" and tot_p["capital"]["mid"] else ""))}]
    markets = []
    left_out, offs, not_in, other_cur, merged = [], [], [], [], []
    runs_note = 0
    for mid_ in market_ids:
        ids = [i for i in L if L[i]["b"]["market_id"] == mid_]
        mbooks = list(dict.fromkeys(book_of[i] for i in ids))
        mt = _totals(L, bk, reps, mbooks, layer)
        rows = []
        uncounted = []
        for i in ids:
            x, b = L[i], L[i]["b"]
            book = book_of[i]
            rep = reps.get(book)
            cost = money_short(x["costs"]["month"])
            if not b.get("started"):
                role, line = "not_started", "not started — not counted"
            elif not flags.data_on(b):
                left = (f" · left out by {_who_did(x['st']['excluded_by'], x['st']['excluded_at'])}"
                        if x["st"]["excluded"] else "")
                role, line = "off", f"off — not counted while DATA is off{left} · costs {cost} a month"
                offs.append(f"{b['name']} ({cost} a month)")
            elif x["st"]["excluded"]:
                role = "excluded"
                line = f"left out by {_who_did(x['st']['excluded_by'], x['st']['excluded_at'])} · costs {cost} a month"
                left_out.append(f"{b['name']} (costs {cost} a month to run)")
            elif not x["usd"]:
                cur = str((b.get("params") or {}).get("currency") or "")[:20]
                role, line = "other_currency", f"in {cur}: not added to the USD total"
                other_cur.append(b["name"])
            elif rep == i:
                role, line = "counted", _book_words(L, bk[book], rep) if len(bk[book]) > 1 else ""
            elif rep:
                role, line = "same_deals", f"same deals as {L[rep]['b']['name']}: not added · costs {cost} a month"
            else:
                why = _why_uncounted(x, layer)
                role, line = "no_basis", f"{why} — not in the total yet · costs {cost} a month"
                not_in.append((b["name"], why, x["costs"]["month"]))
                uncounted.append(b["name"])
            own_layer = "robot" if x["robot_figs"] else "p34"
            rpt = x["report"]
            period = PERIOD.get(x["st"]["cadence"])
            stale = None
            if rpt and period and now - float(rpt["reported_at"]) > 2 * period and role != "not_started":
                stale = (f"the {x['st']['cadence']} estimate waits: "
                         + (x["st"]["held"] or "nothing new arrived"))
            rows.append({"id": i, "name": b["name"], "href": f"#/b/{i}/overview?card=projections", "role": role,
                         "line": line, "value": _fig_value(x, own_layer) or x["p34"]["words"] or "",
                         "value_label": "robot estimate" if own_layer == "robot" and x["robot_figs"] else
                         "P34 as predicted" if x["p34_figs"] else "",
                         "as_of": float(rpt["reported_at"]) if rpt else None,
                         "as_of_label": "Estimated" if rpt else "", "stale": stale, "run": None,
                         "counted": role == "counted",
                         "toggle": None if role == "not_started" else {
                             "label": f"{WORDS['toggle']}: {b['name']}", "tip": WORDS["toggle_tip"], "disabled": None,
                             "on": not x["st"]["excluded"]}})
        counted_books = [bb for bb in mbooks if reps.get(bb)]
        notes = []
        if uncounted:
            notes.append(f"{_names(uncounted)} {'is' if len(uncounted) == 1 else 'are'} "
                         + ("not estimated yet" if layer == "robot" else "without a P34 pick yet"))
        if counted_books and all(any(L[m]["p34"]["sponsored"] for m in bk[bb]) for bb in counted_books):
            notes.append(WORDS["shared_allowance"])
        m_why = _capital_why(L, reps, mt["books"], layer)[0] if mt["books"] else ""
        if m_why:
            notes.append("capital " + WORDS["capital_unknown"].format(why=m_why))
        label = _market_name(mid_, byom)
        if mt["books"]:
            mv, msub = _range_line(mt)
            msub = (msub + " a month after costs") if msub else "a month after costs"
            aria = f"{label}: {mv.replace(' … ', ' to ')} a month after costs" + (
                f", on {money_short(mt['capital']['mid'])} of capital" if mt["capital"]["mid"] else "")
        else:
            mv, msub = "—", "not estimated yet" if layer == "robot" else "no P34 pick yet"
            aria = f"{label}: {msub}"
        as_of = max([float(L[reps[bb]]["report"]["reported_at"]) for bb in counted_books
                     if layer == "robot" and L[reps[bb]]["report"]] or [0]) or None
        markets.append({"key": mid_, "label": label, "value": mv, "sub": msub,
                        "capital": money_short(mt["capital"]["mid"]) if mt["capital"]["mid"] else "",
                        "capital_label": "capital", "as_of": as_of, "as_of_label": "estimated" if as_of else "",
                        "note": " · ".join(notes), "aria": aria,
                        "unplaced": _unplaced_line([t for i in ids if L[i]["usd"] for t in _so_far(i)]),
                        "tip": (f"Running costs of its counted businesses: {money_short(mt['costs'])} a month."
                                if mt["books"] else ""),
                        "details_label": _plural(len(ids), "business", "businesses"), "businesses": rows})
        for bb in mbooks:
            inc = [m for m in bk[bb] if L[m]["included"]]
            if len(inc) > 1 and reps.get(bb):
                merged.append(_book_words(L, inc, reps[bb]).replace("counted once — ", ""))
    payload["markets_label"] = f"{_plural(len(market_ids), 'market')} · {_plural(len(L), 'business', 'businesses')}"
    payload["markets"] = markets
    rows = []
    if tot["books"]:
        yv, ysub, flag = yield_words(tot["yield"])
        yl = tot["yields"]
        rows.append({"id": "yield", "label": "Yield", "value": yv,
                     "sub": (WORDS["capital_unknown"].format(why=cap_why) if cap_why
                             else ysub or "a year, on the capital tied up"),
                     "tip": (WORDS["yield_unknown_tip"].format(why=cap_why) if cap_why else
                             f"mid {pct(tot['yield'])} a year ({pct(yl['low'])} … {pct(yl['high'])}) on the capital "
                             "tied up — 12 × a month after costs ÷ the capital needed"), "flag": flag})
        rows.append({"id": "costs", "label": "Running costs", "value": f"{money_short(tot['costs'])} a month",
                     "sub": f"robots {money_short(tot['robots'])} · P34 fits {money_short(tot['fits'])}",
                     "tip": "Measured over the last 30 days (pauses included) for every included business of the "
                            "books counted — each counted variant's too: a second variant doubles the cost, not the "
                            "profit."})
    lines = []
    if layer == "robot" and tot["books"]:
        g = _sum_growth(L, bk, reps)
        if g:
            lines.append(g)
    if tot_p["books"]:
        pc = tot_p["capital"]["mid"]
        lines.append(f"As predicted by P34: up to {money_short(tot_p['gross']['mid'])} a month before running costs"
                     + (f" on {money_short(pc)} in flight" if pc else "") + f" — {WORDS['p34_bound']}.")
    lines.append(fee_words[:1].upper() + fee_words[1:] + ".")
    metered = sum(L[i]["costs"]["metered_month"] for i in included)
    if metered > 0:
        lines.append(f"P34 metered {money_short(metered)} a month for sponsored fits — whether they are billed to you "
                     "is not confirmed (not subtracted).")
    foot = []
    if merged:
        foot.append("Each book counts once: " + "; ".join(dict.fromkeys(merged)) + ". Their running costs all count.")
    if not_in and st in ("estimates", "baseline_only"):
        foot.append(f"Not in the total yet: {', '.join(f'{n} ({w})' for n, w, _c in not_in)} — they cost "
                    f"{money_short(sum(c for _n, _w, c in not_in))} a month to run.")
    if left_out:
        foot.append(f"Left out: {', '.join(left_out)}.")
    if offs:
        foot.append(f"Off (DATA off), not counted: {', '.join(offs)}.")
    if other_cur:
        foot.append(f"Not added to the USD total (another currency): {', '.join(other_cur)}.")
    if n_archived:
        foot.append(f"{_plural(n_archived, 'archived business', 'archived businesses')} "
                    f"{'is' if n_archived == 1 else 'are'} not shown.")
    cads = {L[i]["st"]["cadence"] for i in included}
    payload["more"] = {"label": WORDS["more"], "rows": rows, "lines": lines, "footnotes": foot,
                       "cadence_line": ("Robots re-estimate each market weekly when something new arrives, one market "
                                        "at a time." if cads <= {"weekly"} else
                                        "Robots re-estimate each market when something new arrives — weekly, daily or "
                                        "off as set on its Projections card — one market at a time.")}
    payload["evaluate"] = {
        "label": WORDS["evaluate_all_label"], "title": WORDS["evaluate_all_title"],
        "text": ("A robot re-estimates each market you tick, one market at a time, from its fits, portfolios and the "
                 f"market's record. Each run costs about {cost_words(cost_each_v)} from that business's robot "
                 "allowance and waits for a free robot slot, after trading work."),
        "placeholder": WORDS["placeholder_all"], "ok": "Re-evaluate {n}", "cancel": "Cancel",
        "count_line": "{n} robots · about {cost}", "cost_each": round(cost_each_v, 4), "cost_format": cost_format(),
        "steer_label": "Comment for the robots",
        "choices": [{"id": r["id"], "name": r["name"], "included": r["role"] in ("counted", "same_deals", "no_basis"),
                     "checked": False, "disabled": None, "note": ""}
                    for m in markets for r in m["businesses"]]}
    there = [k for k, on in (("figures", bool(payload["tiles"] or payload.get("basis") or rows or lines)),
                             ("markets", bool(markets))) if on]
    payload["phone_more"] = WORDS["phone_more"].format(
        what=" and ".join(WORDS["phone_parts"][k] for k in there)) if there else ""
    return payload


def _cap1(t: str) -> str:
    return t[:1].upper() + t[1:]


def _crosses(r: dict) -> bool:
    vals = [v for v in r.values() if _ok(v)]
    return bool(vals) and min(vals) < 0 < max(vals)


def _sum_growth(L: dict, bk: dict, reps: dict) -> str | None:
    start = w = km = kl = 0.0
    low_ok = True
    n = 0
    gone = []
    for book in bk:
        r = reps.get(book)
        if not r:
            continue
        gr = _growth_of(L[r], "robot", costs_month=sum(L[m]["costs"]["month"] for m in bk[book] if L[m]["included"]))
        if not gr:
            continue
        n += 1
        start += gr["start"]
        unpaid = gr.get("unpaid") or {}
        w += gr["end"]["withdraw_mid"] - unpaid.get("withdraw_mid", 0.0)
        km += gr["end"]["reinvest_mid"] - unpaid.get("reinvest_mid", 0.0)
        if "reinvest_low" in gr["end"]:
            kl += gr["end"]["reinvest_low"] - unpaid.get("reinvest_low", 0.0)
        else:
            low_ok = False
        uw, ur = ((gr.get("used_up") or {}).get(k) for k in ("withdraw_mid", "reinvest_mid"))
        if uw:
            gone.append(f"{L[r]['b']['name']}: " + WORDS["used_up"].format(month=uw)
                        + ("" if ur == uw else " keeping the profits aside"
                           + (f", by month {ur} reinvesting them" if ur else "")))
    if not n:
        return None
    w, km, kl = max(0.0, w), max(0.0, km), max(0.0, kl)
    out = (f"12-month what-if (mid): {money_short(start)} becomes about {money_short(w)} keeping the profits aside, "
           f"about {money_short(km)} reinvesting them up to what each market can take")
    if low_ok:
        out += f"; in the low case it {'shrinks' if kl < start else 'grows'} to about {money_short(kl)}"
    out += "."
    if gone:
        out += " " + "; ".join(gone) + " — " + WORDS["used_up_sum"] + "."
    return out


def view_all(now: float | None = None) -> dict:
    now = now or time.time()
    sig = signature(now)
    hit = _VIEW.get("entry")
    if hit and hit[0] == sig:
        return hit[1]
    payload = _build_all(now)
    if payload.get("state") != "hidden":
        payload["sig"] = sig
    _VIEW["entry"] = (sig, payload)
    return payload


def _run_view(bid: str, now: float, active: list[dict] | None = None) -> dict | None:
    """The business's projection robot now: running | queued | pending (with its words), or None."""
    rows = [r for r in (active if active is not None else _active(bid, now)) if r["business_id"] == bid]
    if rows:
        r = rows[-1]
        prov = _prov_of(r)
        if r["status"] == "running":
            label = WORDS["running_request"] if prov.get("trigger") in ("member", "agent") else \
                WORDS["running_schedule"].format(cadence=state(bid)["cadence"] if prov.get("trigger") == "schedule"
                                                 else "first" if prov.get("trigger") == "first" else "overdue")
            return {"run_id": r["id"], "status": "running", "label": label,
                    "since": float(r.get("started_at") or r["created_at"])}
        return {"run_id": r["id"], "status": "queued", "label": WORDS["queued"], "since": float(r["created_at"])}
    st = state(bid)
    if st["pending_trigger"]:
        other = next((x for x in _active_any(now) if x["business_id"] != bid), None)
        name = (db.business(other["business_id"]) or {}).get("name") if other else None
        return {"run_id": None, "status": "pending", "label": WORDS["pending"].format(name=name or "another market"),
                "since": float(st["pending_at"] or now)}
    return None


def _ask_refusal(b: dict, c: dict, now: float, active: list[dict] | None = None) -> str | None:
    why = refusal(b, scheduled=False)
    if why:
        return why
    mine = [r for r in (active if active is not None else _active(b["id"], now)) if r["business_id"] == b["id"]]
    if mine and not (mine[-1]["status"] == "queued" and _prov_of(mine[-1]).get("trigger") in APP_TRIGGERS):
        return WORDS["already_queued"] if mine[-1]["status"] == "queued" else \
            WORDS["already_running"].format(ago=_ago_words(mine[-1].get("started_at") or mine[-1]["created_at"], now))
    st = state(b["id"])
    if c.get("agent"):
        if st["pending_trigger"]:
            return WORDS["already_pending"].format(ago=_ago_words(st["pending_at"], now))
        if len(_agent_asks(st, now)) >= AGENT_ASKS_PER_DAY:
            return WORDS["agent_limit"]
    return None


def live_all(payload: dict, c: dict, now: float | None = None) -> dict:
    """The cached Home view with what moves between two signatures: each business's robot now and Re-evaluate's ticks — the spend gate's words, a run already at work, the caller's own limit."""
    now = now or time.time()
    if payload.get("state") == "hidden":
        return payload
    out = json.loads(json.dumps(payload))
    active = _active_any(now)
    for m in out["markets"]:
        for r in m["businesses"]:
            r["run"] = _run_view(r["id"], now, active)
    for ch in out["evaluate"]["choices"]:
        b = db.business(ch["id"])
        ch["disabled"] = _ask_refusal(b, c, now, active) if b else "unknown business"
        ch["note"] = ch["disabled"] or ""
        ch["checked"] = bool(ch.pop("included", False)) and not ch["disabled"]
    return out


def _trigger_words(rep: dict) -> str:
    t, by, steer = rep.get("trigger") or "", rep.get("requested_by") or "", rep.get("steer") or ""
    if t in ("member", "agent"):
        who = "at your request" if caller.is_member(by or caller.MEMBER) else f"at the request of {by}"
        return who + (f": {_quote(steer, 120)}" if steer else "")
    return {"first": "its first estimate", "schedule": "on its schedule, as something new arrived",
            "reconcile": "after the state review found it overdue"}.get(t, "")


def _row(label: str, f: dict | None, key: str, fmt, p34: dict | None) -> list[str]:
    cells = [fmt(f[s][key]) if f else "—" for s in SCEN]
    return [label, *cells, fmt(p34["mid"][key]) if p34 else "—"]


def _short_h(h: float | None) -> str:
    if not h:
        return "its holding time"
    return f"{h / 24:g} days" if h >= 48 and not h % 24 else f"{h:g} h"


def _build_one(b: dict, now: float) -> dict:
    bid = b["id"]
    archived = b.get("status") == "archived"
    peers = [o for o in db.businesses() if o["market_id"] == b["market_id"] and o["id"] != bid]
    L = layers([b, *peers], now)
    x = L[bid]
    st, p34, rep = x["st"], x["p34"], x["report"]
    bk = books(L)
    mine = next(m for m in bk.values() if bid in m)
    values = secretscan.own_values()
    rf, pf = x["robot_figs"], x["p34_figs"]
    layer = "robot" if rf else "p34"
    f = rf or pf
    if archived:
        state_ = "archived"
    elif not b.get("started"):
        state_ = "not_started"
    elif rep:
        state_ = "estimate"
    else:
        state_ = {"ok": "baseline", "early": "early", "no_pick": "no_pick", "no_fit": "no_fit"}.get(p34["state"], "no_fit")
    if state_ == "archived":
        status = WORDS["archived_card"]
    elif state_ == "not_started":
        status = WORDS["not_started"]
    elif state_ == "estimate":
        tw = _trigger_words(rep)
        status = "Estimated by the robot {ago}" + (f", {secretscan.mask(tw, values=values)}." if tw else ".")
    elif state_ == "baseline":
        status = "No robot estimate yet — P34 as predicted below (the app's own figures, free); the robot's estimate " \
                 "follows."
    else:
        status = p34["words"]
    rep_r = representative(L, mine, "robot") or representative(L, mine, "p34")
    group = ""
    if len(mine) > 1:
        names = _names([L[m]["b"]["name"] for m in mine])
        group = (f"{names} trade the same deals: " + ("this one is counted." if rep_r == bid else
                 f"{L[rep_r]['b']['name']} is counted, not this one." if rep_r else "none is counted yet."))
    fee = x["fee_pct"]
    fee_words = WORDS["fee_known"].format(pct=f"{fee:g}") if fee else WORDS["fee_unknown"]
    cost = x["costs"]["month"]
    tiles, lines = [], []
    if f:
        v, sub = range_words(f["low"]["net"], f["mid"]["net"], f["high"]["net"])
        yv, ysub, flag = yield_words(f["mid"]["yield"])
        prim = x["rprim"] if layer == "robot" else p34["prim"]
        h = _num((prim or {}).get("horizon_hours"))
        cap_mid = f["mid"]["capital"]
        cap_why = "; ".join(w for need, w in (("the capital per portfolio", WORDS["needs_capital"]),
                                              ("the holding time", WORDS["needs_horizon"])) if need in f["missing"]) \
            or WORDS["needs_horizon"]
        tiles = [
            {"id": "month", "label": "A month, after costs", "value": v, "sub": sub,
             "tip": f"After the running costs ({money_short(cost)} a month), {fee_words}."},
            {"id": "capital", "label": "Capital needed", "value": money_short(cap_mid) if cap_mid else "—",
             "sub": f"+ running costs ≈ {money_short(cost)} a month" if cap_mid else cap_why,
             "tip": "Tied up at once: each portfolio's capital × the portfolios in flight over the holding time."},
            {"id": "yield", "label": "Yield", "value": yv, "sub": ysub or "a year, on the capital tied up",
             "tip": f"mid {pct(f['mid']['yield'])} a year ({pct(f['low']['yield'])} … {pct(f['high']['yield'])}) on the "
                    "capital tied up", "flag": flag},
            {"id": "return", "label": "Return per portfolio",
             "value": f"{pct(f['mid']['ret'])} in {_short_h(h)}" if _ok(f["mid"]["ret"]) else "—",
             "sub": "an estimate" if layer == "robot" else "as P34 predicted"}]
        yl, ym, yh = (f[s]["year"] for s in SCEN)
        yv2, ysub2 = range_words(yl, ym, yh)
        lines.append(f"A year: {yv2}" + (f" ({ysub2})" if ysub2 else "") + " — 12 × a month, no compounding.")
        gv, gsub = range_words(f["low"]["gross"], f["mid"]["gross"], f["high"]["gross"])
        fees_w = "after the market's fees"
        if layer == "robot" and not ((x["doc"] or {}).get("fees") or {}).get("included", True):
            fees_w = WORDS["fees_not_included"]
        elif layer == "p34" and not p34["fees_in_capital"]:
            fees_w = WORDS["fees_not_included"]
        lines.append(f"Before running costs: {gv} a month" + (f" ({gsub})" if gsub else "") + f", {fees_w}; {fee_words}.")
        lines.append(f"Running costs: {money_short(cost)} a month — {x['costs']['words']}.")
        if cap_mid:
            n = max(1, math.ceil((f["mid"]["in_flight"] or 0) - 1e-9))
            per = _rng((prim or {}).get("capital_per_portfolio"), fill=True)["mid"]
            hw = p34["horizon"]["words"] if layer == "p34" else horizon(b, x["doc"], layer="robot")[1]
            lines.append(f"Capital needed: {_plural(n, 'portfolio')} in flight × {money_short(per)}"
                         + (" (fees at purchase included)" if (layer == "robot" and ((x["doc"] or {}).get("fees") or {})
                                                                .get("included")) or (layer == "p34" and
                                                                                      p34["fees_in_capital"]) else "")
                         + f" + running costs ≈ {money_short(cost)} a month — horizon {hw}.")
        else:
            lines.append(f"Capital needed: {cap_why}.")
        if f["mid"]["capped"]:
            lines.append(f"Capped at the market's capacity ({money_short((prim or {}).get('capacity_capital'))}): the "
                         "profit is scaled to what it absorbs.")
        if f["missing"]:
            lines.append("Not computed: needs " + _names(f["missing"]) + ".")
    budget_line = ""
    if pf and pf.get("budget"):
        bb = pf["budget"]
        budget_line = (f"Roughly, at your {money_short(bb['budget'])} portfolio budget: {money_short(bb['net'], signed=True)}"
                       f" a month after costs on {money_short(bb['capital'])} — P34's best picks first would earn more "
                       "per dollar than this proportional figure.")
    table = {"title": "All figures", "head": ["", "Low", "Mid", "High", "P34 as predicted"], "rows": [
        _row("A month, after costs", rf, "net", money_short, pf), _row("Before running costs", rf, "gross", money_short, pf),
        _row("A year", rf, "year", money_short, pf), _row("Capital needed", rf, "capital", money_short, pf),
        _row("Yield (a year)", rf, "yield", pct, pf), _row("Return per portfolio", rf, "ret", pct, pf),
        _row("Portfolios a day", rf, "per_day", _g, pf), _row("Portfolios in flight", rf, "in_flight", _g, pf)]}
    robot = None
    if rep:
        d = rep["doc"]
        m = lambda t: secretscan.mask(t, values=values)
        robot = {"title": WORDS["robot_label"].format(basis=WORDS["basis_words"].get(d.get("basis"), d.get("basis")))
                 + f" — {NOT_A_PROMISE}",
                 "summary": m(d.get("summary")), "market_label": m(d.get("market_label")),
                 "confidence": {"label": f"{d.get('confidence')} confidence", "why": m(d.get("confidence_why"))},
                 "trend": {"label": f"trend {(d.get('trend') or {}).get('direction')}",
                           "why": m((d.get("trend") or {}).get("why"))},
                 "fees": m(((d.get("fees") or {}).get("words")) or ""),
                 "capacity": m(((d.get("capacity") or {}).get("why")) or ""),
                 "assumptions": [m(a) for a in d.get("assumptions") or []],
                 "caveats": [m(a) for a in d.get("caveats") or []],
                 "sources": [m(a) for a in d.get("sources") or []],
                 "lists": {"assumptions": "Assumptions", "caveats": "Caveats", "sources": "Sources"},
                 "warnings": rep["warnings"], "flag": (rep["baseline"] or {}).get("flag"),
                 "reported_at": float(rep["reported_at"])}
    pp = p34["prim"]
    prow = [{"label": "Menus a day", "value": _g(pp["menus_per_day"]),
             "sub": ("scheduled × fitted" if p34["completion"] is not None else "measured")},
            {"label": "Selection rate", "value": pct(pp["selection_rate"]),
             "sub": f"menus with a served pick: {p34['selecting']} of {p34['fitted']}"},
            {"label": "Profit per portfolio", "value": money_short(((pp["profit_per_portfolio"] or {}).get("mid"))),
             "sub": "as P34 predicted (an upper bound)"},
            {"label": "Capital per portfolio", "value": money_short(((pp["capital_per_portfolio"] or {}).get("mid"))),
             "sub": "the portfolios' own cost per predicted dollar"},
            {"label": "Holding time", "value": _hours(pp["horizon_hours"]), "sub": p34["horizon"]["words"]}]
    if pf:
        prow.append({"label": "A month, as predicted", "value": f"up to {money_short(pf['mid']['gross'])}",
                     "sub": "before running costs — " + WORDS["p34_bound"]})
    n_placed = _placed_count([bid])
    n_real = _realized_count([bid]) if n_placed else 0
    p34_block = {"title": "What P34 predicted (the app's own figures, free)",
                 "label": WORDS["p34_label"].format(placed=_placed_words(n_placed, n_real)),
                 "words": p34["words"], "rows": prow, "facts": p34["facts"],
                 "spark": {"series": p34["spark"], "label": "P34's predicted profit per menu with a pick, last 30 days"}}
    hist_rows, hist_series = [], []
    for r in db.q("SELECT * FROM projection_reports WHERE business_id=? ORDER BY id DESC LIMIT ?", (bid, REPORTS_KEPT)):
        d = db.jload(r["doc"], {}) or {}
        hp = robot_prim(d)
        hf = figures(hp, (db.jload(r["costs"], {}) or {}).get("month") or 0, fee_pct=fee) if hp else None
        hv = range_words(hf["low"]["net"], hf["mid"]["net"], hf["high"]["net"])[0] if _has(hf) else "no figures"
        if _has(hf) and _ok(hf["mid"]["net"]):
            hist_series.append([float(r["reported_at"]), hf["mid"]["net"]])
        hist_rows.append({"at": float(r["reported_at"]),
                          "by": {"first": "first estimate", "schedule": "on schedule", "reconcile": "state review"}.get(
                              r["trigger"], r["requested_by"] or "the app"),
                          "steer": secretscan.mask(r["steer"], values=values), "value": hv + " a month after costs"})
    history = {"title": f"Estimates over time ({len(hist_rows)})", "rows": hist_rows,
               "spark": {"series": list(reversed(hist_series)), "label": "the robot's mid estimate a month, over time"}}
    ce = cost_each(now)
    cad_opts = [{"value": "off", "label": "Off", "disabled": None},
                {"value": "weekly", "label": f"Weekly — when something new arrived (about {cost_words(ce * 4.35)} a month)",
                 "disabled": None},
                {"value": "daily", "label": f"Daily — when something new arrived (about {cost_words(ce * 30.4)} a month)",
                 "disabled": None}]
    last = newest_report_at(bid)
    if st["excluded"]:
        cad_line = "left out of the projections — no scheduled estimate"
    elif st["cadence"] == "off":
        cad_line = "off — no scheduled estimate; Re-evaluate asks for one"
    elif st["held"]:
        cad_line = st["held"]
    elif last:
        nxt = max(last, float(st["attempt_at"] or 0)) + PERIOD[st["cadence"]]
        cad_line = f"next: from {_day_words(max(nxt, now))}, once something new arrives"
    else:
        cad_line = "the first estimate follows the first P34 pick" if p34["state"] in ("no_fit", "no_pick") else \
            "the first estimate follows soon, one market at a time"
    error = None
    if st["last_error"] and (not last or float(st["last_error_at"] or 0) > last):
        error = {"title": ("The last estimate ended without a report" if st["outcome"] == "no_report" else
                           "The robot's last report was rejected" if not str(st["last_error"]).startswith("the robot ")
                           else "The last estimate ended without a report"),
                 "text": secretscan.mask(st["last_error"], values=values)}
    who_line = ""
    if st["excluded"]:
        who_line = (f"Left out of projections by {_who_did(st['excluded_by'], st['excluded_at'])} — not counted in "
                    f"Markets potential; no {st['cadence'] if st['cadence'] != 'off' else 'scheduled'} estimate while it "
                    "is left out.")
    payload = {
        "business_id": bid, "title": WORDS["card_title"], "badge": _badge(n_placed), "state": state_,
        "layer": layer, "status_line": status, "status_at": float(rep["reported_at"]) if rep else None,
        "group_line": group, "dim": archived,
        "include": None if archived or not b.get("started") else {
            "on": not st["excluded"], "label": WORDS["toggle"], "tip": WORDS["toggle_tip"], "by_line": who_line},
        "tiles": tiles, "lines": lines, "budget_line": budget_line, "table": table,
        "unplaced": _unplaced_line(_so_far(bid)) if x["usd"] else "",
        "growth": _growth_of(x, layer), "robot": robot, "p34": p34_block, "history": history,
        "cadence": None if archived else {"label": "Robot estimate", "value": st["cadence"], "options": cad_opts,
                                          "tip": ("How often a robot re-estimates this market — only when something new "
                                                  "arrived (a P34 fit, a portfolio, an outcome). About "
                                                  f"{cost_words(ce)} a run, from this business's robot allowance."),
                                          "line": cad_line},
        "evaluate": None if archived else {"label": WORDS["evaluate_label"], "placeholder": WORDS["placeholder_one"],
                                           "cost_label": f"about {cost_words(ce)}", "today_label": "", "disabled": None,
                                           "draft_key": f"projection:{bid}", "steer_label": "Comment for the robot"},
        "run": None, "error": error, "held": st["held"],
        "excluded_running": bool(st["excluded"]) and bool(_active(bid, now)),
    }
    if payload["excluded_running"]:
        payload["lines"] = [*payload["lines"], "Left out while its robot works: its report is stored; it counts again "
                                               "once you count the business in."]
    return payload


def view_one(b: dict, now: float | None = None) -> dict:
    now = now or time.time()
    sig = signature(now, b["id"])
    hit = _BIZ.get(b["id"])
    if hit and hit[0] == sig:
        return hit[1]
    payload = _build_one(b, now)
    payload["sig"] = sig
    if len(_BIZ) >= CARDS_KEPT:
        for k in list(_BIZ)[:len(_BIZ) - CARDS_KEPT + 1]:
            _BIZ.pop(k, None)
    _BIZ[b["id"]] = (sig, payload)
    return payload


def _today_label(bid: str) -> str:
    spent = safety.spent_today(bid)
    cap = float(safety.setting("daily_llm_usd_per_business") or 0)
    if cap <= 0:
        return f"this business's robots used {cost_words(spent)} today"
    sp = f"${spent:.2f}" if account.llm_provider() == "byok" else f"{spent:.2f}"
    return f"this business's robots used {sp} of {cost_words(cap)} today"


def live_one(payload: dict, b: dict, c: dict, now: float | None = None) -> dict:
    now = now or time.time()
    out = json.loads(json.dumps(payload))
    out["run"] = _run_view(b["id"], now)
    if out.get("evaluate"):
        out["evaluate"]["disabled"] = _ask_refusal(b, c, now)
        out["evaluate"]["today_label"] = _today_label(b["id"])
    if out.get("cadence") and c.get("agent"):
        cur = CADENCES.index(out["cadence"]["value"]) if out["cadence"]["value"] in CADENCES else 0
        for o in out["cadence"]["options"]:
            if CADENCES.index(o["value"]) > cur:
                o["disabled"] = WORDS["agent_cadence"]
    return out


START_MAX = 1e10


def _biz(bid: str) -> dict:
    b = db.business(bid)
    if not b:
        raise HTTPException(404, "unknown business")
    return b


def _steer_of(body: dict) -> str | None:
    steer = body.get("steer")
    if steer is not None and not isinstance(steer, str):
        raise HTTPException(422, "steer: a text (the comment for the robot)")
    steer = (steer or "").strip() or None
    if steer:
        why = secretscan.refusal(steer, "steer", values=secretscan.own_values())
        if why:
            raise HTTPException(422, why)
    return steer


@router.get("/api/projections")
def get_projections(request: Request):
    return live_all(view_all(), caller.of(request))


@router.get("/api/businesses/{bid}/projection")
def get_projection(bid: str, request: Request):
    """A business's Projections card: both layers, the what-if, the robot's report, the controls."""
    b = _biz(bid)
    return live_one(view_one(b), b, caller.of(request))


@router.get("/api/businesses/{bid}/projection/growth")
def get_growth(bid: str, start: str | None = Query(None)):
    b = _biz(bid)
    try:
        s = float(start) if start is not None else None
    except ValueError:
        s = None
    if s is None or not math.isfinite(s) or not 0 < s <= START_MAX:
        raise HTTPException(422, "start: the starting capital in dollars — above 0 and at most 10,000,000,000")
    now = time.time()
    x = layers([b], now)[bid]
    layer = "robot" if x["robot_figs"] else "p34"
    return {"growth": _growth_of(x, layer, s)}


def _counted_again_words(b: dict, cadence: str) -> str:
    if not b.get("started"):
        return WORDS["counted_again_not_started"]
    if not flags.data_on(b):
        return WORDS["counted_again_data_off"]
    return WORDS["counted_again_resumes"].format(cadence=cadence) if cadence != "off" else WORDS["counted_again"]


@router.post("/api/businesses/{bid}/projection/settings")
def post_settings(bid: str, body: dict = Body(default=None), request: Request = None):
    """Count the business in Markets potential or leave it out; how often its projection robot runs."""
    from . import archive
    b = _biz(bid)
    archive.refuse_if_archived(b)
    c = caller.of(request)
    body = body if isinstance(body, dict) else {}
    if "excluded" not in body and "cadence" not in body:
        raise HTTPException(422, WORDS["bad_settings"])
    errs = []
    if "excluded" in body and not isinstance(body["excluded"], bool):
        errs.append(WORDS["bad_excluded"])
    if "cadence" in body and body["cadence"] not in CADENCES:
        errs.append(WORDS["bad_cadence"])
    if errs:
        raise HTTPException(422, "; ".join(errs))
    st = state(bid)
    if "cadence" in body and c["agent"] and CADENCES.index(body["cadence"]) > CADENCES.index(st["cadence"]):
        raise HTTPException(403, WORDS["agent_cadence"])
    now = time.time()
    fields: dict[str, Any] = {}
    said, lines = [], []
    cad = body.get("cadence", st["cadence"])
    if "excluded" in body and bool(body["excluded"]) != bool(st["excluded"]):
        fields.update(excluded=int(body["excluded"]), excluded_by=c["label"], excluded_at=now)
        if body["excluded"]:
            said.append(f"Left out of Markets potential — no {cad if cad != 'off' else 'scheduled'} estimate while it "
                        "is left out." + (" Its robot at work still reports; the report is kept."
                                          if _active(bid, now) else ""))
            lines.append(f"{c['label']} left “{b['name']}” out of the projections")
        else:
            said.append(_counted_again_words(b, cad))
            lines.append(f"{c['label']} counted “{b['name']}” in the projections again")
    if "cadence" in body and body["cadence"] != st["cadence"]:
        fields.update(cadence=body["cadence"], cadence_by=c["label"], cadence_at=now)
        ce = cost_each(now)
        said.append({"off": "The projection robot no longer runs on a schedule — Re-evaluate asks for an estimate.",
                     "weekly": f"The projection robot now runs weekly, when something new arrived (about "
                               f"{cost_words(ce * 4.35)} a month).",
                     "daily": f"The projection robot now runs daily, when something new arrived (about "
                              f"{cost_words(ce * 30.4)} a month)."}[body["cadence"]])
        lines.append(f"{c['label']} set the projection estimate of “{b['name']}” to {body['cadence']}")
    if fields:
        _set_state(bid, **fields)
        for ln in lines:
            events.emit("user", ln, business_id=bid)
        _changed(bid)
    else:
        said.append("Nothing changed.")
    b = db.business(bid) or b
    return {"said": " ".join(said), "view": live_one(view_one(b), b, c)}


@router.post("/api/businesses/{bid}/projection/evaluate")
def post_evaluate(bid: str, body: dict = Body(default=None), request: Request = None):
    """Ask the projection robot to re-estimate this market (with a comment): a paid robot run, counted in the daily caps; it waits its turn when another market's estimate works."""
    from . import archive
    b = _biz(bid)
    body = body if isinstance(body, dict) else {}
    archive.refuse_if_archived(b)
    c = caller.of(request)
    steer = _steer_of(body)
    try:
        r = ask(b, trigger="agent" if c["agent"] else "member", by=c["label"], steer=steer)
    except Refused as e:
        raise HTTPException(e.status, e.words)
    events.emit("user", f"{c['label']} asked for a projection estimate of “{b['name']}”"
                + (f": {_quote(steer, 300)}" if steer else "") + (" — it waits its turn" if r["pending"] else ""),
                business_id=bid)
    return {"ok": True, "run_id": r["run_id"], "pending": r["pending"], "said": r["said"]}


def _refused_words(x: dict) -> str:
    why = str(x["why"])
    return f"{x['name'] or x['id']}: {why}" + ("" if why.endswith(".") else ".")


@router.post("/api/projections/evaluate")
def post_evaluate_all(body: dict = Body(default=None), request: Request = None):
    """Re-evaluate several markets (default: Home's pre-ticked choices): the first is queued, the others wait their turn — one robot at a time."""
    body = body if isinstance(body, dict) else {}
    c = caller.of(request)
    steer = _steer_of(body)
    ids = body.get("business_ids")
    if ids is not None and (not isinstance(ids, list) or not all(isinstance(i, str) for i in ids)):
        raise HTTPException(422, "business_ids: a list of business ids")
    if ids is None:
        view = live_all(view_all(), c)
        ids = [ch["id"] for ch in (view.get("evaluate") or {}).get("choices", []) if ch["checked"]]
    queued, pending, refused = [], [], []
    for bid in dict.fromkeys(ids):
        b = db.business(bid)
        if not b:
            refused.append({"id": bid, "name": "", "why": "unknown business"})
            continue
        try:
            r = ask(b, trigger="agent" if c["agent"] else "member", by=c["label"], steer=steer)
        except Refused as e:
            refused.append({"id": bid, "name": b["name"], "why": e.words})
            events.emit("user", f"{c['label']} asked for a projection estimate of “{b['name']}” — refused: {e.words}",
                        business_id=bid)
            continue
        (pending if r["pending"] else queued).append({"id": bid, "name": b["name"], "run_id": r["run_id"]})
        events.emit("user", f"{c['label']} asked for a projection estimate of “{b['name']}”"
                    + (f": {_quote(steer, 300)}" if steer else "") + (" — it waits its turn" if r["pending"] else ""),
                    business_id=bid)
    said = (f"{_plural(len(queued), 'robot')} started, {len(pending)} wait{'s' if len(pending) == 1 else ''} their turn "
            "(one at a time)" + (f"; {len(refused)} refused — " + " ".join(_refused_words(x) for x in refused)
                                 if refused else "."))
    return {"queued": queued, "pending": [{"id": p["id"], "name": p["name"]} for p in pending], "refused": refused,
            "said": said}


def review(b: dict, now: float, apply: bool, *, may_run) -> list[dict]:
    if os.environ.get("HCB_PROJECTIONS", "on") == "off":
        return []
    st = state(b["id"])
    if b.get("status") == "archived" or not b.get("started") or not flags.data_on(b) or st["excluded"] \
            or st["cadence"] == "off":
        return []
    out = []
    if int(st["failures"] or 0) >= FAIL_MAX:
        out.append({"check": "projection_failing", "problem": "The projection robot ended without a report again and again",
                    "evidence": f"{st['failures']} runs in a row; the last: {(st['last_error'] or '')[:300]}",
                    "fix": "none — the member's Re-evaluate tries again", "applied": False})
        return out
    trig = _due_core(b, st, now)
    if not trig:
        return out
    last = newest_report_at(b["id"])
    if last is None:
        r = db.q1("SELECT MIN(ended_at) t FROM projection_fit_facts WHERE business_id=? AND status='done' AND "
                  "engine='p34' AND mock=0", (b["id"],))
        last = float((r or {}).get("t") or now)
    if now - last <= PERIOD[st["cadence"]] + DAY or now - float(st["attempt_at"] or 0) <= 3600:
        return out
    ok, why = may_run()
    gw = gate(b, scheduled=True) if ok else None
    fix, applied = "none", False
    if ok and not gw and apply:
        try:
            ask(b, trigger="reconcile", now=now)
            fix, applied = "asked for an estimate (one robot at a time)", True
        except Refused as e:
            fix = f"none — {e.words}"
    elif not ok or gw:
        fix = f"none — {why or gw}"
    out.append({"check": "projection_overdue", "problem": "The projection estimate is overdue although it could run",
                "evidence": f"last estimate {_ago_words(newest_report_at(b['id']), now)}; cadence {st['cadence']}; "
                            "something new arrived since", "fix": fix, "applied": applied})
    return out


def screen(b: dict, now: float | None = None) -> dict | None:
    now = now or time.time()
    bid = b["id"]
    last = newest_report_at(bid)
    has_fit = db.q1("SELECT 1 FROM projection_fit_facts WHERE business_id=? AND status='done' LIMIT 1", (bid,))
    if not has_fit and last is None:
        return None
    st = state(bid)
    card = view_one(b, now)
    run = _run_view(bid, now)
    active = _run(run["run_id"]) if run and run.get("run_id") else None
    rep = db.q1("SELECT doc FROM projection_reports WHERE business_id=? ORDER BY id DESC LIMIT 1", (bid,))
    return {"line": str(card["status_line"]).replace("{ago}", _ago_words(last, now)), "state": card["state"],
            "basis": (db.jload((rep or {}).get("doc"), {}) or {}).get("basis"),
            "reported_ago_s": int(now - last) if last else None, "cadence": st["cadence"],
            "excluded": bool(st["excluded"]), "failures": int(st["failures"] or 0),
            "error": (st["last_error"] or "").split("\n", 1)[0][:300] or None, "held": st["held"],
            "pending": {"by": st["pending_by"], "at": st["pending_at"]} if st["pending_trigger"] else None,
            "running": {"run_id": run["run_id"], "status": run["status"],
                        "trigger": _prov_of(active).get("trigger")} if run and active else None,
            "uncounted_fits": uncounted(bid, now)}
