from __future__ import annotations

import datetime as dt
import json
import pathlib
import re
import time
from typing import Any

from . import caller, db, events, prompts

ROLE = "investigation"
TITLE = "Why no profitable trade?"
CATEGORY = "investigation"
MODEL = "deepseek-flash"
DAY = 86400.0
EVERY_S = 7 * DAY
LOST_GAP_S = DAY
OUTCOME_MENUS = 3
WAIT_MAX_DAYS = 60
PAST_DATES_S = 3600.0
EVIDENCE_FILE = "research/INVESTIGATION.md"
RECORD_FILE = "research/INVESTIGATIONS.md"
EVIDENCE_FITS = 6
REVIEW_FIRST = "a senior review of the outcomes is under way"
AUDIT_FINDINGS_MAX = 8
KEEP = "Keep going as is"
RELABEL = ("Retire the current reconstruction method — in research/LABELS.md and the report's `changes`, with why it "
           "failed — and reconstruct by the standard of skills/data-build.md with a new method id; a rerun replaces "
           "the old method's rows.")
DIRECTIONS = ("wait", "backfill", "selectivity", "features", "relabel", "acquire", "variant", "pause", "regroup",
              "match", "reference")
RISK_DIRECTIONS = ("match", "reference")
REMOVED_DIRECTION = "reconstruction"
REGROUP = "regroup"
DIRECTION_WORDS = {
    "wait": "delay the fits until there is more history",
    "backfill": "collect the older evidence now (the business's own sources, from their earliest data)",
    "selectivity": "fit the coming menus at another selectivity",
    "features": "add features and external data",
    "relabel": "relabel the past outcomes with another method",
    "acquire": "buy data from a provider",
    "variant": "try another instrument on the same market (a variant)",
    "pause": "pause the business",
    "regroup": "group the items differently, so that a line offers more than one unit to buy",
    "match": "count the outcomes of less similar items too",
    "reference": "add reference history to what P34 learns from",
}
RISK_WORDS = {
    "option_match": "Accept looser item matches: least match {v}",
    "option_reference": "Use the reference history {set}",
    "did": "the risk strategy is being changed ({what}); it is counted first and applies from the next fit",
    "did_first": ("the risk strategy is being changed ({what}); it is counted first, then the first menu is "
                  "assembled and fitted again"),
    "what_match": "least item match {v}",
    "what_reference": "reference history {set} used",
    "applied": "“{name}”: {what}",
    "failed": "“{name}”: the risk strategy was not changed ({what}): {why}",
    "first": "The risk strategy was changed — the member's choice. The first menu is assembled and fitted again.",
    "removed": ("nothing changed — the least evidence strength was removed: it chose history rows by their outcome, "
                "which P34 forbids"),
    "evidence_head": "## The risk strategy and what was tried (research/RISK.md)",
    "evidence_low": ("- the member chose low risk: only wait | backfill | features | acquire | pause may be proposed "
                     "— and regroup where the evidence below says the grouping is due"),
    "evidence_limits": "- the member's limits for the app: {lines}",
}
REGROUP_WORDS = {
    "option": "Group the items differently: {rule}",
    "title": "P34 cannot learn order sizes from this history — how should “{name}” go on?",
    "did": ("the items are grouped differently ({what}); the tables are rebuilt and fitted again — about one "
            "Assemble run — and the first portfolio after it waits for you"),
    "did_pending": "the new grouping ({what}) is applied when the change now under way is done",
    "did_same": "nothing changed — the items are grouped this way already",
    "failed": "the grouping was not changed: {why}",
    "evidence_head": "## Line items (how the units are grouped — the Instrument tab's rule)",
}
VARIANT_DID = ("the variant “{name}” was created with the data copied and started at Discover, where its robot records "
               "and builds its own instrument")
VARIANT_DID_FIRST = "; this business tries its first menu again in a week"
VARIANT_DID_GOES_ON = "; this business goes on as it is"
CONFIDENCE = ("high", "medium", "low")
WAIT_DAYS_MAX = 3
HISTORY_DELAYS_MIN = 2
HISTORY_STALLED = ("relabel", "acquire", "features")
HISTORY_COUNT_ROWS_MAX = 1_000_000
FINDING_MAX, PLAN_MAX, LINE_MAX, EVIDENCE_MAX = 600, 1500, 300, 8
LINE_ITEM_MIN, LINE_ITEM_MAX, LABEL_MAX = 40, 8000, 80
SOURCES_MAX = 8
BACKFILL_WORDS = {
    "option": "Collect the older evidence now",
    "option_gap": "Collect the older evidence now: up to {n} more menus with outcomes",
    "title": "Collect older evidence",
    "steer": ("The menus past the horizon without an outcome (research/INVESTIGATION.md's COVERAGE line, "
              "research/OUTCOME_AUDIT.md): {gap}."),
    "did_first": ("the robot asks the business's own sources for their earliest data and rebuilds the outcomes, then "
                  "the first menu is fitted again"),
    "did": ("the “Collect older evidence” robot asks the business's own sources for their earliest data and rebuilds "
            "the outcomes"),
    "busy": "a robot of the same kind is already at work — “Collect older evidence” was not started again",
}

db.register_schema("""
CREATE TABLE IF NOT EXISTS investigations (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  business_id TEXT NOT NULL,
  status TEXT NOT NULL DEFAULT 'running',
  trigger TEXT NOT NULL DEFAULT '',
  first_menu INTEGER NOT NULL DEFAULT 0,
  run_id TEXT,
  task_id INTEGER,
  report TEXT,
  options TEXT,
  answer TEXT NOT NULL DEFAULT '',
  answered_by TEXT NOT NULL DEFAULT '',
  direction TEXT NOT NULL DEFAULT '',
  action TEXT NOT NULL DEFAULT '',
  outcome TEXT NOT NULL DEFAULT '',
  empty_after INTEGER NOT NULL DEFAULT 0,
  created_at REAL NOT NULL,
  updated_at REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS investigations_business ON investigations(business_id, id);
""")
db.ensure_column("investigations", "kind", "TEXT NOT NULL DEFAULT ''")
db.ensure_column("investigations", "acted_at", "REAL")
STEP = "step"
STEP_TITLE = "Why does P34's deeper analysis refuse?"
STEP_WORDS = {
    "head": ("WHY DOES P34'S DEEPER ANALYSIS REFUSE THIS HISTORY? The steps before it trade; find what in the "
             "history's shape or size the deeper step cannot learn from."),
    "task": ("The tables are valid: find what in the history's shape or size P34's deeper step cannot learn from, "
             "and the best way on."),
    "fits": "P34's own words on the latest fits",
    "why_now": ("WHY NOW: {why}. The business goes on meanwhile; its fits use the answers of the steps that completed. "
                "In this investigation `wait` never stops the business: its menus go on with the answers of P34's "
                "quicker steps and the deeper step is tried again by itself — `wait_until` is the date you expect "
                "enough history for it."),
    "evidence_head": "# Why P34's deeper analysis refuses this history — the evidence ({at})",
    "direction_wait": "keep trading on P34's quicker steps while the history grows",
    "option_wait": "Keep trading on P34's quicker steps until {date}",
    "body_wait": "“{label}” stops nothing either: the menus go on with the answers of P34's quicker steps.",
    "did_wait": ("nothing stopped — the menus go on with the answers of P34's quicker steps; its deeper step {how}; the "
                 "investigation {expects}"),
    "did_wait_idle": ("nothing changed — the business is {status}; once it runs, its menus go on with the answers of "
                      "P34's quicker steps (the investigation {expects})"),
    "expects": "expects enough history for {it} by {date}",
    "expected": "expected enough history for {it} by {date}, and that date has passed",
    "how_held": ("{model} stays held and runs again by itself (the Menus tab's “P34 calculation budget” says "
                 "when)"),
    "how_asked": "is still asked on every fit",
}
_NO_TRADE_PARTS = ((re.compile(r"^WHY DOES P34 FIND NO PROFITABLE TRADE\?\s*"), ""),
                   (re.compile(r"P34's own words on\s+the empty fits"), STEP_WORDS["fits"]),
                   (re.compile(r"The tables are valid: find WHY nothing on\s+the menu is worth trading, and the best "
                               r"way on\."), STEP_WORDS["task"]))

HISTORY = "history"
HISTORY_TITLE = "How long should the fits be delayed?"
HISTORY_WORDS = {
    "head": ("HOW LONG SHOULD THE FITS BE DELAYED? P34's deeper analysis did not look at the latest menus: the history "
             "is too small for it. Nothing says that nothing pays — find when the history will be enough, and what "
             "would bring it sooner."),
    "task": ("The tables are valid: read how fast the history grows and when its outcomes arrive, and propose how "
             "long to delay the fits — a recommended delay and at least two other delays, each a real choice."),
    "fits": "P34's own words on the latest fits",
    "why_now": ("WHY NOW: {why}. Fit attempts are never given up — P34's models change and need less history with each "
                "release — but the data has to arrive: your direction is `wait` (`wait_until`: the recommended date, "
                "`wait_days`: at least two other delays in days), each delay judged by what the history holds then "
                "(research/INVESTIGATION.md projects it; check the horizon — outcomes arrive one horizon after their "
                "menu). Put what would bring outcomes sooner (`backfill`, a provider's sales data, a labelling fix) "
                "in `alternatives`. When the evidence has a COVERAGE line — menus past the horizon without an outcome "
                "— no delay gives them one: ask each source of the outcome evidence for its EARLIEST data (its start "
                "parameter at or before the history's first menu, never its default window); `backfill` (collect it "
                "now) then comes first, with `wait` and its delays among `alternatives` — or `wait` with "
                "`sources_checked` showing each source has nothing older. When the evidence says NO outcomes are "
                "arriving now (none added, or it stopped), a delay alone adds nothing: find why, put what makes them "
                "arrive first (`relabel`, `acquire` or `features`) and keep `wait` with its delays as an alternative. "
                "`pause` and `variant` are not open: P34's deeper analysis has not looked. What keeps history away "
                "from P34 — the business's rules, settings and the member's notes and decisions, counted in settled "
                "dates (P34 counts distinct T, never menus) — and the click paths to a fit are in "
                "research/HISTORY_RULES.md (`hcb history rules` counts them again)."),
    "evidence_head": "# How long to delay the fits — the evidence ({at})",
    "title": "P34 needs more history — how long should the fits of “{name}” be delayed?",
    "title_stalled": "P34 needs more history, and no outcomes are arriving — how should “{name}” go on?",
    "why": "Why the robot looked: {why}. Nothing says that nothing pays — P34's deeper analysis has not looked yet.",
    "keep": ("“{keep}” delays nothing: every menu is fitted as now. P34's models change and need less history with "
             "each release, so the fits go on by themselves after any delay you choose."),
    "framed": ("P34's deeper analysis did not look at the latest menus — the history is too small for it "
               "({trigger}). The investigation found: {finding} The member chose “{label}”. The plan: {plan} "
               "(research/INVESTIGATIONS.md has the record)."),
}
WAIT_WORDS = {
    "option": "Delay fits {days} day{s}, until {date}",
    "did": "the fits are delayed until {date} (its collectors go on); they start again by themselves then",
    "explain": "Fits delayed until {date} — the investigation: {finding}",
    "paused": "the business stays paused — switch it on to let it collect until {date}; its fits are delayed until then",
    "did_late": ("the date in that choice has passed, so its {days} day{s} count from today: the fits are delayed "
                 "until {date} (its collectors go on); they start again by themselves then"),
    "past": "the date in that choice ({date}) has passed — nothing is delayed, the menus go on as they are",
    "past_first": "the date in that choice ({date}) has passed — nothing is delayed, the next menu opens now",
    "past_paused": ("the business stays paused; the date in that choice ({date}) has passed, so nothing is delayed "
                    "once you switch it on"),
    "past_explain": "The date chosen for the next menu ({date}) has passed — the next menu opens now.",
    "past_notice": "“{name}”: the date you chose for the next menu ({date}) has passed — the next menu opens now.",
}
SELECTIVITY_WORDS = {
    "option": "Fit the coming menus at selectivity {cc}",
    "option_sweep": "Fit the coming menus at selectivity {cc} (P34's sweep: {n} pick{s} there)",
    "did": ("the supervisor's fits use selectivity {cc} until {until} (your “Fit now” is fitted as you ask there); "
            "a selection goes to you as any portfolio does"),
    "first": "The first menu is assembled and fitted again at selectivity {cc} — the member's choice.",
    "did_risk": ("the supervisor's fits use selectivity {cc} until you change it on the Risk tab (your “Fit now” is "
                 "fitted as you ask there); a selection goes to you as any portfolio does"),
}
GUARDS = {
    "pause_sweep": ("direction: `pause` is not open — {words}. P34 itself shows picks one setting away: choose "
                    "`selectivity` (fit there), or another direction with why not"),
    "history_main": ("direction: `wait` — P34's deeper analysis did not look at these menus (the history is too "
                     "small for it): propose how long to delay the fits; put anything that brings outcomes sooner "
                     "in `alternatives` (or `backfill` first, with `wait` and its delays among them)"),
    "history_gap": ("direction: `backfill` — menus past the horizon have no outcome (the evidence's COVERAGE line), "
                    "and no delay gives them one: collect their evidence now, with `wait` and its delays among "
                    "`alternatives` — or `wait` with `sources_checked`"),
    "gap": ("direction: `{d}` — the evidence's COVERAGE line shows {n} menus past the horizon without an outcome, "
            "which no delay gives one. Offer `backfill` (collect their evidence from the business's own sources now) — "
            "first, with `wait` and its delays among `alternatives` — or show in `sources_checked` that each source "
            "of the outcome evidence has nothing older: [{{source, request, earliest}}] — the request for its "
            "EARLIEST data (its start parameter at or before the history's first menu, never its default window) and "
            "the earliest date or tick it returned"),
    "sources": (f"sources_checked: 1–{SOURCES_MAX} entries {{source (2–80 characters), request (10–{LINE_MAX}: the "
                "request for the source's EARLIEST data, its start parameter included), earliest (1–80: the earliest "
                "date or tick it returned)}}"),
    "history_stalled": ("direction: `wait` — or, since no outcomes are arriving now, what makes them arrive first "
                        "(`relabel`, `acquire` or `features`) with `wait` and its delays among `alternatives`: the "
                        "member always gets the delays to choose from"),
    "history_closed": ("{where}direction: `{kind}` is not open in this investigation — P34's deeper analysis has not "
                       "looked, so nothing says this instrument does not pay"),
    "history_delays": (f"wait_days: at least {HISTORY_DELAYS_MIN} other delays in days (each 1–{WAIT_MAX_DAYS}, none the "
                       "recommended one) — the member chooses among them"),
    "risk_low": ("{where}direction: `{kind}` is not open — the member chose low risk: only wait | backfill | "
                 "features | acquire | pause | regroup may be proposed"),
    "regroup_off": "{where}direction: `regroup` is not open for this business — the line items' grouping is not relaxed here",
    "regroup_main": ("direction: `regroup` may come first only while the grouping is due (a large history whose lines "
                     "offer one unit — the evidence says so when it is): put it in `alternatives`, or choose another "
                     "direction"),
    "regroup_same": "{where}line_items: this is the grouping rule in force — `regroup` proposes another one",
    "regroup_failed": ("{where}line_items: this grouping rule failed before, or the member declined it "
                       "(research/RISK.md): never propose a step that failed the same way"),
    "regroup_none": ("{where}preview: deals_2q is 0 — this rule still gives no line with more than one unit to buy: "
                     "it would not help"),
    "risk_limit": ("{where}direction: `{kind}` at {to} is below what the member allows the app ({limit}): propose a "
                   "value inside the limit, or another direction"),
    "risk_limit_refs": "{where}direction: `reference` — the member does not allow the app to add reference history",
    "risk_failed": ("{where}direction: `{kind}` at {to} failed before, or the member declined it (research/RISK.md): "
                    "never propose a step that failed the same way"),
    "risk_infeasible": "{where}direction: `{kind}` at {to} is not open — {why}",
    "risk_same": "{where}direction: `{kind}` at {to} loosens nothing — the value in force is {now}",
    "risk_ref": "{where}reference_set: “{set}” is not a reference set this business holds and does not use",
}

EXAMPLE = {
    "finding": "Almost nothing in the history made money: 4 of 400 labelled rows are gains, and P34's own check found "
               "50 historical trades that lose money — at these prices the resale does not cover the 2% fee.",
    "evidence": ["P34 (naive): hit rate 0.3 < 0.6, 50 trades lose money",
                 "labels: 4 of 400 rows are gains",
                 "the check of skills/data-build.md holds on 10 rows: the reconstruction is right"],
    "direction": "variant",
    "plan": "Sell to the standing bids instead of buying the asks: the same items, bought below the bid only when a "
            "listing undercuts it; the data and collectors are copied.",
    "confidence": "medium",
    "cost": {"credits": 6, "money_usd": 0, "days": 14},
    "variant": {"label": "sell to bids", "line_item": "Buy a listing only when its ask is below the best standing bid "
                                                      "for the same item, and sell it to that bid at once."},
    "alternatives": [{"direction": "wait", "plan": "Two more weeks of sales history before the next fit.",
                      "why_not_first": "more of the same history shows the same losses", "wait_until": "2026-11-20",
                      "wait_days": [7, 30]}],
    "ruled_out": {"backfill": "every menu past the horizon has its outcome: there is no older evidence to collect",
                  "selectivity": "P34's sweep shows no pick at any selectivity",
                  "features": "the losses are in the prices, not in what tells rows apart",
                  "relabel": "the check holds: the outcomes are right", "acquire": "no provider has bid history",
                  "pause": "a variant is worth a try first",
                  "regroup": "the lines already offer several units: the grouping is not what holds P34 back",
                  "match": "no item match minimum is in force",
                  "reference": "the business holds no reference history"},
    "needs_own_trades": False,
}
RULES = [
    "finding: one or two sentences the member understands (≤ 600 characters)",
    "evidence: 1–8 short lines (≤ 300 characters each) — P34's words, counts from the tables",
    "direction: " + " | ".join(DIRECTIONS) + " — ONE",
    "plan: what happens next, concretely (≤ 1,500 characters)",
    "confidence: high | medium | low",
    "cost: {credits, money_usd, days} — numbers ≥ 0, the ones that apply",
    "wait → wait_until: the date (YYYY-MM-DD) there will be enough history, within 60 days — the recommended "
    "delay; wait_days: up to 3 other delays in days the member may choose instead (each 1–60, e.g. [3, 14, 30])",
    "selectivity → selectivity: the confidence correction for the coming fits (−1…1; lower = more picks, less sure) "
    "— from P34's confidence sweep in the evidence",
    "never `pause` or `variant` on the labels' average (share of gains, median, aggregate): P34 picks the few deals "
    "that pay — only on what its models said after they scored the menus",
    "backfill → plan: each source of the outcome evidence, the request that reaches its earliest data and the menus "
    "it would give outcomes — the business's own sources (a new provider is `acquire`)",
    "sources_checked: [{source, request, earliest}] — each source of the outcome evidence: the request for its "
    "EARLIEST data (its start parameter at or before the history's first menu, never its default window) and the "
    "earliest date or tick it returned. While the evidence's COVERAGE line shows menus past the horizon without an "
    "outcome, `wait` or `pause` needs it — or offer `backfill`",
    "acquire → provider: {name, url (http/https), price, what}",
    "variant → variant: {label (≤ 80 characters), line_item (40–8,000 characters: the new instrument's decision)}",
    "match → match_min: the least item match (0…1, lower than the one in force); reference → reference_set: a set the "
    "business holds and does not use (\"<set>@v<N>\") — `hcb risk show` has the values in force, the member's "
    "limits and what failed before; the app counts what P34 would be sent and refuses a step that sends too little. "
    "No direction keeps or drops outcomes by what they say: there is no evidence strength to lower",
    "regroup → line_items: the WHOLE new grouping rule (the instrument's line-items section; `hcb instrument lines "
    "check` validates it and prints its formula) and preview: the numbers tools/hcb_grouping.py `preview` gave for "
    "that rule (at least deals_2q and lines_per_menu_median) — only where the evidence says the grouping is due "
    "(a large history whose lines offer one unit); never a rule that failed before, never one whose preview still "
    "shows no line with two units; the member decides, the tables are then rebuilt with the kit",
    "alternatives: at most 2 — {direction, plan, why_not_first} plus that direction's own field",
    "ruled_out: every other direction → why not (`regroup` only while the evidence says the grouping is due)",
    "needs_own_trades: true when only our own trades could show the outcomes",
]



def _row(r: dict | None) -> dict | None:
    if not r:
        return None
    return {**r, "report": db.jload(r.get("report"), None), "options": db.jload(r.get("options"), []) or []}


def latest(bid: str) -> dict | None:
    return _row(db.q1("SELECT * FROM investigations WHERE business_id=? ORDER BY id DESC LIMIT 1", (bid,)))


def open_one(bid: str) -> dict | None:
    """The business's investigation still at work (its robot) or waiting for the member's answer."""
    return _row(db.q1("SELECT * FROM investigations WHERE business_id=? AND status IN ('running','asked') "
                      "ORDER BY id DESC LIMIT 1", (bid,)))


def history(bid: str, n: int = 20) -> list[dict]:
    return [_row(r) for r in db.q("SELECT * FROM investigations WHERE business_id=? ORDER BY id DESC LIMIT ?",
                                  (bid, n))]


def _set(iid: int, **kw: Any) -> None:
    for k in ("report", "options"):
        if k in kw and not isinstance(kw[k], str):
            kw[k] = db.jdump(kw[k])
    db.update("investigations", "id", iid, {**kw, "updated_at": time.time()})


def _utc(ts: float | None) -> str:
    return time.strftime("%Y-%m-%d %H:%M UTC", time.gmtime(float(ts))) if ts else ""



def _due(b: dict, now: float) -> str | None:
    """Why no investigation starts now — None when one may."""
    if not b.get("started") or b.get("status") != "running":
        return f"the business is {b.get('status')}"
    inv = open_one(b["id"])
    if inv and inv["status"] == "asked" and inv.get("task_id") and not db.q1(
            "SELECT 1 FROM tasks WHERE id=? AND status='open'", (inv["task_id"],)):
        _set(inv["id"], status="closed")
        inv = None
    if inv:
        return "an investigation is still open"
    last = latest(b["id"])
    if last:
        withdrawn = last["status"] == "closed" and not last.get("answer") and last.get("outcome") != "expired"
        gap = LOST_GAP_S if last["status"] == "no_report" or withdrawn or _still_nothing(b, last) else EVERY_S
        if now - float(last["created_at"]) < gap:
            return "one ran " + ("today" if gap == LOST_GAP_S else "this week")
    from . import orchestrator
    if any(r["role"] == ROLE for r in orchestrator.active_runs(b["id"], ("subtask",))):
        return "its robot is at work"
    if _label_review(b["id"]):
        return REVIEW_FIRST
    return None


def _still_nothing(b: dict, last: dict) -> bool:
    from . import menus
    return (last.get("status") == "acted" and not last.get("kind") and last.get("outcome") == "still_empty"
            and not menus.operating(b))


def not_due(b: dict, now: float | None = None) -> str | None:
    """Why no investigation may start for the business now (_due) — None when one may."""
    try:
        return _due(db.business(b["id"]) or b, now or time.time())
    except Exception as e:
        events.emit("error", f"reading whether an investigation is due failed: {type(e).__name__}: {e}",
                    business_id=b.get("id"))
        return "it cannot be told now"


def _label_review(bid: str) -> bool:
    return label_review(bid) is not None


def label_review(bid: str) -> dict | None:
    from . import label_issues, senior
    r = senior.review_at_work(bid)
    return r if r and senior.fix_of(r).get("trigger") in label_issues.LABEL_TRIGGERS else None


def start(b: dict, why: str, now: float | None = None, *, hold: bool = True, kind: str = "") -> bool:
    try:
        return _start(b, why, now, hold=hold, kind=kind)
    except Exception as e:
        events.emit("error", f"the investigation could not start: {type(e).__name__}: {e}", business_id=b.get("id"))
        return False


def _start(b: dict, why: str, now: float | None, *, hold: bool = True, kind: str = "") -> bool:
    from . import codex_runner, menus, orchestrator
    now = now or time.time()
    bid = b["id"]
    with db._write_lock:
        b = db.business(bid) or b
        if _due(b, now):
            return False
        first = not menus.operating(b) and hold
        iid = db.insert("investigations", {"business_id": bid, "status": "running", "trigger": why[:300],
                                           "first_menu": int(first), "kind": kind, "created_at": now,
                                           "updated_at": now})
    try:
        write_evidence(b, why, kind=kind)
    except Exception as e:
        events.emit("error", f"writing {EVIDENCE_FILE} failed: {type(e).__name__}: {e}", business_id=bid)
    rb = _risk_block(b)
    if kind == STEP:
        prompt = _step_prompt(STEP_WORDS["why_now"].format(why=why) + rb)
    elif kind == HISTORY:
        prompt = _step_prompt(HISTORY_WORDS["why_now"].format(why=why) + rb, HISTORY_WORDS)
    else:
        extra = f"WHY NOW: {why}." + (" The business is at its first menu: it waits for the member's answer."
                                      if first else " The business keeps running its menus meanwhile.")
        prompt = prompts.action_prompt(ROLE, None, extra + rb)
    rid = codex_runner.new_run(bid, kind="subtask", role=ROLE,
                               title=STEP_TITLE if kind == STEP else HISTORY_TITLE if kind == HISTORY else TITLE,
                               prompt=prompt, stage=b["stage"],
                               meta={"model_pin": MODEL, "investigation": iid}, runtime="hyperc")
    _set(iid, run_id=rid)
    if first:
        orchestrator.set_status(bid, "running", "investigating how long to delay the fits" if kind == HISTORY
                                else "investigating why P34 finds no profitable trade")
    events.emit("supervisor", f"{why} — a robot investigates why, and how to go on (#{iid})", business_id=bid,
                run_id=rid)
    db.notify(bid, "info", f"“{b['name']}”: {why}. A robot investigates why; you get one question on how to go "
                           "on" + (" — the first menu waits for it." if first else " — the menus go on meanwhile."))
    write_record(db.business(bid) or b)
    events.state(bid, "tasks")
    return True


def _risk_block(b: dict) -> str:
    try:
        if not b.get("risk_brief"):
            return ""
        from . import risk_step
        return prompts.risk_block(risk_step.context(b))
    except Exception:
        return ""


def _step_prompt(extra: str, words: dict | None = None) -> str:
    words = words or STEP_WORDS
    base = prompts.ACTION_PROMPTS.get(ROLE, "")
    for pat, key in zip((x[0] for x in _NO_TRADE_PARTS), ("", "fits", "task")):
        base = pat.sub(words[key] if key else "", base, count=1)
    return prompts.action_prompt(f"{words['head']} {base}", None, extra)


def continue_words(b: dict) -> str | None:
    """orchestrator.continue_business at the first menu: the investigation's robot is at work — nothing starts the menu loop beside it (Resume, the state review's idle fix, RUN switched on)."""
    from . import menus, orchestrator
    if b.get("stage") != "assemble" or menus.operating(b):
        return None
    inv = open_one(b["id"])
    if not inv or inv["status"] != "running" or not inv.get("first_menu"):
        return None
    if not any(r["role"] == ROLE for r in orchestrator.active_runs(b["id"], ("subtask",))):
        return None
    return "waits for the investigation of why P34 finds no profitable trade (its robot is at work)"


def after_run(b: dict, run: dict, inv: dict | None = None) -> None:
    """orchestrator._after_subtask: the investigation's robot ended (`inv`: the state review's lost one)."""
    inv = inv or _row(db.q1("SELECT * FROM investigations WHERE run_id=?", (run.get("id"),)))
    if not inv or inv["status"] != "running":
        return
    _set(inv["id"], status="no_report")
    events.emit("supervisor", f"the investigation #{inv['id']} ended without a report", business_id=b["id"],
                run_id=run.get("id") or None)
    b = db.business(b["id"]) or b
    if inv["first_menu"]:
        _first_menu_goes_on(b, "the investigation ended without a report")
    write_record(b)


def _first_menu_goes_on(b: dict, why: str, plan: str = "") -> str | None:
    from . import menus, orchestrator
    bid = b["id"]
    if b.get("stage") != "assemble" or menus.operating(b) or orchestrator.main_active(bid):
        return None
    if b.get("status") in ("needs_user", "running"):
        orchestrator.set_status(bid, "running")
    extra = orchestrator.features_task(b, orchestrator.latest_fit(bid))
    return orchestrator.queue_main(db.business(bid) or b, prompts.action_prompt(
        "add_features", None, (plan + "\n\n" if plan else "") + extra), title="More data & features", meta={"first_improvement": True})



def _put(b: dict, rel: str, text: str) -> None:
    from .menus import _put as put
    folder = pathlib.Path(b["folder"])
    if folder.is_dir():
        put(folder / rel, text)


DECLINE_LINE = ("{models} declined to trade ({parts}) — {hold}, not a data fault: this fit counted toward no "
                "investigation; prescribe no features, backfill or variant for it")
DECLINE_HOLDS = {"small_irregular": "a deliberate hold on a small, irregular history",
                 "small": "a deliberate hold on a small history",
                 "irregular": "a deliberate hold on an irregular history",
                 "abstained": "a deliberate hold (it abstained)", "gate": "a deliberate hold of its confidence gate"}


def _decline_parts(d: dict) -> list[str]:
    return [*(d.get("reasons") or []), *(["selector regime"] if d.get("irregular") else []),
            *(["calibration small"] if d.get("small") else [])]


def _decline_hold(d: dict) -> str:
    small, irregular = bool(d.get("small")), bool(d.get("irregular"))
    key = ("small_irregular" if small and irregular else "small" if small else "irregular" if irregular
           else "abstained" if set(d.get("reasons") or []) == {"abstained"} else "gate")
    return DECLINE_HOLDS[key]


def write_evidence(b: dict, why: str, *, kind: str = "") -> None:
    from . import fit_evidence, labels, p34
    bid = b["id"]
    at = _utc(time.time())
    out = [f"<!-- {prompts.GENERATED}; rewritten by the app for each investigation -->",
           STEP_WORDS["evidence_head"].format(at=at) if kind == STEP
           else HISTORY_WORDS["evidence_head"].format(at=at) if kind == HISTORY
           else f"# Why P34 finds no profitable trade — the evidence ({at})", "", f"Why now: {why}.", "",
           "## P34's own words on the latest fits (newest first)"]
    fits = db.q("SELECT id, status, engine, model, submitted_at, menu_id, error_code, result IS NOT NULL AS has FROM "
                "fits WHERE business_id=? AND status IN ('done','failed') ORDER BY submitted_at DESC LIMIT ?",
                (bid, EVIDENCE_FITS))
    seqs = {r["id"]: r["seq"] for r in db.q("SELECT id, seq FROM menus WHERE business_id=?", (bid,))}
    for f in fits:
        head = f"- {_utc(f['submitted_at'])} · fit {f['id'][:8]}" + (
            f" · menu #{seqs[f['menu_id']]}" if f.get("menu_id") in seqs else "") + f" · model {f['model'] or '?'}"
        if f["status"] == "failed":
            out.append(head + f" · failed ({f.get('error_code') or 'no code'})")
            continue
        n = db.q1("SELECT COUNT(*) n FROM fits f, json_each(f.result, '$.menu') j WHERE f.id=? AND json_valid(f.result) "
                  "AND j.type='object' AND COALESCE(json_extract(j.value, '$.qty'), 0) > 0", (f["id"],)) if f["has"] \
            else None
        out.append(head + f" · ended {p34.ended_by(f)} · {int((n or {}).get('n') or 0)} selected")
        out += [f"  - {w}" for w in p34.why_lines(f)]
        d = p34.declined(f, int((n or {}).get("n") or 0))
        if d:
            out.append("  - " + DECLINE_LINE.format(models=", ".join(d["models"]), parts=" · ".join(_decline_parts(d)),
                                                    hold=_decline_hold(d)))
        swept = fit_evidence.sweep_words(f)
        if swept:
            out.append(f"  - {swept}")
        t = fit_evidence.thin(f) if not int((n or {}).get("n") or 0) else None
        if t:
            out.append(f"  - {fit_evidence.thin_words(t)}")
    if not fits:
        out.append("- none")
    out += sweep_lines(b)
    from . import deep_step
    out += deep_step.evidence_lines(b)
    since = time.time() - 30 * DAY
    rate = db.q1("SELECT COUNT(*) n, SUM(CASE WHEN outcome='selected' THEN 1 ELSE 0 END) s FROM fit_attempts WHERE "
                 "business_id=? AND created_at>? AND outcome IN ('selected','no_selection','unfinished','waited')", (bid, since))
    out += ["", "## Selection in the last 30 days",
            f"- {int(rate['s'] or 0)} of {int(rate['n'] or 0)} answered fits selected something "
            "(FIT_ATTEMPTS.md has the models and selectivity tried)"]
    nofit = db.q("SELECT seq, closed_at, note FROM menus WHERE business_id=? AND status='no_trade' AND closed_at>? AND "
                 "json_valid(meta) AND json_extract(meta, '$.no_fit') IS NOT NULL ORDER BY seq DESC LIMIT ?",
                 (bid, since, EVIDENCE_FITS))
    if nofit:
        n_nofit = db.q1("SELECT COUNT(*) n FROM menus WHERE business_id=? AND status='no_trade' AND closed_at>? AND "
                        "json_valid(meta) AND json_extract(meta, '$.no_fit') IS NOT NULL", (bid, since))["n"]
        out += ["", f"## Menus the robot closed without a P34 fit ({int(n_nofit)} in the last 30 days; newest first)"]
        out += [f"- {_utc(r['closed_at'])} · menu #{r['seq']}: "
                + " ".join(str(r["note"] or "no reason given").split())[:300] for r in nofit]
    out += audit_lines(b)
    rep = labels.latest(bid)
    out += ["", "## Outcomes — the newest labels report" + (f" ({_utc(rep['at'])})" if rep else "")]
    if rep:
        doc = rep["doc"]
        c = doc.get("counts") or {}
        out.append(f"- {str(doc.get('summary') or '')[:400]}")
        out.append("- rows by class: " + " · ".join(f"{k} {int(c.get(k) or 0):,}" for k in
                                                   ("observed", "calculated", "speculated", "ours", "unstated",
                                                    "none")))
        for m in (doc.get("methods") or [])[:10]:
            out.append(f"- method {m.get('id')}: {m.get('class')}, {int(m.get('rows') or 0):,} rows, confidence "
                       f"{m.get('confidence') or '?'}")
        un = doc.get("unlabeled") or {}
        if un.get("reason"):
            out.append(f"- without an outcome: {str(un['reason'])[:300]}")
        old = next((r for r in labels.reports(bid, 26) if float(r["at"]) <= float(rep["at"]) - 6 * DAY), None)
        now_n, old_n = labels._labelled(c), labels._labelled((old or {}).get("doc", {}).get("counts")) if old else None
        if now_n is not None and old_n is not None and float(rep["at"]) > float(old["at"]):
            days = (float(rep["at"]) - float(old["at"])) / DAY
            out.append(f"- labelled rows: {now_n:,} now, {old_n:,} on {_utc(old['at'])[:10]} "
                       f"({(now_n - old_n) / days:,.0f} a day)")
        out.append("- the gains — rows with profit > 0 — are not counted here: count them per method in "
                   "data/menus.* as a NUMBER of deals (skills/no-trade.md) — their share of the labels, the median "
                   "and the aggregate decide nothing: P34 picks the few deals that pay")
    else:
        out.append("- no labels report yet")
    out += fit_evidence.projection_lines(b)
    if kind == HISTORY:
        try:
            from . import history_rules
            count = _menus_rows(b) <= HISTORY_COUNT_ROWS_MAX
            out += history_rules.evidence_lines(history_rules.write(b, history_rules.assess(b, count=count)))
            if not count:
                out.append("- what lifting each setting adds, in exact settled dates: not counted here (a history "
                           "this big would hold up every business while it is read) — run `hcb history rules` (it "
                           "counts as P34 counts and rewrites research/HISTORY_RULES.md)")
        except Exception as e:
            events.emit("error", f"assessing what keeps history out failed: {type(e).__name__}: {e}",
                        business_id=bid)
    out += risk_lines(b)
    out += grouping_lines(b)
    out += ["", "## Collectors"]
    cols = db.q("SELECT name, status, failures, last_at, last_exit FROM collectors WHERE business_id=? ORDER BY name",
                (bid,))
    out += [f"- {c['name']}: {c['status']}, last run {_utc(c['last_at']) or 'never'}"
            + (f" (exit {c['last_exit']})" if c["last_exit"] not in (None, 0) else "")
            + (f", {c['failures']} failures in a row" if c["failures"] else "") for c in cols] or ["- none"]
    n_inv = db.q1("SELECT COUNT(*) n FROM investigations WHERE business_id=?", (bid,))["n"]
    out += ["", "## Earlier investigations", f"- {RECORD_FILE} ({int(n_inv)} so far, this one included)", ""]
    _put(b, EVIDENCE_FILE, "\n".join(out))


def _menus_rows(b: dict) -> float:
    """data/menus' row count from its parquet footer (nothing else is read); a csv counts its lines."""
    try:
        from . import p34
        path = p34.table_path(b["folder"], "menus")
        if not path:
            return float("inf")
        if path.suffix == ".parquet":
            import pyarrow.parquet as pq
            return float(pq.ParquetFile(path).metadata.num_rows)
        if path.suffix == ".csv":
            with open(path, "rb") as f:
                return float(max(0, sum(1 for _ in f) - 1))
    except Exception:
        pass
    return float("inf")


def risk_lines(b: dict) -> list[str]:
    """The evidence's part on the risk strategy — the record in a line, the journal's tail and the rule; [] for a business with no version of it (its evidence stays as it was)."""
    try:
        if not b.get("risk_brief"):
            return []
        from . import risk, risk_journal, risk_ladder
        out = ["", RISK_WORDS["evidence_head"], f"- {risk.robot_line(b)}"]
        lv = risk.levers(b)
        if lv["mode"] == "low":
            out.append(RISK_WORDS["evidence_low"])
        elif lv["mode"] == "auto" and lv.get("limits"):
            out.append(RISK_WORDS["evidence_limits"].format(lines="; ".join(risk_ladder.limits_lines(lv["limits"]))))
        out += [f"- {ln}" for ln in risk_journal.tail(b["id"])]
        out.append(f"- {risk.WORDS['never_again']}")
        return out
    except Exception:
        return []


def grouping_lines(b: dict) -> list[str]:
    try:
        from . import grouping_relax
        said = grouping_relax.hint(b)
        return ["", REGROUP_WORDS["evidence_head"], f"- {said}"] if said else []
    except Exception:
        return []


def _regroup_rule(d: dict) -> tuple[dict | None, dict]:
    """A `regroup` direction's `line_items`, cleaned as the instrument would (line_items.clean): (the section | None, its report)."""
    try:
        from . import line_items
        sec, rep = line_items.clean(d.get("line_items"))
        return (sec if isinstance(sec, dict) and sec else None), (rep if isinstance(rep, dict) else {})
    except Exception as e:
        return None, {"status": "", "missing": [], "errors": [f"it could not be checked ({type(e).__name__})"]}


SWEEP_WORDS = {
    "head": "## P34's confidence sweep (what the portfolio would have been at other selectivities)",
    "none": ("- no result of the latest fits carried one: only a step that honours the selectivity writes it — a fit "
             "at a lower selectivity (`selectivity`) is then the only way to see what P34 would pick there"),
    "newest": "- newest, fit {fit} ({at}): {points}",
    "standing": "- {words}: `selectivity` {cc} is P34's own evidence that a fit there selects",
}


def sweep_lines(b: dict) -> list[str]:
    from . import fit_evidence
    out = ["", SWEEP_WORDS["head"]]
    try:
        d = fit_evidence.last_sweep(b)
        if not d:
            return out + [SWEEP_WORDS["none"]]
        pts = "; ".join(f"{fit_evidence._sel(x['correction'])}{' (applied)' if x['applied'] else ''}: {x['n']} "
                        f"pick{'' if x['n'] == 1 else 's'}" + (f", predicted {x['profit']:,.2f}" if x["n"] else "")
                        for x in d["points"])
        out.append(SWEEP_WORDS["newest"].format(fit=str(d.get("fit") or "?")[:8], at=_utc(d.get("at")), points=pts))
        low = fit_evidence.standing_lower(b)
        if low:
            out.append(SWEEP_WORDS["standing"].format(words=fit_evidence.standing_words(low),
                                                      cc=fit_evidence._sel(low["correction"])))
    except Exception as e:
        out.append(f"- could not be read ({type(e).__name__})")
    return out


AUDIT_WORDS = {
    "head": "## The outcome audit (measured by the app)",
    "not_measured": "- not measured: {why}",
    "none": "- no finding",
    "unread": "- could not be read ({what})",
    "file": "- the whole audit: {file} (per method: deals, sold / written off, winners, the split)",
}


def audit_lines(b: dict) -> list[str]:
    from . import outcome_audit
    out = ["", AUDIT_WORDS["head"]]
    try:
        st = outcome_audit.state(b)
        fs = outcome_audit.findings(b) if st["state"] == "measured" else []
        if st["state"] != "measured":
            out.append(AUDIT_WORDS["not_measured"].format(why=st["why"]))
        elif not fs:
            out.append(AUDIT_WORDS["none"])
        else:
            if not outcome_audit.profile_current(b):
                out.append(f"- {outcome_audit.WORDS['older']}")
            for x in fs[:AUDIT_FINDINGS_MAX]:
                out.append("- " + " ".join(outcome_audit._finding_line(x).split())[:600])
    except Exception as e:
        out.append(AUDIT_WORDS["unread"].format(what=type(e).__name__))
    out.append(AUDIT_WORDS["file"].format(file=outcome_audit.FILE))
    return out


def write_record(b: dict) -> None:
    """RECORD_FILE: every investigation of the business, newest first — the finding, what the member chose, what the app did and what followed."""
    rows = history(b["id"])
    out = [f"<!-- {prompts.GENERATED}; rewritten by the app — keep your own notes in another file -->",
           "# Investigations: why P34 found no profitable trade", "",
           "Each investigation, newest first: what the robot found, what the member chose and what followed. Never "
           "propose a direction that already failed the same way.", ""]
    for r in rows:
        rep = r.get("report") or {}
        out.append(f"## #{r['id']} — {_utc(r['created_at'])}" + (" · first menu" if r["first_menu"] else ""))
        out.append(f"- Why it ran: {r['trigger']}")
        if rep:
            out.append(f"- Finding: {rep.get('finding')}")
            alts = ", ".join(a.get("direction", "?") for a in rep.get("alternatives") or [])
            out.append(f"- Recommended: {rep.get('direction')} (confidence {rep.get('confidence')})"
                       + (f"; alternatives: {alts}" if alts else ""))
        elif r["status"] == "no_report":
            out.append("- No report: its robot ended without one")
        elif r["status"] == "running":
            out.append("- Its robot is at work")
        if r["answer"]:
            out.append(f"- The member chose: {r['answer']}" + (f" ({r['answered_by']})" if r["answered_by"] and
                                                               not caller.is_member(r["answered_by"]) else ""))
        elif r["status"] == "asked":
            out.append("- Waiting for the member's answer")
        if r["action"]:
            out.append(f"- What the app did: {r['action']}")
        out.append("- Outcome: " + {"selected": "P34 selected something again",
                                     "still_empty": f"still nothing selected {OUTCOME_MENUS} menus later",
                                     "answered": "P34's deeper step answered again",
                                     "still_thin": f"P34's deeper analysis still found the history too small "
                                                   f"{OUTCOME_MENUS} menus later",
                                     "still_refused": f"P34's deeper step still refused the history {OUTCOME_MENUS} "
                                                      "menus later"}.get(
            r["outcome"], "not known yet" if r["status"] == "acted" else "—"))
        out.append("")
    if not rows:
        out.append("No investigation yet.")
    try:
        _put(b, RECORD_FILE, "\n".join(out) + "\n")
    except OSError as e:
        events.emit("error", f"writing {RECORD_FILE} failed: {e}", business_id=b["id"])



def _text(v: Any, field: str, lo: int, hi: int, errs: list[str]) -> str:
    if not isinstance(v, str) or not (lo <= len(v.strip()) <= hi):
        errs.append(f"{field}: text of {lo}–{hi:,} characters")
        return ""
    return v.strip()


def _date(v: Any, field: str, errs: list[str], now: float) -> None:
    try:
        d = dt.datetime.fromisoformat(str(v).replace("Z", "+00:00"))
        ts = (d if d.tzinfo else d.replace(tzinfo=dt.timezone.utc)).timestamp()
    except (TypeError, ValueError):
        errs.append(f"{field}: a date YYYY-MM-DD")
        return
    if not now < ts <= now + WAIT_MAX_DAYS * DAY:
        errs.append(f"{field}: a date after today and within {WAIT_MAX_DAYS} days")


def _wait_days(d: dict) -> list[int]:
    """A `wait` direction's other delays in days (`wait_days`), as sent and valid: [] for none."""
    xs = d.get("wait_days")
    return [int(x) for x in xs] if isinstance(xs, list) and all(
        isinstance(x, int) and not isinstance(x, bool) and 1 <= x <= WAIT_MAX_DAYS for x in xs) else []


def _days_to(until: Any, now: float) -> int | None:
    """Whole days from `now` to the date `until` (YYYY-MM-DD, UTC), at least 1 — None for no date."""
    try:
        d = dt.datetime.fromisoformat(str(until)[:10]).replace(tzinfo=dt.timezone.utc).timestamp()
    except (TypeError, ValueError):
        return None
    return max(1, int(-(-(d - now) // DAY)))


def _direction_fields(d: dict, where: str, errs: list[str], now: float) -> None:
    kind = d.get("direction")
    if kind == "wait":
        _date(d.get("wait_until"), f"{where}wait_until", errs, now)
        if "wait_days" in d:
            xs, rec = d.get("wait_days"), _days_to(d.get("wait_until"), now)
            ok = _wait_days(d)
            if not isinstance(xs, list) or len(ok) != len(xs) or len(xs) > WAIT_DAYS_MAX or len(set(xs)) != len(xs) \
                    or (rec is not None and rec in xs):
                errs.append(f"{where}wait_days: at most {WAIT_DAYS_MAX} other delays in whole days, each 1–"
                            f"{WAIT_MAX_DAYS}, all different and none the recommended one")
    elif kind == "selectivity":
        v = d.get("selectivity")
        if isinstance(v, bool) or not isinstance(v, (int, float)) or not -1 <= v <= 1:
            errs.append(f"{where}selectivity: a number from -1 to 1 (P34's confidence correction; lower = more picks)")
    elif kind == "acquire":
        p = d.get("provider")
        if not isinstance(p, dict):
            errs.append(f"{where}provider: {{name, url, price, what}}")
        else:
            _text(p.get("name"), f"{where}provider.name", 2, 80, errs)
            if not re.match(r"^https?://\S+$", str(p.get("url") or "")):
                errs.append(f"{where}provider.url: an http(s) link")
            _text(p.get("price"), f"{where}provider.price", 1, 120, errs)
            _text(p.get("what"), f"{where}provider.what", 10, LINE_MAX, errs)
    elif kind == "variant":
        v = d.get("variant")
        if not isinstance(v, dict):
            errs.append(f"{where}variant: {{label, line_item}}")
        else:
            _text(v.get("label"), f"{where}variant.label", 2, LABEL_MAX, errs)
            _text(v.get("line_item"), f"{where}variant.line_item", LINE_ITEM_MIN, LINE_ITEM_MAX, errs)
    elif kind == "match":
        v = d.get("match_min")
        if isinstance(v, bool) or not isinstance(v, (int, float)) or not 0 <= v <= 1:
            errs.append(f"{where}match_min: a number from 0 to 1, lower than the value in force (`hcb risk show`)")
    elif kind == "reference":
        v = d.get("reference_set")
        if not isinstance(v, str) or not re.match(r"^[a-z0-9][a-z0-9-]{0,79}@v\d{1,5}$", v):
            errs.append(f"{where}reference_set: a reference set the business holds, as \"<set>@v<N>\"")
    elif kind == REGROUP:
        sec, rep = _regroup_rule(d)
        if sec is None or rep.get("status") != "complete":
            said = "; ".join([*(str(x) for x in rep.get("errors") or []),
                              *(f"missing: {m}" for m in rep.get("missing") or [])])[:400]
            errs.append(f"{where}line_items: the whole new grouping rule, complete (`hcb instrument lines check`)"
                        + (f" — {said}" if said else ""))
        pv = d.get("preview")
        if not isinstance(pv, dict) or len(pv) > 40 or any(
                isinstance(pv.get(k), bool) or not isinstance(pv.get(k), (int, float)) or pv[k] != pv[k] or pv[k] < 0
                for k in ("deals_2q", "lines_per_menu_median")):
            errs.append(f"{where}preview: the numbers tools/hcb_grouping.py `preview` gave for that rule — at least "
                        "deals_2q and lines_per_menu_median")


def _facts(b: dict, inv: dict | None) -> dict:
    out: dict[str, Any] = {"kind": (inv or {}).get("kind") or "", "sweep": None, "arriving": None, "risk": {},
                           "gap": None}
    try:
        from . import risk_ladder
        out["risk"] = risk_ladder.facts(b)
    except Exception:
        pass
    try:
        from . import grouping_relax
        out["grouping"] = grouping_relax.facts(b)
    except Exception:
        pass
    try:
        from . import fit_evidence
        out["sweep"] = fit_evidence.standing_lower(b)
        out["gap"] = fit_evidence.coverage_gap(b)
        if out["kind"] == HISTORY:
            out["arriving"] = fit_evidence.projection(b, ()).get("arriving")
    except Exception:
        pass
    return out


def _sources_ok(v: Any) -> bool:
    if not isinstance(v, list) or not 1 <= len(v) <= SOURCES_MAX:
        return False
    for x in v:
        if not isinstance(x, dict) or set(x) - {"source", "request", "earliest"}:
            return False
        for k, lo, hi in (("source", 2, 80), ("request", 10, LINE_MAX), ("earliest", 1, 80)):
            if not isinstance(x.get(k), str) or not lo <= len(x[k].strip()) <= hi:
                return False
    return True


def validate(doc: Any, now: float | None = None, facts: dict | None = None) -> list[str]:
    """Every problem of a report at once ([] = valid)."""
    now = now or time.time()
    if not isinstance(doc, dict):
        return ["the report is a JSON object (`hcb investigate schema`)"]
    errs: list[str] = []
    known = {"finding", "evidence", "direction", "plan", "confidence", "cost", "wait_until", "wait_days",
             "selectivity", "provider", "variant", "alternatives", "ruled_out", "needs_own_trades",
             "match_min", "reference_set", "line_items", "preview", "sources_checked"}
    errs += [f"unknown field {k!r}" for k in doc if k not in known]
    _text(doc.get("finding"), "finding", 20, FINDING_MAX, errs)
    ev = doc.get("evidence")
    if not isinstance(ev, list) or not 1 <= len(ev) <= EVIDENCE_MAX \
            or not all(isinstance(x, str) and 3 <= len(x.strip()) <= LINE_MAX for x in ev):
        errs.append(f"evidence: 1–{EVIDENCE_MAX} lines of at most {LINE_MAX} characters")
    main = doc.get("direction")
    if main not in DIRECTIONS:
        errs.append("direction: " + " | ".join(DIRECTIONS))
    _text(doc.get("plan"), "plan", 20, PLAN_MAX, errs)
    if doc.get("confidence") not in CONFIDENCE:
        errs.append("confidence: high | medium | low")
    cost = doc.get("cost")
    if not isinstance(cost, dict) or not cost or any(k not in ("credits", "money_usd", "days") for k in cost) \
            or not all(isinstance(v, (int, float)) and not isinstance(v, bool) and v >= 0 for v in cost.values()):
        errs.append("cost: {credits, money_usd, days} — numbers ≥ 0, the ones that apply")
    _direction_fields(doc, "", errs, now)
    alts = doc.get("alternatives") or []
    if not isinstance(alts, list) or len(alts) > 2:
        errs.append("alternatives: at most 2")
        alts = []
    seen = {main}
    for i, a in enumerate(alts):
        where = f"alternatives[{i}]."
        if not isinstance(a, dict):
            errs.append(f"alternatives[{i}]: {{direction, plan, why_not_first}}")
            continue
        if a.get("direction") not in DIRECTIONS or a.get("direction") in seen:
            errs.append(f"{where}direction: another of " + " | ".join(DIRECTIONS))
        seen.add(a.get("direction"))
        _text(a.get("plan"), f"{where}plan", 20, PLAN_MAX, errs)
        _text(a.get("why_not_first"), f"{where}why_not_first", 5, LINE_MAX, errs)
        _direction_fields(a, where, errs, now)
    ruled = doc.get("ruled_out")
    risk_on = bool(((facts or {}).get("risk") or {}).get("enabled"))
    gx = (facts or {}).get("grouping") if isinstance((facts or {}).get("grouping"), dict) else {}
    regroup_due = bool(gx.get("enabled") and gx.get("due"))
    rest = [d for d in DIRECTIONS if d not in seen and (risk_on or d not in RISK_DIRECTIONS)
            and (regroup_due or d != REGROUP)]
    if not isinstance(ruled, dict):
        errs.append("ruled_out: {direction: why not} for " + ", ".join(rest))
    else:
        missing = [d for d in rest if not (isinstance(ruled.get(d), str) and len(ruled[d].strip()) >= 5)]
        if missing:
            errs.append("ruled_out: why not " + ", ".join(missing))
    if "needs_own_trades" in doc and not isinstance(doc["needs_own_trades"], bool):
        errs.append("needs_own_trades: true | false")
    sources_ok = _sources_ok(doc.get("sources_checked"))
    if "sources_checked" in doc and not sources_ok:
        errs.append(GUARDS["sources"])
    facts = facts or {}
    gap = facts.get("gap") if isinstance(facts.get("gap"), dict) else None
    if facts.get("kind") == HISTORY:
        waits = [d for d in [doc] + [a for a in alts if isinstance(a, dict)] if d.get("direction") == "wait"]
        first_ok = main == "wait" or (main == REGROUP and regroup_due) or (waits and (
            main in ("backfill", *RISK_DIRECTIONS) or (facts.get("arriving") is False and main in HISTORY_STALLED)))
        if main in DIRECTIONS and not first_ok:
            errs.append(GUARDS["history_gap" if gap else "history_stalled" if facts.get("arriving") is False
                               else "history_main"])
        elif waits and len(_wait_days(waits[0])) < HISTORY_DELAYS_MIN:
            errs.append(GUARDS["history_delays"])
        for where, d in [("", doc)] + [(f"alternatives[{i}].", a) for i, a in enumerate(alts) if isinstance(a, dict)]:
            if d.get("direction") in ("pause", "variant"):
                errs.append(GUARDS["history_closed"].format(where=where, kind=d["direction"]))
    offered = {main} | {a.get("direction") for a in alts if isinstance(a, dict)}
    if gap and not sources_ok and main in DIRECTIONS and (main in ("wait", "pause") or "backfill" not in offered) \
            and not (main == "pause" and facts.get("kind") == HISTORY):
        errs.append(GUARDS["gap"].format(d=main, n=f"{int(gap.get('menus') or 0):,}"))
    low = facts.get("sweep")
    if main == "pause" and isinstance(low, dict):
        from . import fit_evidence
        errs.append(GUARDS["pause_sweep"].format(words=fit_evidence.standing_words(low)))
    if "grouping" in facts:
        for where, d in [("", doc)] + [(f"alternatives[{i}].", a) for i, a in enumerate(alts) if isinstance(a, dict)]:
            if d.get("direction") != REGROUP:
                continue
            if not gx.get("enabled"):
                errs.append(GUARDS["regroup_off"].format(where=where))
                continue
            if not where and not regroup_due:
                errs.append(GUARDS["regroup_main"])
            sec, _rep = _regroup_rule(d)
            if sec is not None:
                try:
                    from . import line_items
                    fp = line_items.fingerprint(sec)
                except Exception:
                    fp = ""
                if fp and fp == gx.get("current"):
                    errs.append(GUARDS["regroup_same"].format(where=where))
                elif fp and fp in (gx.get("failed") or []):
                    errs.append(GUARDS["regroup_failed"].format(where=where))
            pv = d.get("preview")
            if isinstance(pv, dict) and isinstance(pv.get("deals_2q"), (int, float)) and not pv["deals_2q"]:
                errs.append(GUARDS["regroup_none"].format(where=where))
    if facts.get("risk"):
        try:
            from . import risk_ladder
            errs += risk_ladder.guard_errors(doc, facts["risk"], facts.get("risk_checks"))
        except Exception:
            pass
    return errs


def _delay_label(days: int, date: str, at: dict | None = None) -> str:
    from . import fit_evidence
    base = WAIT_WORDS["option"].format(days=days, s="" if days == 1 else "s", date=date)
    said = fit_evidence.projected_words(at)
    if said and len(base) + len(said) + 2 <= 104:
        return f"{base}: {said}"
    return f"{base}: {fit_evidence.FLAT.rstrip(' —')}" if said and (at or {}).get("flat") else base


def _wait_options(b: dict, d: dict, at: str, now: float) -> list[dict]:
    from . import fit_evidence
    rec = _days_to(d.get("wait_until"), now) or 1
    delays = [(rec, str(d["wait_until"])[:10])] + [
        (n, time.strftime("%Y-%m-%d", time.gmtime(now + n * DAY))) for n in sorted(_wait_days(d)) if n != rec]
    proj = fit_evidence.projection(b, [n for n, _ in delays], now).get("at") or {}
    return [{"label": _delay_label(n, date, proj.get(n)), "direction": "wait", "at": at, "days": n, "until": date}
            for n, date in delays]


def _option(d: dict, inv_kind: str = "", facts: dict | None = None) -> str:
    kind = d["direction"]
    if kind == "wait":
        if inv_kind == STEP:
            return STEP_WORDS["option_wait"].format(date=str(d["wait_until"])[:10])
        days = _days_to(d.get("wait_until"), time.time()) or 1
        return WAIT_WORDS["option"].format(days=days, s="" if days == 1 else "s", date=str(d["wait_until"])[:10])
    if kind == "selectivity":
        from . import fit_evidence
        cc, low = fit_evidence._sel(d["selectivity"]), (facts or {}).get("sweep")
        if isinstance(low, dict) and abs(float(low["correction"]) - float(d["selectivity"])) < 1e-9:
            return SELECTIVITY_WORDS["option_sweep"].format(cc=cc, n=int(low["n"]),
                                                            s="" if int(low["n"]) == 1 else "s")
        return SELECTIVITY_WORDS["option"].format(cc=cc)
    if kind == "acquire":
        p = d["provider"]
        return f"Buy data from {p['name'].strip()} ({p['price'].strip()})"[:120]
    if kind == "backfill":
        gap = (facts or {}).get("gap")
        return (BACKFILL_WORDS["option_gap"].format(n=f"{int(gap['menus']):,}") if isinstance(gap, dict)
                and gap.get("menus") else BACKFILL_WORDS["option"])
    if kind == "variant":
        return f"Try a variant: {d['variant']['label'].strip()}"[:120]
    if kind in RISK_DIRECTIONS:
        return RISK_WORDS[f"option_{kind}"].format(v=_plain_num(d.get(f"{kind}_min")),
                                                   set=str(d.get("reference_set") or ""))[:120]
    if kind == REGROUP:
        rule = ""
        try:
            from . import line_items
            rule = line_items.summary(_regroup_rule(d)[0])
        except Exception:
            rule = ""
        return REGROUP_WORDS["option"].format(rule=rule or "another rule")[:120]
    return {"features": "Add features and external data", "relabel": "Relabel past outcomes with another method",
            "pause": "Pause the business"}[kind]


def _plain_num(v: Any) -> str:
    try:
        return f"{float(v):g}"
    except (TypeError, ValueError):
        return ""


def _question(b: dict, inv: dict, rep: dict) -> tuple[str, str, list[dict]]:
    """(title, body, options) of the member's question from a valid report."""
    ik = inv.get("kind") or ""

    def says(d: str) -> str:
        return STEP_WORDS["direction_wait"] if ik == STEP and d == "wait" else DIRECTION_WORDS[d]
    now, facts = time.time(), _facts(b, inv)

    def options(d: dict, at: str) -> list[dict]:
        if d["direction"] == "wait" and ik != STEP:
            return _wait_options(b, d, at, now)
        return [{"label": _option(d, ik, facts), "direction": d["direction"], "at": at}]
    opts = options(rep, "main")
    opts[0]["label"] += " (recommended)"
    for i, a in enumerate(rep.get("alternatives") or []):
        opts += options(a, f"alt{i}")
    opts.append({"label": KEEP, "direction": "keep", "at": "keep"})
    if not any(o["direction"] == "pause" for o in opts):
        opts.append({"label": _option({"direction": "pause"}), "direction": "pause", "at": "pause"})
    cost = rep.get("cost") or {}
    costs = ", ".join(x for x in (f"about {cost['credits']:g} credits" if cost.get("credits") else "",
                                  f"${cost['money_usd']:g}" if cost.get("money_usd") else "",
                                  f"{cost['days']:g} days" if cost.get("days") else "") if x)
    lines = [HISTORY_WORDS["why"].format(why=inv["trigger"]) if ik == HISTORY
             else f"Why the robot looked: {inv['trigger']}.", "", f"What it found: {rep['finding']}", ""]
    lines += [f"- {e}" for e in rep["evidence"]]
    lines += ["", f"It recommends to {says(rep['direction'])} — {rep['plan']}"
              + (f" ({costs}; confidence {rep['confidence']})" if costs else f" (confidence {rep['confidence']})")]
    for a in rep.get("alternatives") or []:
        lines.append(f"Or {says(a['direction'])}: {a['plan']} — not first because {a['why_not_first']}")
    for d in [rep, *(rep.get("alternatives") or [])]:
        if d.get("direction") == REGROUP:
            try:
                from . import grouping_relax
                said = grouping_relax.report_words(d.get("preview"))
                if said:
                    lines.append(said)
            except Exception:
                pass
    if rep.get("needs_own_trades"):
        lines.append("It also says only the business's own trades could show these outcomes.")
    lines += ["", f"“{KEEP}” changes nothing" + (": the first menu goes on with one more pass of data and features; "
                                                  "if P34 selects nothing again it waits for its history to grow."
                                                  if inv["first_menu"] else ": the menus go on as they are.")]
    wait = next((o for o in opts if o["direction"] == "wait"), None)
    if ik == STEP and wait:
        lines.append(STEP_WORDS["body_wait"].format(label=wait["label"].removesuffix(" (recommended)")))
    if ik != STEP and wait:
        from . import fit_evidence
        p = fit_evidence.projection(b, (), now)
        lines.append("A delay stops the menus and their fits until its date — collection goes on, and the fits start "
                     "again by themselves then. "
                     + ("What each delay adds counts the menus that reach their horizon by then, by their own dates "
                        "— if their outcomes are built as before; not a promise." if p.get("basis") == "schedule"
                        else "What each delay is projected to add is a straight line from the growth measured, not a "
                             "promise."))
        if p.get("gap"):
            lines.append(f"No delay adds the {int(p['gap']['menus']):,} menus that are past their horizon without an "
                         "outcome: only collecting their evidence does.")
    if ik == HISTORY:
        lines.append(HISTORY_WORDS["keep"].format(keep=KEEP))
    title = (f"P34's deeper analysis refuses this history — how should “{b['name']}” go on?" if ik == STEP
             else REGROUP_WORDS["title"].format(name=b["name"]) if rep["direction"] == REGROUP
             else HISTORY_WORDS["title" if rep["direction"] == "wait" else "title_stalled"].format(name=b["name"])
             if ik == HISTORY else f"No profitable trade found — how should “{b['name']}” go on?")
    return title, "\n".join(lines), opts


def _cmd_schema(ctx, body):
    return {"example": EXAMPLE, "rules": RULES, "directions": DIRECTION_WORDS}


def _cmd_report(ctx, body):
    from .agent_api import Bad, _b, _emit
    from . import menus, orchestrator
    b = _b(ctx)
    run = db.q1("SELECT id, role FROM runs WHERE id=?", (ctx.get("run_id"),)) if ctx.get("run_id") else None
    inv = _row(db.q1("SELECT * FROM investigations WHERE run_id=?", (run["id"],))) if run else None
    if not run or (run["role"] or "") != ROLE or not inv:
        raise Bad("only the investigation's robot files this report (it runs when P34 found no profitable trade)")
    if inv["status"] != "running":
        raise Bad(f"this investigation is already reported (#{inv['id']}: {inv['status']}) — end with `hcb done`")
    doc = (body or {}).get("doc")
    facts = _facts(db.business(b["id"]) or b, inv)
    errs = validate(doc, facts=facts)
    if not errs and isinstance(doc, dict) and any(isinstance(d, dict) and d.get("direction") in RISK_DIRECTIONS
                                                 for d in [doc, *(doc.get("alternatives") or [])]):
        from . import risk_ladder
        facts["risk_checks"] = risk_ladder.check_directions(db.business(b["id"]) or b, doc)
        errs = validate(doc, facts=facts)
    if errs:
        _emit(ctx, "error", "investigation report rejected:\n" + "\n".join(errs[:20]))
        raise Bad(errs)
    b = db.business(b["id"]) or b
    if inv["first_menu"] and menus.operating(b):
        inv = {**inv, "first_menu": 0}
    title, text, opts = _question(b, inv, doc)
    now = time.time()
    tid = db.insert("tasks", {"business_id": b["id"], "list": "question", "title": title, "body": text,
                              "options": db.jdump([o["label"] for o in opts]), "links": db.jdump([]),
                              "owner": "user", "status": "open", "created_by": "supervisor", "category": CATEGORY,
                              "ref": "" if inv["first_menu"] else f"investigation:{inv['id']}",
                              "holds": "robot" if inv["first_menu"] else "nothing", "created_at": now,
                              "updated_at": now})
    _set(inv["id"], status="asked", report=doc, options=opts, task_id=tid, first_menu=inv["first_menu"])
    if inv["first_menu"] and b["status"] == "running":
        orchestrator.set_status(b["id"], "needs_user", f"waiting for your answer: {title}")
    db.notify(b["id"], "warn" if inv["first_menu"] else "info",
              f"“{b['name']}”: {doc['finding'][:300]} — choose how it goes on (question #{tid}).", task_id=tid)
    events.emit("supervisor", f"question #{tid}: {title}", business_id=b["id"], run_id=run["id"])
    events.state(b["id"], "tasks")
    write_record(db.business(b["id"]) or b)
    _emit(ctx, "tool", f"investigation #{inv['id']}: {doc['direction']} — question #{tid} for the member")
    return {"ok": True, "id": inv["id"], "question": tid,
            "note": "Recorded — the member chooses how the business goes on. End your run with `hcb done --summary …`."}


REFUSED_COMMANDS = ("p34_fit", "p34_diagnose", "p34_budget", "escalate", "trade_propose", "trade_commit", "trade_cart",
                    "portfolio_monitor", "position_upsert", "position_source_add", "menu_ready", "menu_no_trade",
                    "menu_fail", "menu_reassemble", "menu_phase", "schedule_set", "line_item_set", "cadence_recommend",
                    "market_publish", "subtask_spawn", "projection_report", "estimate_report", "funnel_report",
                    "applicability_report", "scheme_report", "description_send", "description_propose", "param_set",
                    "labels_report", "labels_deeper", "ask", "collector_add", "collector_remove", "monitor_add",
                    "monitor_remove", "vault_request", "checklist_add", "ugs_call", "ugs_spend", "data_version",
                    "p34_context", "audit_watch", "audit_unwatch", "instrument_set", "instrument_lines_set",
                    "instrument_competition_set", "instrument_bounds_set", "instrument_regroup_none",
                    "instrument_proposal_withdraw", "instrument_discrepancy_withdraw",
                    "groups_review",
                    "costs_set",
                    "costs_rebuilt",
                    "exit_plan", "exit_gate", "exit_test", "exit_record", "exit_discover", "exit_retro",
                    "image_create", "image_edit", "image_cutout", "image_fetch", "source_text", "rights_draft",
                    "rights_request", "listing_set",
                    "risk_paths", "risk_propose", "risk_rebuilt", "recon_score",
                    "process_set", "process_channel", "process_design", "process_verdict", "process_way",
                  "process_tried", "process_done",
                    "process_partner", "process_choose", "process_test", "process_report", "process_ask",
                    "process_result", "process_adjust", "process_entry", "process_statement", "process_mail",
                    "process_issue", "process_judged", "process_reviewed", "process_variant",
                    "login_propose", "login_verify", "login_run")


def command_refusal(cmd: str, body: Any, ctx: dict) -> str | None:
    """Why a robot's `hcb` command is refused because it is the investigation's robot (agent_api.agent_call)."""
    if cmd not in REFUSED_COMMANDS or not ctx.get("run_id"):
        return None
    r = db.q1("SELECT role FROM runs WHERE id=?", (ctx["run_id"],))
    if r and (r["role"] or "") == ROLE:
        return (f"the “{TITLE}” robot only investigates: `hcb {cmd.replace('_', ' ')}` is not its — put what you "
                "would do in your report (`hcb investigate report`); the app asks the member and acts on the answer")
    return None


def register_agent_commands() -> None:
    """`hcb investigate schema | report` (app.py calls it once, after every module is imported)."""
    from .agent_api import handler
    for name, fn in (("investigate_schema", _cmd_schema), ("investigate_report", _cmd_report)):
        handler(name)(fn)



def _chosen(inv: dict, answer: str) -> dict | None:
    a = " ".join(str(answer or "").split()).lower()
    for o in inv["options"]:
        if a == " ".join(o["label"].split()).lower():
            return o
    return None


def _spec(rep: dict, at: str) -> dict:
    """The report's direction an option stands for (its plan and its own fields)."""
    if at == "main":
        return rep
    if at.startswith("alt"):
        return (rep.get("alternatives") or [])[int(at[3:])]
    return {"direction": at, "plan": ""}


def _wait_date(inv: dict, opt: dict) -> str:
    try:
        return str(opt.get("until") or _spec(inv.get("report") or {}, opt["at"]).get("wait_until") or "")[:10]
    except (KeyError, IndexError, TypeError, ValueError, AttributeError):
        return ""


def _date_passed(date: str, now: float) -> bool:
    """A wait until this date (its first minute, UTC — enter_waiting_data's retry) would be over already."""
    try:
        return dt.datetime.fromisoformat(date).replace(tzinfo=dt.timezone.utc).timestamp() <= now
    except (TypeError, ValueError):
        return False


def _framed(b: dict, inv: dict, spec: dict, label: str) -> str:
    rep = inv["report"] or {}
    if inv.get("kind") == HISTORY:
        return HISTORY_WORDS["framed"].format(trigger=inv["trigger"], finding=rep.get("finding"), label=label,
                                              plan=spec.get("plan") or "—")
    if inv.get("kind") == STEP:
        return (f"P34's deeper analysis refused this history again ({inv['trigger']}). The investigation found: "
                f"{rep.get('finding')} The member chose “{label}”. The plan: {spec.get('plan') or '—'} "
                f"(research/INVESTIGATIONS.md has the record).")
    return (f"No profitable trade was found again ({inv['trigger']}). The investigation found: "
            f"{rep.get('finding')} The member chose “{label}”. The plan: {spec.get('plan') or '—'} "
            f"(research/INVESTIGATIONS.md has the record).")


def _act(b: dict, inv: dict, opt: dict, who: str) -> str:
    """Start what the member chose."""
    from . import contract, labels, menus, orchestrator, p34_columns
    bid = b["id"]
    spec = _spec(inv["report"] or {}, opt["at"])
    kind = opt["direction"]
    first = bool(inv["first_menu"]) and not menus.operating(b)
    framed = _framed(b, inv, spec, opt["label"])
    if kind == "keep":
        if first:
            _first_menu_goes_on(b, "the member keeps going")
            return ("nothing changed — the first menu goes on with one more pass of data and features (it waits for "
                    "its history to grow if P34 selects nothing again)")
        return "nothing changed — the menus go on as they are"
    if kind == "pause":
        orchestrator.pause(bid, who=who)
        return "the business is paused"
    if kind == "wait" and inv.get("kind") == STEP:
        return _step_wait(b, inv, spec)
    if kind == "wait":
        date, days, now = str(opt.get("until") or spec["wait_until"])[:10], int(opt.get("days") or 0), time.time()
        late = _date_passed(date, now)
        over = late and not days
        if late and days:
            date = time.strftime("%Y-%m-%d", time.gmtime(now + days * DAY))
        cur = db.business(bid) or b
        if cur.get("status") == "paused":
            return WAIT_WORDS["past_paused" if over else "paused"].format(date=date)
        if cur.get("status") == "escalated":
            orchestrator.release_escalation(cur, "the member answered the investigation's question" if over
                                            else "the member chose to delay the fits for more history")
        if over:
            return _wait_is_past(b, date, first)
        until = dt.datetime.fromisoformat(date).replace(tzinfo=dt.timezone.utc).timestamp()
        orchestrator.enter_waiting_data(db.business(bid) or b, WAIT_WORDS["explain"].format(
            date=date, finding=(inv["report"] or {}).get("finding", "")[:300]),
            reason="waiting_data", retry=(until, "the delay the member chose"))
        return WAIT_WORDS["did_late" if late else "did"].format(date=date, days=days, s="" if days == 1 else "s")
    if kind in RISK_DIRECTIONS:
        return _risk_act(b, inv, spec, who, first)
    if kind == REMOVED_DIRECTION:
        if first:
            _first_menu_goes_on(b, "the least evidence strength was removed")
        return RISK_WORDS["removed"]
    if kind == REGROUP:
        return _regroup_act(b, inv, spec, who, first)
    if kind == "selectivity":
        from . import fit_evidence
        cc, now = float(spec["selectivity"]), time.time()
        until = now + orchestrator.FIT_SELECTIVITY_S
        kept = _selectivity_in_record(b, inv, cc, who)
        if kept is None:
            db.merge_meta(bid, fit_selectivity={"cc": cc, "at": now, "until": until, "by": who,
                                                "investigation": inv["id"]})
        else:
            cc = kept
        said = fit_evidence._sel(cc)
        if first:
            orchestrator.enter_waiting_data(db.business(bid) or b, SELECTIVITY_WORDS["first"].format(cc=said),
                                            reason="waiting_data",
                                            retry=(now + 120, "the member chose a selectivity"))
        if kept is not None:
            return SELECTIVITY_WORDS["did_risk"].format(cc=said)
        return SELECTIVITY_WORDS["did"].format(cc=said, until=time.strftime("%Y-%m-%d", time.gmtime(until)))
    if kind == "features":
        if first:
            orchestrator.set_status(bid, "running")
            orchestrator.queue_main(db.business(bid) or b,
                                    prompts.action_prompt("add_features", None, p34_columns.with_report(b, framed)),
                                    title="More data & features", meta={"first_improvement": True})
            return "the robot adds features and external data (the plan), then the first menu is fitted again"
        role = orchestrator.job_role("add_features")
        rid = orchestrator.queue_subtask(b, role, orchestrator.ACTION_TITLES["add_features"], prompts.action_prompt(
            "add_features", None, p34_columns.with_report(b, framed, role)), member=True)
        return ("the “More features” robot adds features and external data (the plan)" if rid else
                "a “More features” robot is already at work — it was not started again")
    if kind == "relabel":
        if first:
            orchestrator.set_status(bid, "running")
            orchestrator.queue_main(db.business(bid) or b, prompts.action_prompt(
                "label_revision", None, framed + "\n" + RELABEL), title="Relabel the outcomes")
            return "the robot relabels the past outcomes with another method, then the first menu is fitted again"
        why = labels.base_refusal(b, scheduled=False) or labels.gate(b, scheduled=False)
        if why:
            return f"the labelling pass could not start: {why}"
        if labels.active_pass(bid):
            return "a labelling pass is already at work — it reads the plan in research/INVESTIGATIONS.md"
        rid = labels.queue_pass(b, "investigation", member=caller.is_member(who), by=caller.third_person(who),
                                steer=framed)
        return "a labelling pass relabels the past outcomes with another method" if rid else \
            "a labelling pass is already at work"
    if kind == "acquire":
        p = spec["provider"]
        from .agent_api import vault_request
        name = re.sub(r"[^a-z0-9]+", "-", p["name"].lower()).strip("-")[:40] or "data-provider"
        try:
            vault_request({"b": db.business(bid) or b, "business_id": bid, "run_id": None},
                          {"name": name, "kind": "api_key", "url": p["url"],
                           "why": f"Buy access to {p['name']} ({p['price']}): {p['what']} — the investigation of why "
                                  "P34 found no profitable trade recommends it. Save its key here once you have it."})
        except Exception as e:
            events.emit("error", f"the Vault request for {name} failed: {e}", business_id=bid)
        extra = (framed + f"\nThe member buys access to {p['name']} ({p['url']}, {p['price']}) and saves its key as "
                          f"“{name}” in the Vault: prepare the collector now, connect it when `hcb vault get {name}` "
                          "works, and record the source in research/discovery.md.")
        if first:
            orchestrator.set_status(bid, "running")
            orchestrator.queue_main(db.business(bid) or b, prompts.action_prompt("add_data_sources", None, extra),
                                    title="More data sources")
        else:
            orchestrator.queue_subtask(b, orchestrator.job_role("add_data_sources"),
                                       orchestrator.ACTION_TITLES["add_data_sources"],
                                       prompts.action_prompt("add_data_sources", None, extra), member=True)
        return (f"the key for {p['name']} is requested on your checklist (you buy the access), and the data robot "
                "prepares its collector")
    if kind == "backfill":
        from . import fit_evidence
        gap = fit_evidence.coverage_gap(db.business(bid) or b)
        extra = framed + ("\n" + BACKFILL_WORDS["steer"].format(gap=fit_evidence.gap_words(gap)) if gap else "")
        if first:
            orchestrator.set_status(bid, "running")
            rid = orchestrator.queue_main(db.business(bid) or b, prompts.action_prompt("backfill_evidence", None,
                                                                                       extra),
                                          title=BACKFILL_WORDS["title"])
            orchestrator.note_backfill(b, gap, rid, by="member")
            return BACKFILL_WORDS["did_first"]
        rid = orchestrator.queue_subtask(b, orchestrator.job_role("add_data_sources"), BACKFILL_WORDS["title"],
                                         prompts.action_prompt("backfill_evidence", None, extra), member=True)
        if rid:
            orchestrator.note_backfill(b, gap, rid, by="member")
        return BACKFILL_WORDS["did"] if rid else BACKFILL_WORDS["busy"]
    if kind == "variant":
        v = spec["variant"]
        from . import instrument
        steer = (framed + "\nThis variant tries another instrument on the same market. "
                 + instrument.WORDS["variant_route"] + " What it tries: " + v["line_item"].strip())[:4000]
        nb = contract.create_variant(bid, False, variant_label=v["label"].strip()[:LABEL_MAX], line_item=v["line_item"],
                                     copy_data=True, start=True, steer=steer, try_instrument=True)
        if first:
            orchestrator.enter_waiting_data(db.business(bid) or b, f"The variant “{nb['name']}” tries another "
                                            "instrument; this business tries its first menu again in a week.",
                                            reason="waiting_data", retry=(time.time() + EVERY_S, "a week"))
        return (VARIANT_DID.format(name=nb["name"])
                + (VARIANT_DID_FIRST if first else VARIANT_DID_GOES_ON))
    return "nothing done"


def _regroup_act(b: dict, inv: dict, spec: dict, who: str, first: bool) -> str:
    from . import grouping_relax
    bid = b["id"]
    sec, _rep = _regroup_rule(spec)
    res = grouping_relax.apply(db.business(bid) or b, sec or {}, who_kind="member", who=who, cause="investigation",
                               evidence=str((inv.get("report") or {}).get("finding") or "")[:400],
                               preview=spec.get("preview") if isinstance(spec.get("preview"), dict) else None) \
        if sec else {"status": "invalid", "errors": ["the rule is no longer valid"], "what": ""}
    status = res.get("status")
    if status == "applied":
        return REGROUP_WORDS["did"].format(what=res.get("what") or "")
    if status == "pending":
        return REGROUP_WORDS["did_pending"].format(what=res.get("what") or "")
    if first:
        _first_menu_goes_on(db.business(bid) or b, "the grouping was not changed")
    if status == "unchanged":
        return REGROUP_WORDS["did_same"]
    return REGROUP_WORDS["failed"].format(why=" ".join("; ".join(res.get("errors") or []).split())[:300] or "unknown")


def supersede(b: dict, why: str) -> bool:
    try:
        bid = b["id"]
        done = []
        for r in db.q("SELECT * FROM investigations WHERE business_id=? AND status='asked' ORDER BY id", (bid,)):
            if r["task_id"]:
                db.x("UPDATE tasks SET status='dismissed', updated_at=? WHERE id=? AND status='open'",
                     (db.now(), r["task_id"]))
            _set(r["id"], status="closed", action=f"withdrawn — {why}"[:600])
            done.append(r)
        if not done:
            return False
        events.emit("supervisor", "the investigation's question (#" + ", #".join(
            str(r["task_id"]) for r in done if r["task_id"]) + f") is withdrawn — {why}", business_id=bid)
        events.state(bid, "tasks")
        write_record(db.business(bid) or b)
        return True
    except Exception as e:
        events.emit("error", f"the investigation's question could not be withdrawn: {type(e).__name__}: {e}"[:300],
                    business_id=(b or {}).get("id"))
        return False


def _selectivity_in_record(b: dict, inv: dict, cc: float, who: str) -> float | None:
    try:
        from . import risk
        if not risk.enabled():
            return None
        out = risk.store(db.business(b["id"]) or b, {"confidence": cc}, source="member", by=who,
                         cause="investigation", evidence=str((inv.get("report") or {}).get("finding") or "")[:400])
        if out.get("status") not in ("ok", "unchanged"):
            return None
        got = risk.confidence_of(db.business(b["id"]) or b)
        if got is None:
            return None
        if (db.business(b["id"]) or b)["meta"].get("fit_selectivity"):
            db.merge_meta(b["id"], fit_selectivity=None)
        return float(got)
    except Exception as e:
        events.emit("error", f"the selectivity could not be stored in the risk strategy: {type(e).__name__}: {e}"[:300],
                    business_id=b.get("id"))
        return None


def _risk_what(spec: dict) -> str:
    kind = spec["direction"]
    return RISK_WORDS[f"what_{kind}"].format(v=_plain_num(spec.get(f"{kind}_min")),
                                             set=str(spec.get("reference_set") or ""))


def _risk_act(b: dict, inv: dict, spec: dict, who: str, first: bool) -> str:
    import threading
    from . import orchestrator, risk, risk_ladder
    bid = b["id"]
    change = risk_ladder.direction_change(spec)
    what = _risk_what(spec)
    name = b.get("name") or bid

    def go() -> None:
        why = ""
        try:
            cur = db.business(bid) or b
            new, errs = risk.norm_levers(change[2], base=risk.levers(cur))
            if errs:
                raise risk.Invalid(errs)
            st = risk.check_start(cur, [{"levers": new}], purpose="investigation")
            risk.check_wait(bid, st["id"], float(risk.CALIBRATION["check_timeout_s"]) + 60)
            out = risk.store(db.business(bid) or cur, change[2], source="member", by=who, cause="investigation",
                             confirm=True, check=st["id"],
                             evidence=str((inv.get("report") or {}).get("finding") or "")[:400])
            if out.get("status") in ("ok", "unchanged"):
                db.notify(bid, "info", RISK_WORDS["applied"].format(name=name, what=out.get("said") or what))
                if first:
                    cur = db.business(bid) or cur
                    if cur.get("status") == "needs_user" and not orchestrator.open_main_question(bid):
                        orchestrator.set_status(bid, "running")
                    cur = db.business(bid) or cur
                    if cur.get("status") == "running" and risk_ladder.refit_ok(cur):
                        orchestrator.enter_waiting_data(cur, RISK_WORDS["first"], reason="waiting_data",
                                                        retry=(time.time() + 120, "the member changed the risk "
                                                                                  "strategy"))
                return
            why = out.get("warning") or out.get("said") or risk.WORDS["not_counted"]
        except Exception as e:
            why = "; ".join(getattr(e, "errors", []) or []) or getattr(e, "words", "") or str(e) or type(e).__name__
        try:
            db.notify(bid, "warn", RISK_WORDS["failed"].format(name=name, what=what,
                                                               why=" ".join(str(why).split())[:400]))
            events.emit("error", f"the investigation's risk change ({what}) was not made: {why}"[:500],
                        business_id=bid)
            if first:
                _first_menu_goes_on(db.business(bid) or b, "the risk strategy could not be changed")
        except Exception:
            pass
    if change is None:
        return "nothing done"
    threading.Thread(target=go, daemon=True, name=f"risk-inv-{bid}").start()
    return RISK_WORDS["did_first" if first else "did"].format(what=what)


def _wait_is_past(b: dict, date: str, first: bool) -> str:
    """The member chose a delay whose date has passed, from a question that kept no number of days: no delay is promised."""
    from . import orchestrator
    bid = b["id"]
    cur = db.business(bid) or b
    if not (first and cur.get("status") in ("needs_user", "running") and not orchestrator.open_main_question(bid)
            and not orchestrator.main_active(bid)):
        return WAIT_WORDS["past"].format(date=date)
    orchestrator.enter_waiting_data(cur, WAIT_WORDS["past_explain"].format(date=date), reason="waiting_data",
                                    retry=(time.time(), "the date the member chose has passed"),
                                    notice=WAIT_WORDS["past_notice"].format(name=cur["name"], date=date))
    return WAIT_WORDS["past_first"].format(date=date)


def _step_wait(b: dict, inv: dict, spec: dict) -> str:
    """`wait` in a STEP investigation: nothing stops — never orchestrator.enter_waiting_data (the steps before the refusing one trade: waiting_data would hold every menu until the date)."""
    cur = db.business(b["id"]) or b
    date = str(spec.get("wait_until") or "")[:10]
    expects = STEP_WORDS["expected" if _date_passed(date, time.time()) else "expects"]
    if cur.get("status") != "running":
        return STEP_WORDS["did_wait_idle"].format(status=cur.get("status") or "stopped",
                                                  expects=expects.format(it="the deeper step", date=date))
    meta = cur.get("meta") if isinstance(cur.get("meta"), dict) else {}
    h = meta.get("step_hold") if isinstance(meta.get("step_hold"), dict) else None
    how = STEP_WORDS["how_held"].format(model=h.get("model") or "?") if h else STEP_WORDS["how_asked"]
    return STEP_WORDS["did_wait"].format(how=how, expects=expects.format(it="it", date=date))


def _answer_hook(task: dict, answer: str) -> bool:
    """The member's answer to an investigation's question starts the direction they chose."""
    if task.get("category") != CATEGORY or task.get("created_by") != "supervisor" or not task.get("business_id"):
        return False
    inv = _row(db.q1("SELECT * FROM investigations WHERE task_id=?", (task.get("id"),)))
    b = db.business(task["business_id"])
    if not inv or not b:
        return True
    who = task.get("answered_by") or caller.MEMBER
    if not caller.is_member(who):
        events.emit("supervisor", f"the investigation's question is the member's — {who}'s answer is not acted on",
                    business_id=b["id"])
        return True
    if inv["status"] != "asked":
        return True
    opt = _chosen(inv, answer) or {"label": KEEP, "direction": "keep", "at": "keep"}
    try:
        did = _act(b, inv, opt, who)
    except Exception as e:
        did = f"it could not start ({type(e).__name__}: {e})"
        events.emit("error", f"the investigation's answer could not be acted on: {e}", business_id=b["id"])
    _set(inv["id"], status="acted", answer=str(answer or "")[:300], answered_by=who, direction=opt["direction"],
         action=did[:600], acted_at=time.time())
    db.notify(b["id"], "info", f"“{b['name']}”: {did}.")
    events.emit("supervisor", f"the investigation #{inv['id']}: the member chose “{opt['label']}” — {did}",
                business_id=b["id"])
    write_record(db.business(b["id"]) or b)
    events.state(b["id"], "tasks")
    return True



_past_dates: dict = {}


def tick(now: float | None = None, *, force: bool = False) -> None:
    """Every PAST_DATES_S: each open question's choices whose date has passed are put away (_put_past_away)."""
    now = time.time() if now is None else now
    if not force and now - float(_past_dates.get("at") or 0) < PAST_DATES_S:
        return
    _past_dates["at"] = now
    for r in db.q("SELECT i.* FROM investigations i JOIN tasks t ON t.id=i.task_id WHERE i.status='asked' AND "
                  "t.status='open' ORDER BY i.id"):
        try:
            _put_past_away(_row(r), now)
        except Exception as e:
            events.emit("error", f"the past dates of the investigation's question #{r['task_id']} could not be put "
                                 f"away: {type(e).__name__}: {e}"[:300], business_id=r["business_id"])


def _put_past_away(inv: dict, now: float) -> None:
    from . import codex_runner
    bid, tid = inv["business_id"], inv["task_id"]
    past = {o["label"]: _wait_date(inv, o) for o in inv["options"]
            if o.get("direction") == "wait" and _date_passed(_wait_date(inv, o), now)}
    t = db.q1("SELECT options, holds FROM tasks WHERE id=?", (tid,))
    if not past or not t:
        return
    date = next((d for label, d in past.items() if label.endswith(" (recommended)")), None)
    if date and t["holds"] == "nothing":
        if not codex_runner.claim("UPDATE tasks SET status='dismissed', updated_at=? WHERE id=? AND status='open'",
                                  (db.now(), tid)):
            return
        why = f"the date of its recommended choice ({date}) has passed, and nothing waited for the answer"
        _set(inv["id"], status="closed", outcome="expired", action=f"withdrawn — {why}")
        events.emit("supervisor", f"the investigation's question (#{tid}) is withdrawn — {why}; the business may be "
                                  "investigated again", business_id=bid)
        events.state(bid, "tasks")
        write_record(db.business(bid) or {"id": bid})
        return
    shown = db.jload(t["options"], []) or []
    left = [x for x in shown if x not in past]
    if len(left) < len(shown) and codex_runner.claim(
            "UPDATE tasks SET options=? WHERE id=? AND status='open' AND options=?",
            (db.jdump(left), tid, t["options"])):
        events.state(bid, "tasks")


def owner_only(task: dict, answer: str) -> bool:
    try:
        if task.get("category") != CATEGORY:
            return False
        from . import risk
        if not risk.enabled():
            return False
        inv = _row(db.q1("SELECT * FROM investigations WHERE task_id=?", (task.get("id"),)))
        opt = _chosen(inv, answer) if inv else None
        return bool(opt and opt.get("direction") in (*RISK_DIRECTIONS, "selectivity", REGROUP))
    except Exception:
        return False


def register_hooks(hooks: list | None = None) -> None:
    if hooks is None:
        from . import app as _app
        hooks = _app.ANSWER_HOOKS
    if _answer_hook not in hooks:
        hooks.append(_answer_hook)



def on_selection(b: dict) -> None:
    try:
        _on_selection(b)
    except Exception as e:
        events.emit("error", f"recording the investigation's outcome failed: {e}", business_id=b.get("id"))


def _on_selection(b: dict) -> None:
    bid = b["id"]
    changed = False
    for r in db.q("SELECT * FROM investigations WHERE business_id=? AND COALESCE(kind, '') IN ('', ?) AND "
                  "(status IN ('running','asked') OR (status='acted' AND outcome='')) ORDER BY id", (bid, HISTORY)):
        if r["status"] == "asked" and r["task_id"]:
            db.x("UPDATE tasks SET status='dismissed', updated_at=? WHERE id=? AND status='open'",
                 (db.now(), r["task_id"]))
        _set(r["id"], status="closed" if r["status"] in ("running", "asked") else r["status"], outcome="selected")
        changed = True
    if changed:
        events.emit("supervisor", "P34 selected something again — the investigation's question is withdrawn",
                    business_id=bid)
        events.state(bid, "tasks")
        write_record(db.business(bid) or b)


def on_empty(b: dict) -> None:
    try:
        _on_empty(b)
    except Exception as e:
        events.emit("error", f"recording the investigation's outcome failed: {e}", business_id=b.get("id"))


def _on_empty(b: dict) -> None:
    r = db.q1("SELECT * FROM investigations WHERE business_id=? AND COALESCE(kind, '')='' AND status='acted' AND "
              "outcome='' ORDER BY id DESC LIMIT 1", (b["id"],))
    if not r:
        return
    n = int(r["empty_after"] or 0) + 1
    _set(r["id"], empty_after=n, **({"outcome": "still_empty"} if n >= OUTCOME_MENUS else {}))
    if n >= OUTCOME_MENUS:
        write_record(db.business(b["id"]) or b)


def on_history(b: dict, answered: bool) -> None:
    try:
        bid = b["id"]
        if answered:
            changed = False
            for r in db.q("SELECT * FROM investigations WHERE business_id=? AND kind=? AND (status IN "
                          "('running','asked') OR (status='acted' AND outcome='')) ORDER BY id", (bid, HISTORY)):
                if r["status"] == "asked" and r["task_id"]:
                    db.x("UPDATE tasks SET status='dismissed', updated_at=? WHERE id=? AND status='open'",
                         (db.now(), r["task_id"]))
                _set(r["id"], status="closed" if r["status"] in ("running", "asked") else r["status"],
                     outcome="answered")
                changed = True
            if changed:
                events.emit("supervisor", "P34's deeper analysis answered again — the question of how long to delay "
                                          "the fits is withdrawn", business_id=bid)
                events.state(bid, "tasks")
                write_record(db.business(bid) or b)
            return
        r = db.q1("SELECT * FROM investigations WHERE business_id=? AND kind=? AND status='acted' AND outcome='' "
                  "ORDER BY id DESC LIMIT 1", (bid, HISTORY))
        if not r:
            return
        n = int(r["empty_after"] or 0) + 1
        _set(r["id"], empty_after=n, **({"outcome": "still_thin"} if n >= OUTCOME_MENUS else {}))
        if n >= OUTCOME_MENUS:
            write_record(db.business(bid) or b)
    except Exception as e:
        events.emit("error", f"recording the investigation's outcome failed: {e}", business_id=b.get("id"))


def on_step(b: dict, answered: bool, *, verdict_at: float | None = None) -> None:
    try:
        _on_step(b, answered, verdict_at)
    except Exception as e:
        events.emit("error", f"recording the investigation's outcome failed: {e}", business_id=b.get("id"))


def _on_step(b: dict, answered: bool, verdict_at: float | None = None) -> None:
    bid = b["id"]
    if answered:
        changed = False
        for r in db.q("SELECT * FROM investigations WHERE business_id=? AND kind=? AND (status IN ('running','asked') "
                      "OR (status='acted' AND outcome='')) ORDER BY id", (bid, STEP)):
            if r["status"] == "asked" and r["task_id"]:
                db.x("UPDATE tasks SET status='dismissed', updated_at=? WHERE id=? AND status='open'",
                     (db.now(), r["task_id"]))
            _set(r["id"], status="closed" if r["status"] in ("running", "asked") else r["status"], outcome="answered")
            changed = True
        if changed:
            events.emit("supervisor", "P34's deeper step answered again — the investigation's question is withdrawn",
                        business_id=bid)
            events.state(bid, "tasks")
            write_record(db.business(bid) or b)
        return
    r = db.q1("SELECT * FROM investigations WHERE business_id=? AND kind=? AND status='acted' AND outcome='' "
              "ORDER BY id DESC LIMIT 1", (bid, STEP))
    if not r:
        return
    if verdict_at is not None and not (r.get("acted_at") and float(verdict_at) >= float(r["acted_at"])):
        return
    n = int(r["empty_after"] or 0) + 1
    _set(r["id"], empty_after=n, **({"outcome": "still_refused"} if n >= OUTCOME_MENUS else {}))
    if n >= OUTCOME_MENUS:
        write_record(db.business(bid) or b)



def lost(b: dict) -> dict | None:
    """An investigation recorded as at work whose robot is gone (no run, or it ended without after_run's word)."""
    inv = _row(db.q1("SELECT * FROM investigations WHERE business_id=? AND status='running' ORDER BY id DESC LIMIT 1",
                     (b["id"],)))
    if not inv:
        return None
    run = db.q1("SELECT status FROM runs WHERE id=?", (inv["run_id"],)) if inv.get("run_id") else None
    if run and run["status"] in ("queued", "running"):
        return None
    if time.time() - float(inv["created_at"]) < 600:
        return None
    return inv


def view(bid: str) -> list[dict]:
    """The business's investigations for its screen: newest first, report included."""
    return [{k: r.get(k) for k in ("id", "status", "trigger", "first_menu", "kind", "task_id", "report", "answer",
                                   "direction", "action", "outcome", "created_at", "updated_at")} for r in history(bid)]


def report_json(r: dict) -> str:
    return json.dumps(r.get("report") or {}, indent=1)
