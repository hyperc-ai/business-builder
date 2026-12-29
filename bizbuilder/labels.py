from __future__ import annotations

import json
import os
import pathlib
import re
import statistics
import threading
import time
from typing import Any

from fastapi import APIRouter, Body, HTTPException, Request

from . import (account, caller, codex_runner, db, events, flags, label_issues, llm, profile, profile_child, prompts,
               safety, workflow_schema)
from . import unsettled as _unsettled

router = APIRouter()

ROLE = "label_revision"
TITLE = "Revise the outcomes"
CATEGORY = "outcomes"
CLASSES = ("observed", "calculated", "speculated", "ours")
COUNT_KEYS = (*CLASSES, "unstated", "none")
CHANGE_FROM = (*CLASSES, "unstated", "none")
CHANGE_TO = (*CLASSES, "none")
CONFIDENCE = ("high", "medium", "low")
LABEL_FLOOR = 100
BLOCKERS = {
    "immature": "the outcome windows have not elapsed yet",
    "coverage": "the sales record is partial for those rows (sampled, rotating, not yet backfilled)",
    "source": "a record nobody has yet — the plan names it, or the member",
    "method": "the labelling rule rejects evidence the standard accepts (skills/data-build.md) — fix the rule",
}
REPAIR_MAX = 2
METHOD_EXIT = ("the labels report names your labelling rule as the blocker (`unlabeled.blocker: method`): apply the "
               "standard for a reconstructed outcome (skills/data-build.md), label what it allows and report again "
               "— or, when the evidence is really not there, report the blocker that is (immature | coverage | "
               "source) and wait for data")
LABEL_COLS = ("label_source", "label_method")
SALE_COLS = ("sale_source", "sale_method")
LABELS_FILE = "research/LABELS.md"
REPORT_FILE = "research/labels.json"
REPORTS_KEPT = 26
DAY = 86400.0
DEFAULT_DAYS = 7
DAYS_CHOICES = (1, 3, 7, 14, 30, 0)
TICK_S = 60
START_GRACE_S = 600
FAIL_MAX = 3
FIRST_GAP_S = 6 * 3600
TRIGGER_GAP_S = DAY
DECLARE_SPACING_S = 3600
ISSUES_GAP_S = 6 * 3600
QUEUED_MAX_S = 12 * 3600
SPECULATED_SHARE = 0.5
SALES_GROWTH = 0.2
UNCLASSIFIED_AFTER_S = 3 * DAY
DRIFT = 0.2
DRIFT_MIN_ROWS = 50
STUCK_FACTOR = 2
DECLINED_QUIET_S = 3 * DAY
NEW_METHOD_REVIEW_S = 7 * DAY
AUTO_REVIEW_RETRY_S = 3600
AUTO_REVIEW_HELD = "labels_review_held"
AUTO_REFUSED_WHAT = 300
AUTO_REVIEW_LINE_MAX = 900
AUDIT_REVIEWED_MAX = 60
AUDIT_PENDING_KEY = "audit_review_pending"
AUDIT_PENDING_MAX = 12
_MD_HEADING = re.compile(r"^(#{1,6})[ \t]+(.*)$")
HOW_MAX = 600
TEXT_MAX = 600
PLAN_IN_STEP = 200
SUMMARY_MAX = 600
REVISIT_MAX = 300
WHY_MAX = 300
WHERE_MAX = 20
WHERE_ITEM_MAX = 300
METHODS_MAX = 50
CHANGES_MAX = 100
METHOD_ID = re.compile(r"^[a-z0-9][a-z0-9_.-]{0,39}$")
METHOD_ID = re.compile(r"^(?:(?:pack|ref):[a-z0-9][a-z0-9-]{0,79}@v\d{1,5}:)?[a-z0-9][a-z0-9_.-]{0,39}$")
EXIT_EVIDENCE = ("own_trade", "sale_record", "posted_price", "modelled")
CLASS_GRADE = {"ours": "own_trade", "observed": "sale_record",
               "calculated": "posted_price", "speculated": "modelled", "unstated": "modelled"}
EVIDENCE_WORDS = {"own_trade": "own trade", "sale_record": "sale record", "posted_price": "posted price",
                  "modelled": "modelled"}
COVERAGE = ("complete", "capped", "sampled", "filtered")
LEANS = ("flatters", "hurts", "unclear")
LEANS_SHARE = 0.5
NO_RULE_MIN, NO_RULE_MAX = 10, 600
SOURCES_MAX = 50
ASSUMPTIONS_MAX = 50
SOURCE_TEXT_MAX = 300
ASSUMPTION_ID = re.compile(r"^[a-z0-9][a-z0-9_.-]{0,39}$")
CROSS_CHECK_MAX = 200
CROSS_CHECK_SUFFIXES = (".parquet", ".csv")
DECLARATION_FIELDS = ("sources", "assumptions", "cross_check")
DECLARATION_METHOD_FIELDS = ("exit_evidence", "no_rule", "always_sells",
                             "family",
                             "signal_model", "competition", "wins", "past_features", "past_features_na")
DEEP_EFFORT = "max"
DEEP_LABEL = "max thinking effort"
DEEPER_TOKENS = (3_000_000, 2_400_000, 60_000)
DEEP_OUTPUT_FACTOR = 2

OPTION_PRO = f"Deeper labeling on {DEEP_LABEL}"
OPTION_PRO_WORDS = (OPTION_PRO.lower(), "deeper labelling pass")
OPTION_SENIOR = "Senior review of the labels"
OPTION_NOT_NOW = "Not now"
DEEPER_TITLE = "Think deeper about how this market's outcomes are labelled?"
SENIOR_FOCUS = ("the OUTCOMES (labels) of the history, by skills/data-build.md: does every labelled row of "
                "data/menus.* say how its outcome was obtained (label_source observed | calculated | speculated | ours, "
                "label_method)? Is every method in research/LABELS.md sound — how exactly, where (scripts and source "
                "files), the evidence, the confidence and what would replace it (its rows are counted in the labels "
                "report, never in LABELS.md)? Is anything labelled observed or calculated that is really inferred? "
                "Does every speculated sale have its Sales row marked sale_source=speculated? Are unknown outcomes "
                "blank (never 0), and was nothing relabelled to rebalance the history or to make P34 trade? Judge a "
                "reconstruction by that skill's standard (equivalence, the purchase, one exit rule, coverage, "
                "estimated costs). A hypothetical buy leaves the feed intact. A later disappearance alone can "
                "support a simulated fill at the policy ask up to the last reliable price. Require no ownership "
                "chain or second listing. A sale can also open a new decision. Keep genuine unknowns open. "
                "Replay a few labelled and blank deals from raw data under the Labelling policy using your own code, "
                "never the labeller's functions. A different outcome, incorrect net after fees or a blank the record can fill "
                "is a blocking finding. Explain how to fill each such blank. Remember that "
                "many labels resting on a few sales is a warning, not an error. "
                "Which raw sources bear on outcomes (prices, sales, lookups, delistings), and does "
                "the labeller read each one? A source that bears on outcomes and is read by nobody is a blocking "
                "finding. Can any branch of each method end in “unsold” (a write-off)? If none can, does the labels "
                "report declare it — the method's `always_sells: true`, named by one of the report's `assumptions` "
                "(and described in research/LABELS.md)? A finding if missing. For a cross-check table "
                "(`cross_check` in data/label_checks.*), replay a few of its rows against the raw record. "
                "Report any row the method's rule would not give. Can P34 learn from the outcomes' shape (SHAPE "
                "above)? Challenge each declared assumption with share ≥ 0.5 that leans one way: the market's, or the "
                "method's? "
                "Signal reconstructions: skills/competition.md. "
                "Check claimed fixes in CONTEXT.md’s “Open labelling items the app tracks” against files. "
                "Report unresolved findings again, ending “(was #N)”.")

_COLOR = {"--green": "green", "--blue": "blue", "--lb-speculated": "amber", "--lb-unstated": "violet",
          "--lb-none": "grey"}
_GROUP_CLASSES = {"observed": ["observed", "calculated"], "ours": ["ours"], "speculated": ["speculated"],
                  "unstated": ["unstated"], "none": ["none"]}
GROUPS = tuple({"id": p["id"], "label": p["label"], "color": _COLOR[p["var"]], "var": p["var"], "tip": p["tip"],
                "classes": _GROUP_CLASSES[p["id"]]} for p in profile.PARTS)
CLASS_WORDS = {
    "observed": "Observed — the market's own record of this deal's outcome (settled P&L, this item's sale record)",
    "calculated": "Calculated — a fixed formula over observed facts of the same deal",
    "speculated": "Speculated — inferred from indirect evidence or a model (similar sales, a vanished unique item "
                  "at its last price, "
                  "unsold by the horizon, reconstructions)",
    "ours": "Ours — the realized outcome of our own placed trade",
    "unstated": "Not classified yet — labelled rows that do not say how their outcome was obtained",
    "none": "No outcome — the deal stays in the history without one: its outcome is unknown",
}
STEP_TITLES = tuple((key, title, goal[:1].upper() + goal[1:])
                    for key, (title, goal) in zip(("deals", "outcomes", "revision"), prompts.DATA_STEPS))
TRACK = {"todo": "todo", "working": "active", "done": "done", "attention": "stopped", "scheduled": "done",
         "off": "todo"}
TRIGGER_WORDS = {
    "first": "no labels report yet — the first pass classifies every labelled row",
    "period": "its scheduled revision",
    "settled": "our own positions settled since the last pass",
    "growth": "speculation is half the labels or more and the sales tape grew since the last pass",
    "answer": "an answer about outcomes waits for it",
    "issues": ("an open labelling item waits for its answer (a data defect found at checkout, a senior review's "
               "finding)"),
    "unclassified": "labelled rows are still not classified",
    "drift": "the reported counts disagree with the tables",
    "member": "asked for on the Data tab",
    "agent": "asked for by {by}",
    "deeper": f"the deeper labelling pass ({DEEP_LABEL}) the member chose",
    "repair": "the newest labels report names the labelling rule as the blocker — a repair pass",
    "investigation": "the member chose to relabel after P34 found no profitable trade (the investigation)",
    "measure": "a measure of the outcome audit reached the threshold {by} set for it",
    "measure_robot": "a measure of the outcome audit reached the threshold {by} set for it",
    "audit": ("{by} chose to have the robot rework a method a finding named (the app's outcome audit, or a senior "
              "review's finding about the outcomes)"),
    "declare": "the labels report does not declare yet what its outcomes rest on (asked once)",
}
ON_REQUEST = ("member", "agent", "deeper", "investigation", "measure",
              "audit")
ROBOT_WHY = {
    "first": "no labels report exists yet — classify every labelled row of data/menus.* (label_source, "
             "label_method), document each method in research/LABELS.md and report",
    "period": "the scheduled revision",
    "settled": "our own positions settled since your last pass — fold their outcomes in as `ours`",
    "growth": "speculation is half the labels or more and the sales tape grew since your last pass — upgrade what "
              "the new sales show",
    "answer": "the member (or their agent) answered your question about outcomes — below",
    "issues": "open labelling items wait for your answer — below: correct each in the history (or say why it is not "
              "one) and answer it in your labels report under `issues`",
    "unclassified": "the state review found labelled rows that are still not classified (no label_source)",
    "drift": "the state review found your last report's counts far from what the app measured in data/menus.* — "
             "count them from the table and report again",
    "member": "the member asked for a pass now (“Revise the outcomes now”)",
    "agent": "{by} asked for a pass now, on the member's behalf (“Revise the outcomes now”)",
    "deeper": "the member chose a deeper labelling pass",
    "repair": "your last report said the labelling rule is the blocker (`unlabeled.blocker: method`): the history is "
              "below P34's floor because the rule rejects evidence the standard accepts — apply the standard for a "
              "reconstructed outcome (skills/data-build.md), label what it allows, and report again",
    "investigation": "P34 finished its analysis and selected nothing, again, and the member chose to relabel (the "
                     "investigation — research/INVESTIGATIONS.md): retire the current reconstruction method — in "
                     "research/LABELS.md and the report's `changes`, with why it failed — and reconstruct by the "
                     "standard of skills/data-build.md with a new method id; a rerun replaces the old method's rows",
    "measure": "a measure of the app's outcome audit reached the threshold {by} set for it (`hcb audit show`: what "
               "it watched, and why — under “The measure trigger(s) that fired” below): revise the outcomes it bears "
               "on, then report",
    "measure_robot": "a measure of the app's outcome audit reached the threshold {by} set for it (`hcb audit show`: "
                     "what it watched, and why — under “The measure trigger(s) that fired” below): revise the outcomes "
                     "it bears on, then report",
    "audit": "{by} chose that you rework how you label the outcomes the findings below are about (each says whose it "
             "is: the app's outcome audit — research/OUTCOME_AUDIT.md — or a senior review — "
             "research/SENIOR_REVIEW.md, an open labelling item you answer under `issues`) — rework the method by the "
             "standard of "
             "skills/data-build.md (never a narrower one), say what changed and why in research/LABELS.md and the "
             "report's `changes`, then report; P34 is sent the outcomes as before meanwhile",
    "declare": "your labels report does not declare yet what its outcomes rest on — the app asks every business once: "
               "for each method its `exit_evidence` and its `no_rule` (or `always_sells: true`, named in an "
               "assumption), the report's `sources` and `assumptions`, and — where deals of one method have better "
               "exit evidence than another's — the cross-check table named in `cross_check` (`hcb labels schema` "
               "says how; its `warnings` say what is missing). Declare what your labelling actually does — the rule "
               "stays as it "
               "is unless you find a defect — then report",
}
WORDS = {
    "not_started": "Start the business first — the outcomes are revised once it collects data.",
    "data_off": "DATA is off — switch it on to revise the outcomes (it is data work: RUN may stay off).",
    "archived": "The business is archived — unarchive it first.",
    "status": "The business is {status} — the outcomes are revised while it runs or waits for data.",
    "before": "The outcomes are labelled at Collect data first — the revision follows the first labels report.",
    "busy": "A “Revise the outcomes” robot is already at work for this business.",
    "main": "Waits for the business's robot to finish its run.",
    "failures": "Stopped after {n} passes in a row without a labels report — “Revise the outcomes now” tries again.",
    "off": "Off — no automatic revision; “Revise the outcomes now” runs one.",
    "budget_pause": "Robot spend is paused for this install (token budget exhausted).",
    "machine": "Robots wait: the machine's resources are exhausted.",
    "robots_off": "Robots are switched off for this install (Settings → Robots enabled).",
    "spend": ("Today's robot spend for {what} is {spent} of {cap} — a labelling pass now could stop its trading "
              "robots for the day. It waits; raise the cap in Settings to run it sooner."),
    "spend_now": ("Today's robot spend for {what} is {spent} of {cap} — a labelling pass now could stop its trading "
                  "robots for the day. Raise the cap in Settings to run it now, or try again tomorrow."),
    "over_cap": ("It costs {cost} — more than the daily robot cap for {what} ({cap}): it could never start. "
                 "Raise the cap in Settings to run it."),
    "turn": "Waits for its turn — one labelling or estimating robot works at a time, after trading work.",
    "declare_spaced": ("Waits for its turn — the one-off pass that asks for the labels report's declarations starts "
                       "at most once an hour across your businesses."),
    "no_pro": "A deeper labelling pass needs the HyperC robot (a P34 key, or your own DeepSeek key).",
    "deeper_open": "The member has not answered the deeper-labelling question yet (#{tid}) — go on meanwhile.",
    "deeper_declined": ("The member said “Not now” to a deeper labelling pass {ago} — go on with what you have; ask "
                        "again after {after} if the evidence changed."),
    "deeper_none": "Neither deeper option can start now: {why}",
    "agent_deeper": ("A deeper labelling pass or a senior review costs credits — only the member chooses it, on the "
                     "Data tab or by answering the robot's question."),
    "method_stuck": ("“{name}”: the robot's labelling rule still blocks the outcomes after {n} reports in a row — it "
                     "rejects evidence the standard accepts, so the history stays below P34's floor. A steer (“apply "
                     "the standard: …”) or a changed “## Labelling policy” in the description resets it; “Revise the "
                     "outcomes now” on the Data tab runs a pass."),
    "auto_review": ("“{name}”: {why} — a senior reviewer ({model}) is queued to replay a sample, up to {cap} from "
                    "your wallet; the robot reads its report at its next run. (Switch: Agents → Senior robot.)"),
    "where_no_script": ("{path}.where names no script: name the scripts that match, join or label — the matcher too "
                        "— in `where`, so a change to them re-checks the pipeline"),
    "decl_exit": ("{methods}: no `exit_evidence` — declare what each outcome's exit rests on (own_trade | sale_record "
                  "| posted_price | modelled): the Data tab colours the history by it and the app's outcome audit "
                  "measures its split by it; until then the class stands in"),
    "decl_no_rule": ("{methods}: no `no_rule` — say what evidence means unsold (a write-off) and what means unknown "
                     "(blank); a method none of whose branches can end unsold sets `always_sells: true` and states "
                     "it in `assumptions`"),
    "decl_always": ("{methods}: `always_sells: true` but no assumption names it — add it to `assumptions` (its "
                    "`methods` names the method), with the share of labelled deals resting on it and what would "
                    "test it"),
    "decl_sources": ("no `sources`: list each raw source the labelling reads, with its coverage (complete | capped | "
                     "sampled | filtered, and the filter) — a partial record gives a blank, never a guess"),
    "decl_assumptions": ("no `assumptions`: list what the outcomes assume — what each stands in for, which way it "
                         "leans, the share of the labelled deals resting on it, what would test it, and `trade_only` "
                         "when only a trade of ours can"),
    "decl_filter": "sources[{i}] ({name}): coverage “{coverage}” — say what is kept in `filter`",
    "decl_cross_missing": "cross_check names {path}, which is not in the business folder yet",
    "decl_cross": ("no `cross_check` table, though the exit evidence of {methods} is weaker than that of {better}: "
                   "write what each of them says of the deals with better evidence (and of every deal with an own "
                   "trade) to data/label_checks.parquet or .csv (key, menu, qty, label_method, profit; no row where a "
                   "method cannot answer a deal) and name it in `cross_check` — the app's outcome audit judges each "
                   "method by it"),
}

AUTO_REVIEW_WHY = {
    "labels_changed": "the robot changed how it labels outcomes ({what})",
    "audit": "the app's outcome audit found {what}",
    "refused": "{what}",
    "labels_new": "the robot labels outcomes a new way ({what})",
}
AUTO_REVIEW_LINES = {
    "labels_changed": ("Changed since the last review of the outcomes, under the same method ids: {what} — replay a "
                       "few deals of each method the change touches, by the new rule"),
    "audit": ("The app's own outcome audit (research/OUTCOME_AUDIT.md — counted by deal from the tables) found: {what} "
              "— does the labelling explain it, or is it a defect?"),
    "refused": ("P34 answered and selected nothing, or its models refused the history: {what} — do the outcomes "
                "explain it (a method that never says unsold, one that sells no more units than the smallest option, "
                "outcomes of two kinds of evidence)?"),
    "labels_new": "New since the robot's last report: {what}",
}
AUTO_REVIEW_UNSEEN = "{methods} (not yet seen by a review of the outcomes)"
AUTO_REVIEW_REFUSED = {
    "labels_changed": "no senior review of the changed labelling yet: {why} — it would look at: {what}",
    "audit": "no senior review of the outcome audit's findings yet: {why} — it would look at: {what}",
    "refused": "no senior review of the outcomes after P34's empty answers yet: {why} — it would look at: {what}",
    "labels_new": "no senior review of the new labelling method yet: {why} — it would look at: {what}",
}
AUTO_REVIEW_HELD_WORDS = ("An automatic senior review of the outcomes waits ({ago}): {why} It starts by itself as "
                          "soon as it may (one a week at most) and holds nothing meanwhile.")
AUTO_REVIEW_WAIT = {
    "status": "the business is {status}",
    "sol_off": "senior reviews are switched off (Agents → Senior robot)",
    "first_fit": "the review before the first fit covers the outcomes",
    "no_fit": "no P34 fit yet",
    "week": "an automatic review of the outcomes ran {ago} (one a week at most)",
}

db.register_schema("""
CREATE TABLE IF NOT EXISTS label_reports (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  business_id TEXT NOT NULL,
  at REAL NOT NULL,
  run_id TEXT,
  doc TEXT NOT NULL DEFAULT '{}'
);
CREATE INDEX IF NOT EXISTS label_reports_business ON label_reports(business_id, id);

CREATE TABLE IF NOT EXISTS label_state (
  business_id TEXT PRIMARY KEY,
  days REAL,
  days_by TEXT NOT NULL DEFAULT '',
  days_at REAL,
  run_id TEXT,
  run_trigger TEXT NOT NULL DEFAULT '',
  run_at REAL,
  run_judged INTEGER NOT NULL DEFAULT 1,
  failures INTEGER NOT NULL DEFAULT 0,
  last_error TEXT,
  held TEXT NOT NULL DEFAULT '',
  pending TEXT NOT NULL DEFAULT '',
  pending_at REAL,
  drift_report INTEGER,
  sales_rows_at_pass INTEGER,
  settled_seen INTEGER,
  eligible_at REAL,
  answers TEXT NOT NULL DEFAULT '[]',
  deeper TEXT NOT NULL DEFAULT '{}',
  updated_at REAL NOT NULL
);
""")
db.ensure_column("label_state", "settled_seen", "INTEGER")
db.ensure_column("label_state", "stuck_report", "INTEGER")
db.ensure_column("label_state", "declare_at", "REAL")
workflow_schema.BUSINESS_TABLES = (*workflow_schema.BUSINESS_TABLES,
                                   *(t for t in ("label_reports", "label_state")
                                     if t not in workflow_schema.BUSINESS_TABLES))



def _n(v: Any) -> str:
    return profile.count(v)


def _plural(n: int, one: str, many: str | None = None) -> str:
    return f"{_n(n)} {one if n == 1 else (many or one + 's')}"


def _ago(ts: float | None, now: float | None = None) -> str:
    from .datastream import _ago as ago
    return ago(ts, now) if ts else ""


def _clock(ts: float) -> str:
    return time.strftime("%a %H:%M UTC", time.gmtime(ts))


def _days_words(days: float) -> str:
    if not days:
        return "off"
    return "every day" if days == 1 else f"every {days:g} days"


def _cost_words(usd: float) -> str:
    if account.llm_provider() == "byok":
        return f"about ${max(usd, 0.01):.2f} on your own DeepSeek key"
    v = max(usd, 0.1)
    return f"about {v:.1f} credit" + ("" if round(v, 1) == 1 else "s")



EXAMPLE = {
    "summary": "5,900 of 33,900 history rows have an outcome: sales of similar listings stand in for the lots that "
               "sold; nothing is observed directly yet.",
    "methods": [
        {"id": "similar-sales", "class": "speculated",
         "how": "A lot's profit is the median hammer price of the 5 most similar lots sold in the same week (same "
                "set, same grade) minus its cost and the buyer's fee; it gets a Sales row marked "
                "sale_source=speculated at the week's close.",
         "where": ["collectors/label_similar.py", "data/raw/hammer_prices/"],
         "evidence": "Checked on 120 lots whose own sale was recorded later: median error 9 %.",
         "rows": 5900, "confidence": "medium",
         "revisit": "Replaced by each lot's own sale record once the auction house publishes it (about 30 days).",
         "exit_evidence": "modelled",
         "no_rule": "Unsold (written off at the week's close) when the lot closed without a bid or is relisted by "
                    "the same seller; unknown (blank) when no similar lot sold that week and its own result is not "
                    "published yet."},
    ],
    "sources": [
        {"name": "data/raw/hammer_prices/ — the auction house's weekly results", "coverage": "complete"},
        {"name": "data/raw/listings/ — the site's search", "coverage": "capped",
         "filter": "the first 1,000 lots of each day's search, newest first"},
    ],
    "assumptions": [
        {"id": "similar-lot-price", "stands_for": "a lot's own hammer price, published 30 days later",
         "leans": "unclear", "share": 1.0,
         "test": "each lot's own sale record once published (120 lots so far: median error 9 %)",
         "trade_only": False, "methods": ["similar-sales"]},
    ],
    "unlabeled": {"reason": "28,000 rows are lots with no similar sale in their week whose own result is not "
                            "published yet.",
                  "blocker": "coverage",
                  "plan": "Collect the auction house's monthly results export; ask the member whether they have it."},
    "changes": [],
    "counts": {"observed": 0, "calculated": 0, "speculated": 5900, "ours": 0, "unstated": 0, "none": 28000},
}


COMPETITION_RULES = (
    "The following declarations apply to aggregate estimates. For a single vanished listing, document the "
    "transition and pricing rule. No market-volume table, measured probability or aggregate declaration is needed.",
    "methods[].signal_model (a method of family events | vanished | comps | custom): {detection: venue_counted | "
    "rank_series | stock_steps | reviews | listings | other, detection_how (20–600 characters: what one event is, the "
    "threshold and how it was chosen), units_per_event: {value, low, high, source: measured | practitioner | assumed, "
    "how}, errs: flatters | hurts | unclear, missed, false_events (0–1, optional)} — count events, not days",
    "methods[].competition: {mode (the instrument's: `hcb instrument competition`), fingerprint (its rule id), "
    "allocation, competitors (the rule), period, table (research/competition.parquet)}",
    "methods[].wins: {market_units, our_units (the sums of the evidence rows of this method — the app sums them too), "
    "share, share_low, share_high (optional: the range), competitors_median, sentence (20–300 characters: “We win 18% "
    "of the venue's reconstructed sales: Equalizing, 7 competitors in the median.”)} — required",
    "methods[].past_features: the estimated past sales written as P34 features — [{column, quantity: market_units | "
    "units_ours | competitors, window (> 0, the menus' T unit), shift (≥ 0), mode (optional, units_ours under another "
    "mode)}]: at least the market's units over a trailing window (shift 0), the same shifted back (shift > 0) and our "
    "units under the instrument's mode (shift 0), each a column of data/menus AND data/current_menu, computed only from "
    "periods before each row's decision (the app recomputes a sample from the competition table) — or "
    "`past_features_na` (20–300 characters) when the method's items have no past of their own",
)


def schema_rules() -> list[str]:
    return [
        "summary: plain English for the member (≤ 600 characters): how many rows have an outcome and how they got it",
        f"methods[]: one per way an outcome is obtained (≤ {METHODS_MAX}) — id (the row's `label_method`, ≤ 40 "
        "characters: a-z 0-9 . _ -), class observed | calculated | speculated | ours, how (exactly — the rule or "
        f"formula, ≤ {HOW_MAX}), where (every script that matches, joins or labels — the matcher too — and the "
        "source files: a change to those scripts, to LABELS.md or to the methods puts the pipeline check out of "
        "date), evidence, rows, confidence high | medium | low, revisit (what would replace it)",
        "a speculated method needs how, where and evidence; every class with rows in counts needs a method",
        "unlabeled: reason (why the other rows have no outcome) and plan (how more outcomes could be obtained) — "
        "always; a report of zero labels with a plan is valid",
        f"unlabeled.blocker — required below P34's floor ({LABEL_FLOOR} labelled rows): what keeps the rest "
        "unlabelled — " + "; ".join(f"{k}: {v}" for k, v in BLOCKERS.items()) + ". The first three are a wait; "
        "`method` is yours to fix in this run (Collect data does not end on it)",
        "changes[]: what changed since your last report — method, from, to (a class, unstated or none), rows, why "
        "(the evidence: never upgrade a class without it)",
        "counts: the history rows (data/menus.*, T<0) by label_source as you count them — observed, calculated, "
        "speculated, ours, unstated (labelled rows without label_source), none (no outcome)",
        f"document every method in {LABELS_FILE} (one section per method id) before you report",
        "optional sales: the Sales rows by sale_source (observed, calculated, speculated, ours)",
        "methods[].exit_evidence — what the outcome's exit rests on: " + " | ".join(EXIT_EVIDENCE) + " (own_trade: "
        "our own settled trade; sale_record: the market's record of THIS deal's sale; posted_price: a price posted "
        "for it after the decision, by the horizon, assumed taken — never the decision's own quote; modelled: a "
        "model or equivalent deals, on what they did after the decision). The Data tab colours the history by it and "
        "the app's outcome audit measures its split by it; without it the class stands in (observed → sale_record, "
        "calculated → posted_price, speculated → modelled); the app's cross-check never judges a method by a grade "
        "better than its class (a sale record's outcomes are `observed`, an own trade's `ours`) though its deals' "
        "declared grades may add comparisons, and a declaration never removes nor weakens a split or a failure the "
        "classes show",
        f"methods[].no_rule ({NO_RULE_MIN}–{NO_RULE_MAX} characters): what evidence means unsold (a write-off: no "
        "Sales row) and what means unknown (blank) — or `always_sells: true` when no branch can end unsold, and "
        "then an assumption names the method",
        "sources[]: each raw source the labelling reads — {name, coverage " + " | ".join(COVERAGE) + ", filter (what "
        "is kept, when not complete)}",
        "assumptions[]: what the outcomes assume — {id, stands_for (what it stands in for), leans "
        + " | ".join(LEANS) + ", share (0–1 of the labelled deals resting on it), test (what would test it), "
        "trade_only (true when only a trade of ours can test it), methods (the method ids resting on it)} — a cap "
        "on the units a deal sells is one, and so is whatever leaves no labelled deal earning most above its "
        "smallest quantity, or gains under 0.5 % of 100 or more labelled deals (skills/data-build.md, the check)",
        "the declarations above are warned while missing (a speculated or calculated method with rows), refused "
        "when malformed",
        "cross_check: the cross-check table's path (" + " or ".join(f"data/label_checks{x}" for x in
                                                     CROSS_CHECK_SUFFIXES) + ": key, menu, qty, label_method, profit "
        "— one row per deal and method, for every method that did NOT label the deal, wherever the deal's own outcome "
        "rests on better exit evidence than that method's, and for every deal with an own trade; never sent to P34). "
        "Required (warned while missing) when the labelled methods' exit evidence differs; the app's outcome audit "
        "judges each method by it (proven, unproven, failed)",
        label_issues.ROBOT_WORDS["rule"],
        GROUPING_WORDS["rule"],
        *COMPETITION_RULES,
    ]


GROUPING_ID = re.compile(r"^[0-9a-f]{16}$")
GROUPING_WORDS = {
    "rule": "grouping: the rule id the outcomes were built with — the `fingerprint` of data/line_items.config.json "
            "(`hcb instrument lines`); required once the instrument records how units are grouped (line items), "
            "left out otherwise. After any regroup every per-item outcome is discarded and recomputed from its "
            "line's sales",
    "shape": "grouping: the rule id the outcomes were built with — 16 characters 0-9 a-f, the `fingerprint` of "
             "data/line_items.config.json",
    "missing": "grouping is required: the rule id the outcomes were built with — the `fingerprint` of "
               "data/line_items.config.json (the instrument's grouping rule: {rule}, rule id {fp})",
    "differs": "grouping: the outcomes were built with another grouping rule (rule id {got}) than the instrument's "
               "({rule}, rule id {fp}) — rebuild the three tables with tools/hcb_grouping.py, recompute every "
               "outcome from its line's sales (never sum or copy the items' outcomes), then report the rule id you "
               "built with",
    "own": "{n:,} outcome rows marked as our own trades (label_source ours) have no placed line on file (e.g. key "
           "{key} on menu {menu}): an own outcome is exact only for a line and quantity the business placed — check "
           "these rows' label_source",
}
OWN_ROWS_MAX = 20000


def grouping_context(b: dict) -> dict | None:
    try:
        from . import instrument, line_items
        if not line_items.enabled():
            return None
        of = getattr(instrument, "line_items_of", None)
        if of is None:
            return None
        built = of(b, built=True)
        also: list[str] = []
        active = getattr(instrument, "line_change_active", None)
        if active is not None and active(b):
            cur = of(b)
            if isinstance(cur, dict) and cur.get("fingerprint"):
                also.append(str(cur["fingerprint"]))
                built = built or cur
        if not isinstance(built, dict) or not built.get("fingerprint"):
            return None
        req = getattr(instrument, "line_items_required", None)
        hard = bool(req(b)) if req is not None else False
        try:
            from . import grouping_check
            hard = hard or bool(grouping_check.enforced(b))
        except Exception:
            pass
        return {"fingerprint": str(built["fingerprint"]), "also": also,
                "required": hard,
                "rule": line_items.summary(built.get("section")) or "the instrument's rule"}
    except Exception:
        return None


def _grouping_check(doc: dict, ctx: dict | None) -> tuple[list[str], list[str]]:
    """(errors, warnings) of the report's `grouping`."""
    errs: list[str] = []
    warns: list[str] = []
    got = doc.get("grouping")
    if got is not None and (not isinstance(got, str) or not GROUPING_ID.match(got)):
        errs.append(GROUPING_WORDS["shape"])
        return errs, warns
    if not isinstance(ctx, dict) or not ctx.get("fingerprint"):
        return errs, warns
    fp, rule = str(ctx["fingerprint"]), str(ctx.get("rule") or "")
    hard = bool(ctx.get("required"))
    if got is None:
        if hard:
            errs.append(GROUPING_WORDS["missing"].format(rule=rule, fp=fp))
    elif got != fp and got not in (ctx.get("also") or ()):
        (errs if hard else warns).append(GROUPING_WORDS["differs"].format(got=got, rule=rule, fp=fp))
    return errs, warns


def own_line_warnings(b: dict, doc: Any) -> list[str]:
    """The warning for outcome rows of class `ours` that no placed line of the business backs (own_lines.unmatched): only for a business whose instrument records line items and whose report counts own rows."""
    try:
        if not isinstance(doc, dict) or grouping_context(b) is None:
            return []
        counts = doc.get("counts") if isinstance(doc.get("counts"), dict) else {}
        if not _nonneg_int(counts.get("ours")) or not counts.get("ours"):
            return []
        from . import own_lines, p34
        path = p34.table_path(b["folder"], "menus")
        rows: list[dict] = []
        for df in p34._batches(path, ("menu", "key", "qty", "label_source")) if path else ():
            if "label_source" not in df.columns or "key" not in df.columns:
                return []
            df = df[df["label_source"].astype(str).str.strip().str.lower() == "ours"]
            cols = [c for c in ("menu", "key", "qty") if c in df.columns]
            rows += [{k: (v.item() if hasattr(v, "item") else v) for k, v in r.items()}
                     for r in df[cols].head(OWN_ROWS_MAX - len(rows)).to_dict("records")]
            if len(rows) >= OWN_ROWS_MAX:
                break
        if not rows:
            return []
        lost = own_lines.unmatched(b["id"], rows)
        if not lost:
            return []
        one = lost[0] if isinstance(lost[0], dict) else {}
        return [GROUPING_WORDS["own"].format(n=len(lost), key=one.get("key"), menu=one.get("menu"))]
    except Exception:
        return []


def _nonneg_int(v: Any) -> bool:
    return isinstance(v, int) and not isinstance(v, bool) and v >= 0


def _text(v: Any) -> str:
    return v.strip() if isinstance(v, str) else ""


ADMIT_NEXT = ("report the labels without those rows when other outcomes are left, then end this run with `hcb done` "
              "and say which family you built: the risk strategy run proposes it (`hcb risk show`)")


def validate(doc: Any, *, folder: str | pathlib.Path | None = None, measured: dict | None = None,
             issues: dict | list | None = None, admitted: Any = None,
             admit_next: Any = None, grouping: dict | None = None) -> tuple[list[str], list[str]]:
    """(errors, warnings) of a labels report — every error at once."""
    errs: list[str] = []
    warns: list[str] = []
    if not isinstance(doc, dict):
        return ["the report must be a JSON object (`hcb labels schema` prints the format)"], []
    allowed = {"summary", "methods", "unlabeled", "changes", "counts", "sales", "issues", "updated_at", "grouping",
               *DECLARATION_FIELDS}
    for k in sorted(set(doc) - allowed):
        errs.append(f"{k}: unknown field (allowed: {', '.join(sorted(allowed - {'updated_at'}))})")
    summary = _text(doc.get("summary"))
    if not summary:
        errs.append("summary is required: plain English for the member")
    elif len(summary) > SUMMARY_MAX:
        errs.append(f"summary: at most {SUMMARY_MAX} characters ({len(summary)})")
    counts = doc.get("counts")
    if not isinstance(counts, dict):
        errs.append("counts is required: {observed, calculated, speculated, ours, unstated, none} — history rows")
        counts = {}
    else:
        for k in sorted(set(counts) - set(COUNT_KEYS)):
            errs.append(f"counts.{k}: unknown class (allowed: {', '.join(COUNT_KEYS)})")
        for k in CLASSES:
            if k not in counts:
                errs.append(f"counts.{k} is required (0 when none)")
        for k in COUNT_KEYS:
            if k in counts and not _nonneg_int(counts[k]):
                errs.append(f"counts.{k}: a whole number ≥ 0")
    methods = doc.get("methods")
    if not isinstance(methods, list):
        errs.append("methods is required: a list (empty when nothing is labelled)")
        methods = []
    elif len(methods) > METHODS_MAX:
        errs.append(f"methods: at most {METHODS_MAX}")
    seen: dict[str, int] = {}
    per_class: dict[str, int] = {c: 0 for c in CLASSES}
    has_class: set[str] = set()
    for i, m in enumerate(methods if isinstance(methods, list) else []):
        p = f"methods[{i}]"
        if not isinstance(m, dict):
            errs.append(f"{p}: an object")
            continue
        for k in sorted(set(m) - {"id", "class", "how", "where", "evidence", "rows", "confidence", "revisit",
                                  *DECLARATION_METHOD_FIELDS}):
            errs.append(f"{p}.{k}: unknown field")
        mid = m.get("id")
        if not isinstance(mid, str) or not METHOD_ID.match(mid):
            errs.append(f"{p}.id: 1-40 characters a-z 0-9 . _ - starting with a letter or digit (it is the rows' "
                        "label_method)")
        elif mid in seen:
            errs.append(f"{p}.id: “{mid}” is also methods[{seen[mid]}] — one entry per method")
        else:
            seen[mid] = i
        cls = m.get("class")
        if cls not in CLASSES:
            errs.append(f"{p}.class: observed | calculated | speculated | ours")
        how, evidence, revisit = _text(m.get("how")), _text(m.get("evidence")), _text(m.get("revisit"))
        where = m.get("where", [])
        if not how:
            errs.append(f"{p}.how is required: exactly how the outcome is obtained (the rule or formula)")
        elif len(how) > HOW_MAX:
            errs.append(f"{p}.how: at most {HOW_MAX} characters ({len(how)}) — the details go into {LABELS_FILE}")
        if not isinstance(where, list) or not all(isinstance(w, str) and w.strip() for w in where):
            errs.append(f"{p}.where: a list of the scripts and source files (paths or links)")
            where = []
        elif len(where) > WHERE_MAX or any(len(w) > WHERE_ITEM_MAX for w in where):
            errs.append(f"{p}.where: at most {WHERE_MAX} entries of {WHERE_ITEM_MAX} characters")
        if m.get("evidence") is not None and not isinstance(m.get("evidence"), str):
            errs.append(f"{p}.evidence: text")
        elif len(evidence) > TEXT_MAX:
            errs.append(f"{p}.evidence: at most {TEXT_MAX} characters")
        if m.get("revisit") is not None and not isinstance(m.get("revisit"), str):
            errs.append(f"{p}.revisit: text")
        elif len(revisit) > REVISIT_MAX:
            errs.append(f"{p}.revisit: at most {REVISIT_MAX} characters")
        if cls in ("speculated", "calculated") and (where or cls == "calculated"):
            from . import labelling_basis
            if labelling_basis.where_scripts(folder, where) == []:
                warns.append(WORDS["where_no_script"].format(path=p))
        if cls == "speculated":
            if not how or not where:
                errs.append(f"{p}: a speculated method needs `how` (exactly how it speculates) and `where` (the "
                            "scripts and source files) — refused without them")
            if not evidence:
                errs.append(f"{p}.evidence is required for a speculated method: why the inference holds")
            if not revisit:
                warns.append(f"{p}.revisit: say what would replace this speculation (an observed record, more "
                             "history) — the member's Data tab reads “no revisit plan” until you do")
        if not _nonneg_int(m.get("rows")):
            errs.append(f"{p}.rows: a whole number ≥ 0 (the history rows labelled this way)")
        elif cls in CLASSES:
            per_class[cls] += m["rows"]
        if m.get("confidence") not in CONFIDENCE:
            errs.append(f"{p}.confidence: high | medium | low")
        if m.get("exit_evidence") is not None and m.get("exit_evidence") not in EXIT_EVIDENCE:
            errs.append(f"{p}.exit_evidence: {' | '.join(EXIT_EVIDENCE)} — what the outcome's exit rests on")
        nr = m.get("no_rule")
        if nr is not None and (not isinstance(nr, str) or not NO_RULE_MIN <= len(nr.strip()) <= NO_RULE_MAX):
            errs.append(f"{p}.no_rule: text of {NO_RULE_MIN}–{NO_RULE_MAX} characters — what evidence means unsold, "
                        "what means unknown")
        if "always_sells" in m and not isinstance(m["always_sells"], bool):
            errs.append(f"{p}.always_sells: true (no branch of the method can end unsold) or false")
        if m.get("family") is not None:
            from . import recon
            if m["family"] not in recon.FAMILIES:
                errs.append(f"{p}.family: one of {', '.join(recon.FAMILIES)} — the signal the outcome is "
                            "reconstructed from")
            elif admitted is not None and m["family"] in ("events", "custom") and not admitted(m["family"]):
                nxt = admit_next(m["family"]) if callable(admit_next) else admit_next
                errs.append(f"{p}.family: “{m['family']}” is not admitted by this business's risk strategy — "
                            + str(nxt or ADMIT_NEXT))
        if cls in CLASSES:
            has_class.add(cls)
    for cls in CLASSES:
        n = counts.get(cls)
        if _nonneg_int(n) and n > 0 and cls not in has_class:
            errs.append(f"counts.{cls} is {n:,} but no method of class {cls} says how — document it "
                        f"({LABELS_FILE}) and add it to methods")
        elif _nonneg_int(n) and cls in has_class and per_class[cls] != n:
            warns.append(f"the {cls} methods add up to {per_class[cls]:,} rows, counts.{cls} says {n:,}")
    un = doc.get("unlabeled")
    labelled = _labelled(counts)
    if not isinstance(un, dict):
        errs.append("unlabeled is required: {reason, plan} — why the other rows have no outcome, and how more could "
                    "be obtained")
    else:
        for k in sorted(set(un) - {"reason", "plan", "rows", "blocker"}):
            errs.append(f"unlabeled.{k}: unknown field")
        for k in ("reason", "plan"):
            t = _text(un.get(k))
            if not t:
                errs.append(f"unlabeled.{k} is required" + (" (a report of zero labels passes with its plan)"
                                                            if k == "plan" else ""))
            elif len(t) > TEXT_MAX:
                errs.append(f"unlabeled.{k}: at most {TEXT_MAX} characters")
        if "rows" in un and not _nonneg_int(un["rows"]):
            errs.append("unlabeled.rows: a whole number ≥ 0")
        bl = un.get("blocker")
        if bl is not None and bl not in BLOCKERS:
            errs.append(f"unlabeled.blocker: {' | '.join(BLOCKERS)}")
        elif bl is None and labelled is not None and labelled < LABEL_FLOOR:
            errs.append(f"unlabeled.blocker is required below P34's floor ({LABEL_FLOOR} labelled rows; you count "
                        f"{labelled:,}): what keeps the rest unlabelled — "
                        + "; ".join(f"{k} ({v})" for k, v in BLOCKERS.items()))
    changes = doc.get("changes", [])
    if not isinstance(changes, list):
        errs.append("changes: a list (empty when nothing changed since your last report)")
        changes = []
    elif len(changes) > CHANGES_MAX:
        errs.append(f"changes: at most {CHANGES_MAX} — group them by method")
    for i, c in enumerate(changes if isinstance(changes, list) else []):
        p = f"changes[{i}]"
        if not isinstance(c, dict):
            errs.append(f"{p}: an object")
            continue
        for k in sorted(set(c) - {"method", "from", "to", "rows", "why"}):
            errs.append(f"{p}.{k}: unknown field")
        if not isinstance(c.get("method"), str) or not c["method"].strip():
            errs.append(f"{p}.method: the method's id")
        if c.get("from") not in CHANGE_FROM:
            errs.append(f"{p}.from: {' | '.join(CHANGE_FROM)}")
        if c.get("to") not in CHANGE_TO:
            errs.append(f"{p}.to: {' | '.join(CHANGE_TO)}")
        if not _nonneg_int(c.get("rows")):
            errs.append(f"{p}.rows: a whole number ≥ 0")
        why = _text(c.get("why"))
        if not why:
            errs.append(f"{p}.why is required: the evidence for the change (never change a class without it)")
        elif len(why) > WHY_MAX:
            errs.append(f"{p}.why: at most {WHY_MAX} characters")
    sales = doc.get("sales")
    if sales is not None:
        if not isinstance(sales, dict):
            errs.append("sales: {observed, calculated, speculated, ours} — Sales rows by sale_source")
        else:
            for k, v in sales.items():
                if k not in (*CLASSES, "unstated"):
                    errs.append(f"sales.{k}: unknown class")
                elif not _nonneg_int(v):
                    errs.append(f"sales.{k}: a whole number ≥ 0")
            if _nonneg_int(counts.get("speculated")) and counts.get("speculated") and \
                    _nonneg_int(sales.get("speculated", 0)) and not sales.get("speculated"):
                warns.append("speculated outcomes but no Sales row marked sale_source=speculated: P34 replays the "
                             "economics from the sales tape — without them it replays those deals as write-offs, "
                             "which is right only for the ones written off (a write-off is not a sale); a "
                             "speculated SALE needs its Sales row")
    if folder is not None and seen:
        lf = pathlib.Path(folder) / LABELS_FILE
        try:
            text = lf.read_text(errors="replace")
        except OSError:
            errs.append(f"{LABELS_FILE} is missing — document every method there first (one section per method id: "
                        "class, how exactly, where, evidence, confidence, what would replace it — the rows go in this "
                        "report)")
            text = None
        if text is not None:
            for mid in seen:
                if mid not in text:
                    warns.append(f"method “{mid}” is not named in {LABELS_FILE}")
    hist = (measured or {}).get("history") or {}
    if isinstance(hist.get("labeled_rows"), int) and labelled is not None:
        m = hist["labeled_rows"]
        if _far(labelled, m):
            warns.append(f"your counts add up to {labelled:,} labelled rows; the app measured {m:,} rows with a "
                         "profit in data/menus.* — count them from the table")
    errs += _declaration_errors(doc)
    try:
        from . import competition_check
        errs += competition_check.shape_errors(doc)
    except Exception:
        pass
    warns += _declaration_warnings(doc, folder)
    e3, w3 = _grouping_check(doc, grouping)
    errs += e3
    warns += w3
    if "issues" in doc or issues is not None:
        e2, w2 = label_issues.validate_answers(doc.get("issues"), issues, folder=folder)
        errs += e2
        warns += w2
    return errs, warns


def _declaration_errors(doc: dict) -> list[str]:
    """The report's top-level declarations (P4a: sources, assumptions, cross_check) that are malformed — each refused (a missing one is only warned: `_declaration_warnings`)."""
    errs: list[str] = []
    srcs = doc.get("sources")
    if srcs is not None:
        if not isinstance(srcs, list):
            errs.append("sources: a list of {name, coverage, filter} — each raw source the labelling reads")
            srcs = []
        elif len(srcs) > SOURCES_MAX:
            errs.append(f"sources: at most {SOURCES_MAX}")
        for i, x in enumerate(srcs):
            p = f"sources[{i}]"
            if not isinstance(x, dict):
                errs.append(f"{p}: an object {{name, coverage, filter}}")
                continue
            for k in sorted(set(x) - {"name", "coverage", "filter"}):
                errs.append(f"{p}.{k}: unknown field")
            name = _text(x.get("name"))
            if not name or len(name) > SOURCE_TEXT_MAX:
                errs.append(f"{p}.name: the source in words or its path (1–{SOURCE_TEXT_MAX} characters)")
            if x.get("coverage") not in COVERAGE:
                errs.append(f"{p}.coverage: {' | '.join(COVERAGE)}")
            if x.get("filter") is not None and (not isinstance(x["filter"], str)
                                                or len(x["filter"].strip()) > SOURCE_TEXT_MAX):
                errs.append(f"{p}.filter: text (≤ {SOURCE_TEXT_MAX} characters) — what of the source is kept")
    asm = doc.get("assumptions")
    if asm is not None:
        if not isinstance(asm, list):
            errs.append("assumptions: a list of {id, stands_for, leans, share, test, trade_only, methods}")
            asm = []
        elif len(asm) > ASSUMPTIONS_MAX:
            errs.append(f"assumptions: at most {ASSUMPTIONS_MAX}")
        seen: dict[str, int] = {}
        for i, x in enumerate(asm):
            p = f"assumptions[{i}]"
            if not isinstance(x, dict):
                errs.append(f"{p}: an object {{id, stands_for, leans, share, test, trade_only, methods}}")
                continue
            for k in sorted(set(x) - {"id", "stands_for", "leans", "share", "test", "trade_only", "methods"}):
                errs.append(f"{p}.{k}: unknown field")
            aid = x.get("id")
            if not isinstance(aid, str) or not ASSUMPTION_ID.match(aid):
                errs.append(f"{p}.id: 1-40 characters a-z 0-9 . _ - starting with a letter or digit")
            elif aid in seen:
                errs.append(f"{p}.id: “{aid}” is also assumptions[{seen[aid]}]")
            else:
                seen[aid] = i
            for k, what in (("stands_for", "what it stands in for"), ("test", "what would test it")):
                t = _text(x.get(k))
                if not t or len(t) > SOURCE_TEXT_MAX:
                    errs.append(f"{p}.{k} is required: {what} (≤ {SOURCE_TEXT_MAX} characters)")
            if x.get("leans") not in LEANS:
                errs.append(f"{p}.leans: {' | '.join(LEANS)} — which way it moves the results")
            sh = x.get("share")
            if isinstance(sh, bool) or not isinstance(sh, (int, float)) or not 0 <= float(sh) <= 1:
                errs.append(f"{p}.share: a number 0–1 — the share of the labelled deals resting on it")
            if "trade_only" in x and not isinstance(x["trade_only"], bool):
                errs.append(f"{p}.trade_only: true or false")
            ms = x.get("methods")
            if ms is not None and (not isinstance(ms, list) or len(ms) > METHODS_MAX
                                   or not all(isinstance(v, str) and METHOD_ID.match(v) for v in ms)):
                errs.append(f"{p}.methods: a list of the method ids resting on it")
    cc = doc.get("cross_check")
    if cc is not None and cross_check_path(doc) is None:
        errs.append("cross_check: the cross-check table's path inside the business folder — data/label_checks."
                    "parquet (or .csv, the suffix in lower case)")
    return errs


def cross_check_path(doc: dict | None) -> str | None:
    cc = (doc or {}).get("cross_check")
    if not isinstance(cc, str) or not cc.strip() or len(cc) > CROSS_CHECK_MAX or "\\" in cc or "\x00" in cc:
        return None
    pp = pathlib.PurePosixPath(cc.strip())
    if pp.is_absolute() or ".." in pp.parts or pp.suffix not in CROSS_CHECK_SUFFIXES:
        return None
    return str(pp)


def _method_dicts(doc: dict | None) -> list[dict]:
    """The report's methods that are objects with an id — [] when `methods` is no list (validate refuses such a report and must still return its errors: a number or a boolean is no iterable)."""
    ms = doc.get("methods") if isinstance(doc, dict) else None
    return [m for m in ms if isinstance(m, dict) and isinstance(m.get("id"), str)] if isinstance(ms, list) else []


def _named_ids(ids: list[str]) -> str:
    head = ", ".join(f"“{i}”" for i in ids[:6]) + (f" and {len(ids) - 6} more" if len(ids) > 6 else "")
    return ("method " if len(ids) == 1 else "methods ") + head


def assumed_methods(doc: dict | None) -> set[str]:
    """The method ids an assumption of the report names — in its `methods`, or by id in its `id` or `stands_for`."""
    ids = {m["id"] for m in _method_dicts(doc)}
    out: set[str] = set()
    for a in ((doc or {}).get("assumptions") or []) if isinstance((doc or {}).get("assumptions"), list) else []:
        if not isinstance(a, dict):
            continue
        out |= {v for v in (a.get("methods") if isinstance(a.get("methods"), list) else []) if isinstance(v, str)}
        text = f"{a.get('id') or ''} {a.get('stands_for') or ''}"
        out |= {i for i in ids if re.search(rf"(?<![\w.:-]){re.escape(i)}(?![\w.-])", text)}
    return out


def measured_methods(doc: dict | None) -> set[str]:
    out: set[str] = set()
    for m in _method_dicts(doc):
        sm = m.get("signal_model") if isinstance(m.get("signal_model"), dict) else {}
        u = sm.get("units_per_event") if isinstance(sm.get("units_per_event"), dict) else {}
        if u.get("source") == "measured" and isinstance(m.get("id"), str):
            out.add(m["id"])
    return out


def always_sells(doc: dict | None) -> set[str]:
    named = assumed_methods(doc)
    return {m["id"] for m in _method_dicts(doc) if m.get("always_sells") is True and m["id"] in named}


def exit_grades(doc: dict | None) -> dict[str, str]:
    """{method id: its declared exit_evidence} — only the methods that declare one ({}: none does; the class then stands in: CLASS_GRADE)."""
    return {m["id"]: m["exit_evidence"] for m in _method_dicts(doc) if m.get("exit_evidence") in EXIT_EVIDENCE}


def grade_of(cls: str | None) -> str:
    """The exit-evidence grade a class stands in for (an unknown class: modelled)."""
    return CLASS_GRADE.get(cls or "", "modelled")


def _declaration_warnings(doc: Any, folder: str | pathlib.Path | None = None, *, missing: bool = False) -> list[str]:
    if not isinstance(doc, dict):
        return []
    out: list[str] = []
    ms = _method_dicts(doc)
    inf = [m for m in ms if m.get("class") in ("speculated", "calculated") and _nonneg_int(m.get("rows"))
           and m["rows"] > 0]
    if inf:
        no_ee = [m["id"] for m in inf if m.get("exit_evidence") is None]
        if no_ee:
            out.append(WORDS["decl_exit"].format(methods=_named_ids(no_ee)))
        no_nr = [m["id"] for m in inf if not _text(m.get("no_rule")) and m.get("always_sells") is not True]
        if no_nr:
            out.append(WORDS["decl_no_rule"].format(methods=_named_ids(no_nr)))
        if doc.get("sources") is None:
            out.append(WORDS["decl_sources"])
        if doc.get("assumptions") is None:
            out.append(WORDS["decl_assumptions"])
    if not (inf or any(_nonneg_int(m.get("rows")) and m["rows"] > 0 for m in ms)
            or (_labelled(doc.get("counts")) or 0) > 0):
        return out
    named = assumed_methods(doc)
    al = [m["id"] for m in ms if m.get("always_sells") is True and m["id"] not in named]
    if al:
        out.append(WORDS["decl_always"].format(methods=_named_ids(al)))
    weak, better = cross_check_wanted(doc)
    if weak and doc.get("cross_check") is None:
        out.append(WORDS["decl_cross"].format(methods=_named_ids(weak), better=_named_ids(better)))
    if missing:
        return out
    for i, x in enumerate(doc.get("sources") if isinstance(doc.get("sources"), list) else []):
        if isinstance(x, dict) and x.get("coverage") in COVERAGE and x["coverage"] != "complete" \
                and not _text(x.get("filter")):
            out.append(WORDS["decl_filter"].format(i=i, name=_text(x.get("name"))[:80], coverage=x["coverage"]))
    cc = cross_check_path(doc)
    if cc and folder is not None and not (pathlib.Path(folder) / cc).is_file():
        out.append(WORDS["decl_cross_missing"].format(path=cc))
    return out


def cross_check_wanted(doc: Any) -> tuple[list[str], list[str]]:
    ms = [m for m in _method_dicts(doc) if _nonneg_int(m.get("rows")) and m["rows"] > 0]
    rank = {g: i for i, g in enumerate(EXIT_EVIDENCE)}
    graded = [(m, rank[m["exit_evidence"] if m.get("exit_evidence") in EXIT_EVIDENCE
                       else grade_of(m.get("class"))]) for m in ms]
    if not graded:
        return [], []
    best = min(g for _, g in graded)
    weak = [m["id"] for m, g in graded if g > best and m.get("class") in ("speculated", "calculated")]
    return (weak, [m["id"] for m, g in graded if g == best]) if weak else ([], [])


def declarations_missing(doc: dict | None) -> bool:
    """The report lacks a declaration it is warned about (the `declare` trigger: one revision pass asks for them)."""
    return bool(_declaration_warnings(doc, missing=True))


def _labelled(counts: Any) -> int | None:
    """The labelled history rows a report's counts add up to (every class + unstated)."""
    if not isinstance(counts, dict):
        return None
    vals = [counts.get(k) for k in (*CLASSES, "unstated")]
    if not all(v is None or _nonneg_int(v) for v in vals):
        return None
    return sum(int(v or 0) for v in vals)


def _far(a: int, b: int) -> bool:
    return abs(a - b) >= DRIFT_MIN_ROWS and abs(a - b) > DRIFT * max(a, b, 1)


def below_floor(rep: dict | None) -> bool:
    lab = _labelled(((rep or {}).get("doc") or {}).get("counts"))
    return lab is not None and lab < LABEL_FLOOR


def blocker(rep: dict | None) -> str | None:
    un = ((rep or {}).get("doc") or {}).get("unlabeled")
    bl = (un if isinstance(un, dict) else {}).get("blocker")
    return bl if bl in BLOCKERS and below_floor(rep) else None


def method_streak(bid: str) -> int:
    n = 0
    for r in reports(bid, REPAIR_MAX + 2):
        if blocker(r) != "method":
            break
        n += 1
    return n


def store_report(b: dict, doc: dict, run_id: str | None = None, now: float | None = None) -> int:
    now = now or time.time()
    bid = b["id"]
    doc = {**doc, "updated_at": doc.get("updated_at") or time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(now))}
    rid = db.insert("label_reports", {"business_id": bid, "at": now, "run_id": run_id, "doc": db.jdump(doc)})
    old = db.q("SELECT id FROM label_reports WHERE business_id=? ORDER BY id DESC LIMIT -1 OFFSET ?",
               (bid, REPORTS_KEPT))
    if old:
        db.x(f"DELETE FROM label_reports WHERE id IN ({','.join('?' * len(old))})", [r["id"] for r in old])
    sales = ((_measured(bid) or {}).get("sales") or {}).get("rows")
    seen = {} if state(bid).get("settled_seen") is not None else {"settled_seen": _settled_count(bid)}
    _set_state(bid, failures=0, held="", last_error=None, sales_rows_at_pass=int(sales) if sales else None,
               pending="", **seen)
    try:
        from . import predictions
        predictions.sync(db.business(bid) or b)
    except Exception:
        pass
    return rid


def latest(bid: str) -> dict | None:
    """The newest report: {id, at, run_id, doc}."""
    r = db.q1("SELECT * FROM label_reports WHERE business_id=? ORDER BY id DESC LIMIT 1", (bid,))
    return {**r, "doc": db.jload(r["doc"], {}) or {}} if r else None


def declares_grades(bid: str) -> bool:
    try:
        r = db.q1("SELECT EXISTS(SELECT 1 FROM (SELECT doc FROM label_reports WHERE business_id=? ORDER BY id DESC "
                  "LIMIT 1) r, json_each(COALESCE(CASE WHEN json_valid(r.doc) THEN CASE WHEN json_type(r.doc, "
                  "'$.methods') = 'array' THEN json_extract(r.doc, '$.methods') END END, '[]')) j WHERE CASE WHEN "
                  "j.type = 'object' THEN json_type(j.value, '$.exit_evidence') END = 'text') d", (bid,))
    except Exception:
        return False
    return bool((r or {}).get("d"))


def reports(bid: str, n: int = 2) -> list[dict]:
    return [{**r, "doc": db.jload(r["doc"], {}) or {}} for r in
            db.q("SELECT * FROM label_reports WHERE business_id=? ORDER BY id DESC LIMIT ?", (bid, n))]


def first_report_at(bid: str) -> float | None:
    r = db.q1("SELECT MIN(at) at FROM label_reports WHERE business_id=?", (bid,))
    return float(r["at"]) if r and r["at"] else None


def _measured(bid: str) -> dict:
    return db.jload((db.q1("SELECT measured FROM data_status WHERE business_id=?", (bid,)) or {}).get("measured"),
                    {}) or {}


def measured_classes(bid: str, totals: dict | None = None) -> dict | None:
    t = totals if totals is not None else profile.totals(bid)
    lab = (t or {}).get("labels")
    if not isinstance(lab, dict) or not any(k in lab for k in COUNT_KEYS):
        return None
    return {k: int(lab.get(k) or 0) for k in COUNT_KEYS}


def profile_current(b: dict, t: dict | None) -> bool:
    sig = (t or {}).get("sig")
    if not isinstance(sig, list) or not sig or not b.get("folder"):
        return False
    try:
        return sig[0] == profile_child.file_sigs(b["folder"])[0]
    except Exception:
        return False


def classes(b: dict, rep: dict | None = None, measured: dict | None = None) -> dict:
    bid = b["id"]
    meas = measured if measured is not None else _measured(bid)
    hist = meas.get("history") or {}
    rows = hist.get("rows") if isinstance(hist.get("rows"), int) else None
    t = profile.totals(bid)
    mc = measured_classes(bid, t or {})
    rep = rep if rep is not None else latest(bid)
    if mc is not None:
        current = profile_current(b, t)
        if current or not rep or float(rep["at"]) <= float(t.get("at") or 0):
            lab = sum(mc[k] for k in (*CLASSES, "unstated"))
            return {"counts": mc, "source": "measured", "rows": lab + mc["none"], "labelled": lab, "at": t.get("at"),
                    "stale": not current}
    if rep:
        c = rep["doc"].get("counts") or {}
        counts = {k: int(c.get(k) or 0) for k in COUNT_KEYS}
        lab = sum(counts[k] for k in (*CLASSES, "unstated"))
        if rows is not None:
            rows = max(rows, lab)
            counts["none"] = rows - lab
        return {"counts": counts, "source": "report", "rows": rows if rows is not None else lab + counts["none"],
                "labelled": lab, "at": rep.get("at"), "stale": False}
    lab = hist.get("labeled_rows") if isinstance(hist.get("labeled_rows"), int) else 0
    counts = {k: 0 for k in COUNT_KEYS}
    counts["unstated"] = lab
    counts["none"] = max((rows or 0) - lab, 0)
    return {"counts": counts, "source": "none", "rows": max(rows or 0, lab), "labelled": lab,
            "at": _measured_at(bid) if rows else None, "stale": False}


def _measured_at(bid: str) -> float | None:
    r = db.q1("SELECT measured_at FROM data_status WHERE business_id=?", (bid,))
    return float(r["measured_at"]) if r and r.get("measured_at") else None


def outcome_line(cl: dict) -> str:
    return profile.outcome_line(cl["counts"]) if cl.get("rows") else "No history rows yet"


def counts(b: dict) -> dict | None:
    cl = classes(b)
    if not cl["rows"] and not cl["labelled"]:
        return None
    sp = unsettled_split(b)
    return {**cl["counts"], "rows": cl["rows"], "at": cl.get("at"), "source": cl["source"],
            "label": split_outcome_line(cl, sp), **({"unsettled": _unsettled_part(cl, sp)} if sp["horizon"] else {})}


def _split_line(counts: dict) -> str:
    return " · ".join(profile.split(counts))



UNSETTLED_UI = {
    "outcomes": {"one": "{n} outcome", "many": "{n} outcomes"},
    "rows": {"one": "{n} row", "many": "{n} rows"},
    "deals": {"one": "{n} deal", "many": "{n} deals"},
    "menus": {"one": "{n} unsettled menu", "many": "{n} unsettled menus"},
    "left_out": "P34 leaves those out{until}",
    "until_none": _unsettled.WORDS["until_none"],
    "none_settled": "No settled history {unit} yet",
    "learned": ("({u} of them in unsettled menus: P34 learns those as open outcomes; the oldest stays unsettled "
                "{until})"),
    "pending": "which of them are in unsettled menus is counted with the next history profile",
    "share_apart": "Not counted in the bar: {deals} in {menus} — sent as they are; P34 leaves them out{until}",
    "share_learned": ("{n} of these deals are in {menus}: P34 learns them as open outcomes; the oldest stays "
                      "unsettled {until}"),
    "share_pending": "Which of these deals are in unsettled menus is counted with the next history profile",
    "share_empty": "No settled deal yet: every deal is in an unsettled menu, which P34 leaves out{until}.",
    "step1_menus": "{menus}: {split}",
    "step1_rows": "{rows} ({u} in unsettled menus)",
    "step1_pending": "which are unsettled is counted with the next history profile",
    "method_rows": "{rows} ({u} in unsettled menus)",
    "method_tip": " — {u} of them in unsettled menus (P34 leaves those out{until})",
}
_TOTALS = object()


def _unit(kind: str, n: Any) -> str:
    n = int(n or 0)
    return UNSETTLED_UI[kind]["one" if n == 1 else "many"].format(n=_n(n))


def not_counted(u: Any, kind: str = "outcomes") -> str:
    if not int(u or 0):
        return ""
    from . import unsettled
    unit = _unit(kind, u) if kind in ("outcomes", "rows", "deals") else _n(int(u))
    return unsettled.WORDS["not_counted"].format(n="", u=unit).strip()


def unsettled_split(b: dict, t: Any = _TOTALS) -> dict:
    out: dict[str, Any] = {"block": None, "state": "none", "horizon": None, "learned": False, "total": None,
                           "unsettled": None, "counted": None, "sales": None, "until": ""}
    try:
        bid = b["id"]
        t = profile.totals(bid) if t is _TOTALS else t
        blk = profile.block(bid, b, (t or {}).get("sig"))
        out["block"] = blk
        h = blk.get("horizon")
        if not h:
            return out
        sp = profile.split_totals(t, blk)
        out.update(horizon=h, learned=bool(sp["learned"]), total=sp["total"], unsettled=sp["unsettled"],
                   counted=sp["counted"])
        if not sp["known"]:
            out["state"] = "pending"
            return out
        un = sp["unsettled"] or {}
        if not (un.get("rows") or un.get("menus")):
            out["state"] = "settled"
            return out
        out["state"] = "learned" if sp["learned"] else "apart"
        out["until"] = profile.until_first(bid, blk) or _unsettled.WORDS["until_none"]
        part = (t or {}).get("unsettled") if isinstance((t or {}).get("unsettled"), dict) else {}
        s = part.get("sales")
        if isinstance(s, dict):
            out["sales"] = {"rows": int(s.get("rows") or 0), "speculated": int(s.get("speculated") or 0)}
    except Exception:
        from . import unsettled
        blk = out["block"] if isinstance(out["block"], dict) else {
            "horizon": None, "t_hours": None, "anchor": None, "learned": False, "words": unsettled.WORDS}
        h = blk.get("horizon")
        return {**out, "block": blk, "state": "pending" if h else "none", "horizon": h or None,
                "learned": bool(blk.get("learned")) if h else False, "unsettled": None, "counted": None,
                "sales": None, "until": "", "total": out["total"] if h else None}
    return out


def _unsettled_part(cl: dict, sp: dict | None) -> dict | None:
    st = (sp or {}).get("state")
    un = (sp or {}).get("unsettled") if st in ("apart", "learned") else None
    if not isinstance(un, dict) or cl.get("source") != "measured":
        return None
    return {"rows": int(un.get("rows") or 0), "labelled": int(un.get("labelled") or 0),
            "menus": int(un.get("menus") or 0), "until": sp.get("until") or "", "horizon": sp.get("horizon"),
            "learned": st == "learned"}


def _count_part(part: dict | None) -> dict | None:
    """A part of unsettled_split as the card's `counts` carry it: {rows, labelled, menus, deals, by_class}."""
    if not isinstance(part, dict):
        return None
    return {"rows": int(part.get("rows") or 0), "labelled": int(part.get("labelled") or 0),
            "menus": int(part.get("menus") or 0), "deals": int(part.get("deals") or 0),
            "by_class": {k: int((part.get("labels") or {}).get(k) or 0) for k in COUNT_KEYS}}


def split_outcome_line(cl: dict, sp: dict | None) -> str:
    base = outcome_line(cl)
    st = (sp or {}).get("state")
    if not (sp or {}).get("horizon") or st == "none":
        return base
    if st == "pending" or cl.get("source") != "measured":
        return f"{base} — {UNSETTLED_UI['pending']}" if cl.get("rows") or cl.get("labelled") else base
    un = sp.get("unsettled") or {}
    if st == "learned":
        return f"{base} " + UNSETTLED_UI["learned"].format(
            u=_n(un["labelled"]), until=_unsettled.out_until(sp.get("until"), 1).strip()) if un.get("labelled") else base
    if st != "apart":
        return base
    c = (sp.get("counted") or {}).get("labels") or {}
    head = profile.outcome_line(c) if sum(int(v or 0) for v in c.values()) else \
        UNSETTLED_UI["none_settled"].format(unit="rows")
    apart = not_counted(un["labelled"], "outcomes") if un.get("labelled") else not_counted(un.get("rows"), "rows")
    return f"{head} {apart}; " + UNSETTLED_UI["left_out"].format(
        until=_unsettled.out_until(sp.get("until"), un.get("menus") or 2))



STATE_DEFAULT = {"days": None, "days_by": "", "days_at": None, "run_id": None, "run_trigger": "", "run_at": None,
                 "run_judged": 1, "failures": 0, "last_error": None, "held": "", "pending": "", "pending_at": None,
                 "drift_report": None, "sales_rows_at_pass": None, "settled_seen": None, "eligible_at": None,
                 "answers": "[]", "deeper": "{}", "stuck_report": None, "declare_at": None, "updated_at": 0.0}
_state_lock = threading.Lock()


def state(bid: str) -> dict:
    r = db.q1("SELECT * FROM label_state WHERE business_id=?", (bid,))
    return {**STATE_DEFAULT, "business_id": bid, **(r or {})}


def _set_state(bid: str, **fields: Any) -> None:
    with _state_lock:
        fields["updated_at"] = time.time()
        if db.q1("SELECT 1 FROM label_state WHERE business_id=?", (bid,)):
            db.update("label_state", "business_id", bid, fields)
        else:
            db.insert("label_state", {**{k: v for k, v in STATE_DEFAULT.items()}, "business_id": bid, **fields})


def period_days(bid: str, st: dict | None = None) -> float:
    """The revision period in days (0 = off): the business's own choice, else the install's setting (default 7)."""
    st = st or state(bid)
    if st.get("days") is not None:
        return float(st["days"])
    try:
        return float(db.get_setting("label_revision_days", DEFAULT_DAYS))
    except (TypeError, ValueError):
        return float(DEFAULT_DAYS)


def set_days(b: dict, days: Any, who: str = caller.MEMBER) -> str:
    """The member's (or their agent's) revision period."""
    try:
        d = float(days)
    except (TypeError, ValueError):
        d = -1.0
    if d not in DAYS_CHOICES:
        raise ValueError("days: one of " + ", ".join("off (0)" if c == 0 else str(c) for c in DAYS_CHOICES))
    bid = b["id"]
    cur = period_days(bid)
    if not caller.is_member(who) and (d and (not cur or d < cur)):
        raise ValueError("An agent may only revise the outcomes less often (or switch it off) — more frequent "
                         "revisions are the member's choice: they spend robot credits.")
    _set_state(bid, days=d, days_by=who, days_at=time.time(),
               **({"failures": 0, "held": ""} if d else {}))
    said = f"Outcomes are revised {_days_words(d)}" + ("" if d else " — “Revise the outcomes now” runs one")
    events.emit("user", f"{said} (by {who})", business_id=bid)
    events.state(bid, "data")
    return said + "."



def _stage_i(b: dict) -> int:
    return prompts.STAGES.index(b["stage"]) if b.get("stage") in prompts.STAGES else 0


def eligible(b: dict, rep: dict | None = None) -> bool:
    """Step 3 applies: the business is past Collect data, or it already reported its labels once (a business at Collect waiting for outcomes keeps looking)."""
    if _stage_i(b) > prompts.STAGES.index("collect"):
        return True
    return bool(rep if rep is not None else latest(b["id"]))


def active_pass(bid: str) -> dict | None:
    return db.q1("SELECT * FROM runs WHERE business_id=? AND role=? AND status IN ('queued','running') "
                 "ORDER BY created_at DESC LIMIT 1", (bid, ROLE))


def base_refusal(b: dict | None, *, scheduled: bool = True) -> str | None:
    if not b:
        return "unknown business"
    if b.get("status") == "archived":
        return WORDS["archived"]
    if not b.get("started"):
        return WORDS["not_started"]
    if not flags.data_on(b):
        return WORDS["data_off"]
    if b.get("status") not in (("running", "waiting_data") if scheduled else
                               ("running", "waiting_data", "needs_user", "limited", "escalated")):
        return WORDS["status"].format(status=b.get("status"))
    return None


def gate(b: dict, *, scheduled: bool, need: float | None = None) -> str | None:
    from . import ops, projections
    if (db.get_setting("budget_state", {}) or {}).get("paused"):
        return WORDS["budget_pause"]
    if not ops.work_allowed():
        return WORDS["machine"]
    if not safety.setting("robots_enabled"):
        return WORDS["robots_off"]
    for cap_key, bid, what in (("daily_llm_usd_per_business", b["id"], "this business"),
                               ("daily_llm_usd_total", None, "this install")):
        cap = float(safety.setting(cap_key) or 0)
        if cap <= 0:
            continue
        spent = safety.spent_today(bid)
        want = max(projections.RESERVE, projections.SCHEDULED_SHARE * cap) if scheduled else projections.RESERVE
        if need:
            want = max(want, float(need))
        if cap - spent < want:
            if need and float(need) > cap:
                return WORDS["over_cap"].format(cost=_cost_words(float(need)), what=what, cap=safety.fmt_cost(cap))
            sp = f"${spent:.2f}" if account.llm_provider() == "byok" else f"{spent:.2f}"
            return WORDS["spend" if scheduled else "spend_now"].format(what=what, spent=sp, cap=safety.fmt_cost(cap))
    return None


def _settled_count(bid: str) -> int:
    """Our own positions of the business that settled or closed."""
    return int((db.q1("SELECT COUNT(*) n FROM positions WHERE business_id=? AND status IN ('settled','closed')",
                      (bid,)) or {}).get("n") or 0)


def _settled_new(bid: str, st: dict) -> bool:
    """A position settled since the last pass: more settled positions than the last pass was queued with (None before any pass or report set the mark: none is new)."""
    seen = st.get("settled_seen")
    return seen is not None and _settled_count(bid) > int(seen)


def _answers(st: dict) -> list[int]:
    return [int(t) for t in (db.jload(st.get("answers"), []) or []) if isinstance(t, (int, float))]


def trigger(b: dict, st: dict | None = None, now: float | None = None, rep: dict | None = None) -> str | None:
    now = now or time.time()
    bid = b["id"]
    st = st or state(bid)
    rep = rep if rep is not None else latest(bid)
    days = period_days(bid, st)
    if not days or int(st.get("failures") or 0) >= FAIL_MAX or not eligible(b, rep):
        return None
    last = max(float(rep["at"]) if rep else 0.0, float(st.get("run_at") or 0))
    if not rep:
        return "first" if now - float(st.get("run_at") or 0) >= FIRST_GAP_S else None
    if _answers(st):
        return "answer"
    ran = float(st.get("run_at") or 0)
    if now - ran >= ISSUES_GAP_S and label_issues.due(bid, ran):
        return "issues"
    soon = now - last >= TRIGGER_GAP_S
    if soon and st.get("pending") in ("unclassified", "drift") and pending_holds(b, st["pending"], now):
        return st["pending"]
    if soon and _settled_new(bid, st):
        return "settled"
    if soon and blocker(rep) == "method" and method_streak(bid) <= REPAIR_MAX:
        return "repair"
    if soon:
        lab, spec = _speculation(b, rep)
        sales = ((_measured(bid).get("sales") or {}).get("rows"))
        base = st.get("sales_rows_at_pass")
        if lab and spec >= SPECULATED_SHARE * lab and sales and base and sales >= (1 + SALES_GROWTH) * float(base):
            return "growth"
    if now - last >= days * DAY:
        return "period"
    if now - ran >= TRIGGER_GAP_S and declare_due(st, rep):
        return "declare"
    return None


def declare_spaced(now: float | None = None) -> bool:
    """Whether a `declare` pass was queued install-wide less than DECLARE_SPACING_S ago (the next one waits)."""
    now = now or time.time()
    r = db.q1("SELECT MAX(declare_at) t FROM label_state")
    t = float((r or {}).get("t") or 0)
    return 0 < now - t < DECLARE_SPACING_S


def declare_due(st: dict, rep: dict | None) -> bool:
    return st.get("declare_at") is None and bool(rep) and declarations_missing((rep or {}).get("doc"))


def _speculation(b: dict, rep: dict) -> tuple[int, int]:
    t = profile.totals(b["id"])
    g = (t or {}).get("groups")
    if isinstance(g, dict) and sum(int(v or 0) for v in g.values()) > 0 and profile_current(b, t):
        return sum(int(g.get(c) or 0) for c in (*CLASSES, "unstated")), int(g.get("speculated") or 0)
    c = rep["doc"].get("counts") or {}
    return (_labelled(c) or 0), (int(c.get("speculated") or 0) if _nonneg_int(c.get("speculated")) else 0)


def pending_holds(b: dict, why: str, now: float | None = None) -> bool:
    if why == "unclassified":
        return unclassified(b, now) is not None
    if why == "drift":
        return report_drift(b) is not None
    return False


def next_at(b: dict, st: dict | None = None, rep: dict | None = None) -> float | None:
    """When the next scheduled revision is due (a trigger can bring it forward) — None while off, stopped or before step 3 applies."""
    st = st or state(b["id"])
    rep = rep if rep is not None else latest(b["id"])
    days = period_days(b["id"], st)
    if not days or int(st.get("failures") or 0) >= FAIL_MAX or not eligible(b, rep):
        return None
    if not rep:
        return float(st.get("run_at") or 0) + FIRST_GAP_S if st.get("run_at") else time.time()
    return max(float(rep["at"]), float(st.get("run_at") or 0)) + days * DAY


def held_words(b: dict, st: dict | None = None, rep: dict | None = None) -> str | None:
    """Why a due pass does not run now (None: nothing holds it) — the schedule's own state first, then the gates."""
    bid = b["id"]
    st = st or state(bid)
    if not period_days(bid, st):
        return WORDS["off"]
    if int(st.get("failures") or 0) >= FAIL_MAX:
        return WORDS["failures"].format(n=int(st["failures"]))
    why = base_refusal(b)
    if why:
        return why
    if not eligible(b, rep):
        return WORDS["before"]
    from . import orchestrator
    if orchestrator.main_active(bid):
        return WORDS["main"]
    return gate(b, scheduled=True)



def _answers_block(ids: list[int], b: dict | None = None) -> str:
    if not ids:
        return ""
    rows = db.q(f"SELECT id, title, answer, answered_by FROM tasks WHERE id IN ({','.join('?' * len(ids))}) "
                "AND status='answered' ORDER BY id", ids)
    if not rows:
        return ""
    out = ["", "ANSWERS ABOUT OUTCOMES (questions asked with `--outcomes`) — use them in this pass:"]
    for r in rows:
        out.append(f"- {prompts.answered(r.get('answered_by'), r['title'])}:\n  > "
                   + str(r.get("answer") or "").strip().replace("\n", "\n  > "))
    check = prompts.instrument_check(b)
    if check:
        out.append(check)
    return "\n".join(out) + "\n"


def _words(table: dict, key: str, by: str | None) -> str:
    w = table.get(key, key)
    return w.replace("{by}", by or "the member's agent") if "{by}" in w else w


def pass_prompt(b: dict, trigger_key: str, *, steer: str | None = None, by: str | None = None,
                why: str | None = None, answers: list[int] | None = None) -> str:
    extra = f"WHY NOW: {_words(ROBOT_WHY, trigger_key, by)}."
    if trigger_key == "deeper":
        extra += ("\nDEEPER PASS: the member chose your highest supported thinking effort. Take the time to "
                  "question each method's evidence, look for outcome sources not used yet, and for every speculated "
                  "method say what would replace it.")
        if why:
            extra += "\nThe robot that asked for it said:\n> " + why.strip().replace("\n", "\n> ")
    elif trigger_key in ("measure", "measure_robot") and why:
        extra += "\nThe measure trigger(s) that fired:\n> " + why.strip().replace("\n", "\n> ")
    elif trigger_key == "audit" and why:
        extra += "\n" + why.strip()
    elif trigger_key == "declare":
        miss = _declaration_warnings(((latest(b["id"]) or {}).get("doc")), missing=True)
        if miss:
            extra += "\nYour newest labels report does not declare:\n" + "\n".join(f"- {w}" for w in miss)
    extra += _answers_block(answers or [], b)
    try:
        if b.get("risk_brief"):
            from . import risk_step
            extra += prompts.risk_block(risk_step.context(b))
    except Exception as e:
        events.emit("error", f"the risk strategy could not be added to the pass: {e}", business_id=b["id"])
    try:
        extra += label_issues.robot_block(b["id"])
    except Exception as e:
        events.emit("error", f"the open labelling items could not be added to the pass: {e}", business_id=b["id"])
    return prompts.action_prompt(ROLE, steer, extra, by=by)


def queue_pass(b: dict, trigger_key: str, *, member: bool = False, by: str | None = None, steer: str | None = None,
               why: str | None = None) -> str | None:
    """Queue one `label_revision` run (None when one is already queued or running for the business)."""
    bid = b["id"]
    if active_pass(bid):
        return None
    st = state(bid)
    ans = _answers(st)
    prompt = pass_prompt(b, trigger_key, steer=steer, by=by, why=why, answers=ans)
    deeper = trigger_key == "deeper"
    title = TITLE + (f" · deeper ({DEEP_LABEL})" if deeper else "")
    meta = {"labels": {"trigger": trigger_key, "by": by or ""}, **({"member": True} if member else {}),
            **({"effort_pin": DEEP_EFFORT} if deeper else {})}
    with _queue_lock:
        if active_pass(bid):
            return None
        rid = codex_runner.new_run(bid, kind="subtask", role=ROLE, title=title, prompt=prompt, stage=b["stage"],
                                   meta=meta)
        now = time.time()
        _set_state(bid, run_id=rid, run_trigger=trigger_key, run_at=now, run_judged=0, held="", answers="[]",
                   settled_seen=_settled_count(bid),
                   **({"pending": "", "pending_at": None} if trigger_key in ("unclassified", "drift", *ON_REQUEST)
                      else {}),
                   **({"declare_at": now} if trigger_key == "declare" else {}),
                   **({"failures": 0} if member else {}))
    events.emit("supervisor", f"“{title}” queued — {_words(TRIGGER_WORDS, trigger_key, by)}", business_id=bid,
                run_id=rid)
    events.state(bid, "data")
    return rid


def revise_now(b: dict, steer: str | None = None, who: str = caller.MEMBER) -> dict:
    why = base_refusal(b, scheduled=False) or gate(b, scheduled=False)
    if why:
        return {"ok": False, "detail": why}
    if active_pass(b["id"]):
        return {"ok": False, "detail": WORDS["busy"]}
    mine = caller.is_member(who)
    rid = queue_pass(b, "member" if mine else "agent", member=mine, by=caller.third_person(who), steer=steer)
    if not rid:
        return {"ok": False, "detail": WORDS["busy"]}
    return {"ok": True, "run_id": rid}


def request(bid: str, why: str, now: float | None = None) -> bool:
    """The state review asks for a pass (unclassified, drift): the scheduler takes it as a trigger, at most once a day."""
    now = now or time.time()
    st = state(bid)
    if st.get("pending") == why or (st.get("pending_at") and now - float(st["pending_at"]) < TRIGGER_GAP_S):
        return False
    _set_state(bid, pending=why, pending_at=now)
    return True



_LAST = {"at": 0.0}
_STARTED = time.time()
_pass_lock = threading.Lock()
_queue_lock = threading.Lock()
_auto_lock = threading.RLock()


def _deploy_pass(bid: str, st: dict) -> dict | None:
    """Only the outstanding scheduled pass, interrupted by the app itself."""
    if not st.get("run_id") or not st.get("run_at") or st.get("run_trigger") in ON_REQUEST:
        return None
    r = db.q1("SELECT * FROM runs WHERE business_id=? AND id=? AND role=? AND status='interrupted' "
              "AND started_at IS NOT NULL AND COALESCE(signal,'')=''", (bid, st["run_id"], ROLE))
    meta = db.jload(r["meta"], {}) if r else {}
    if (not meta.get("app_stop") or meta.get("member") or not st.get("run_trigger")
            or (meta.get("labels") or {}).get("trigger") != st["run_trigger"]):
        return None
    if db.q1("SELECT 1 FROM label_reports WHERE business_id=? AND at>=? LIMIT 1", (bid, st["run_at"])):
        return None
    if db.q1("SELECT 1 FROM runs WHERE business_id=? AND role=? AND created_at>? LIMIT 1",
             (bid, ROLE, r["created_at"])):
        return None
    return r


def _judge(b: dict, st: dict) -> dict | None:
    """A pass the app queued has ended (with every continuation of it — an answer, an outage retry): a labels report since it was queued is a success."""
    bid = b["id"]
    legacy = st.get("run_judged") and st.get("last_error") == "the pass ended without a labels report: interrupted"
    if not st.get("run_judged") or legacy:
        r = _deploy_pass(bid, st)
        if r:
            from . import orchestrator
            days = period_days(bid, st)
            current = days and time.time() - st["run_at"] < days * DAY
            if legacy and not current:
                return None
            restarts = int(db.jload(r["meta"], {}).get("restart_resumes") or 0)
            resume = current and restarts < orchestrator.RESTART_RESUMES_MAX
            if legacy:
                _set_state(bid, run_judged=int(not resume), failures=max(0, int(st["failures"]) - 1), last_error=None)
            elif not resume and not codex_runner.memory_stopped(r):
                _set_state(bid, run_judged=1)
            if resume or not codex_runner.memory_stopped(r):
                return r if resume else None
    if st.get("run_judged") in (None, 1) or not st.get("run_at"):
        return
    since = float(st["run_at"])
    if db.q1("SELECT 1 FROM runs WHERE business_id=? AND role=? AND status IN ('queued','running') AND created_at>=? "
             "LIMIT 1", (bid, ROLE, since - 1)):
        return
    if db.q1("SELECT 1 FROM label_reports WHERE business_id=? AND at>=? LIMIT 1", (bid, since)):
        _set_state(bid, run_judged=1, failures=0, last_error=None)
        return
    r = db.q1("SELECT status, signal, signal_reason, summary, error, started_at FROM runs WHERE id=?",
              (st.get("run_id"),)) or {}
    if r.get("status") in ("stopped", "interrupted") and not r.get("started_at"):
        _set_state(bid, run_judged=1)
        return
    err = (r.get("error") or r.get("signal_reason") or r.get("summary") or r.get("status") or "ended")
    n = int(st.get("failures") or 0) + 1
    _set_state(bid, run_judged=1, failures=n, last_error=f"the pass ended without a labels report: {str(err)[:300]}")
    events.emit("supervisor", f"“{TITLE}” ended without a labels report ({n} in a row)", business_id=bid)
    if n >= FAIL_MAX:
        db.notify(bid, "warn", f"“{b['name']}”: {WORDS['failures'].format(n=n)}")


def _stop_stale(b: dict, now: float) -> None:
    """A scheduled pass still queued when its reason went (DATA off, archived, not started, the business no longer running or waiting for data, the revision switched off) or after QUEUED_MAX_S."""
    r = db.q1("SELECT * FROM runs WHERE business_id=? AND role=? AND status='queued' ORDER BY created_at LIMIT 1",
              (b["id"], ROLE))
    meta = (db.jload(r.get("meta"), {}) or {}) if r else {}
    if not r or meta.get("member") or (meta.get("labels") or {}).get("trigger") in ON_REQUEST:
        return
    why = base_refusal(b) or (None if period_days(b["id"]) else "the outcomes' revision was switched off")
    if why or now - float(r["created_at"] or now) > QUEUED_MAX_S:
        codex_runner.stop(r["id"], f"no longer due: {why or 'queued for over 12 hours'}")


def _busy_install() -> bool:
    """A side estimate (a projection, an estimator, a labelling pass) is queued or running somewhere: the scheduler queues no other pass (one at a time install-wide; a slot stays free for menus)."""
    from . import orchestrator
    roles = (*orchestrator.SIDE_ESTIMATES, ROLE)
    return bool(db.q1(f"SELECT 1 FROM runs WHERE status IN ('queued','running') AND role IN "
                      f"({','.join('?' * len(roles))}) LIMIT 1", roles))


def run_pass(now: float | None = None) -> dict:
    """One pass of the schedule: judge ended passes, stop stale ones, record why a due pass waits, and queue the most overdue due pass (first passes first) — only while no side estimate is queued or running."""
    from . import orchestrator
    now = now or time.time()
    due: list[tuple[int, float, dict, str]] = []
    resumes = {}
    with _pass_lock:
        for b in db.businesses():
            if b.get("status") == "archived":
                continue
            with _queue_lock:
                resume = _judge(b, state(b["id"]))
            _stop_stale(b, now)
            st = state(b["id"])
            rep = latest(b["id"])
            if st.get("eligible_at") is None and b.get("started") and eligible(b, rep):
                _set_state(b["id"], eligible_at=now)
                st = state(b["id"])
            t = trigger(b, st, now, rep)
            if resume and not _answers(st) and eligible(b, rep) and int(st.get("failures") or 0) < FAIL_MAX:
                resumes[b["id"]] = resume
                t = st["run_trigger"]
            if not t:
                if st.get("held") and not active_pass(b["id"]):
                    _set_state(b["id"], held="")
                continue
            if active_pass(b["id"]):
                continue
            why = base_refusal(b) or (WORDS["main"] if orchestrator.main_active(b["id"]) else None) \
                or gate(b, scheduled=True)
            if why:
                if st.get("held") != why:
                    _set_state(b["id"], held=why)
                continue
            last = max(float(rep["at"]) if rep else 0.0, float(st.get("run_at") or 0))
            due.append((-1 if b["id"] in resumes else 0 if t == "first" else 1, last, b, t))
        if any(d[3] == "declare" for d in due) and declare_spaced(now):
            for d in [d for d in due if d[3] == "declare" and d[2]["id"] not in resumes]:
                due.remove(d)
                if state(d[2]["id"]).get("held") != WORDS["declare_spaced"]:
                    _set_state(d[2]["id"], held=WORDS["declare_spaced"])
        queued = None
        if due and not _busy_install():
            due.sort(key=lambda x: (x[0], x[1]))
            _, _, b, t = due[0]
            prior = resumes.get(b["id"])
            if prior:
                with _queue_lock:
                    bid = b["id"]
                    cur, st = db.business(bid), state(bid)
                    if (not base_refusal(cur) and period_days(bid, st) and not _answers(st) and not st["run_judged"] and
                            not orchestrator.main_active(bid) and not gate(cur, scheduled=True) and
                            not _busy_install() and _deploy_pass(bid, st) == prior):
                        queued = orchestrator._resume_side(cur, prior, db.jload(prior["meta"], {}))
                        if queued:
                            _set_state(bid, run_id=queued, held="")
            else:
                queued = queue_pass(b, t)
            for _, _, o, _t in due[1:]:
                if state(o["id"]).get("held") != WORDS["turn"]:
                    _set_state(o["id"], held=WORDS["turn"])
        elif due:
            for _, _, o, _t in due:
                if state(o["id"]).get("held") != WORDS["turn"]:
                    _set_state(o["id"], held=WORDS["turn"])
    return {"queued": queued, "due": [d[2]["id"] for d in due]}


def tick(now: float | None = None) -> None:
    import os
    from . import ops
    if os.environ.get("HCB_LABELS", "on") == "off" or not ops.work_allowed():
        return
    now = now or time.time()
    if now - _LAST["at"] < TICK_S or now - _STARTED < START_GRACE_S:
        return
    _LAST["at"] = now
    try:
        run_pass(now)
    except llm.BudgetExhausted:
        raise
    except Exception as e:
        events.emit("error", f"the outcomes' revision schedule failed: {type(e).__name__}: {e}")
    try:
        retry_held(now)
    except Exception as e:
        events.emit("error", f"a waiting senior review of the outcomes could not be tried again: {type(e).__name__}: "
                             f"{e}"[:600])
    try:
        from . import outcome_choice
        outcome_choice.void_back(now)
    except Exception as e:
        events.emit("error", f"withdrawn outcome questions could not be looked at again: {type(e).__name__}: "
                             f"{e}"[:600])
    try:
        from . import outcome_choice
        outcome_choice.anchor_answers(now)
    except Exception as e:
        events.emit("error", f"the stored outcome answers could not be looked at: {type(e).__name__}: {e}"[:600])



def deeper_cost(model: str | None = None) -> float:
    rows = db.q("SELECT tokens_in, tokens_cached, tokens_out FROM runs WHERE role=? AND tokens_in>0 AND status NOT IN "
                "('queued','running') ORDER BY created_at DESC LIMIT 20", (ROLE,))
    if len(rows) >= 3:
        tin = statistics.median(int(r["tokens_in"] or 0) for r in rows)
        cached = statistics.median(int(r["tokens_cached"] or 0) for r in rows)
        tout = statistics.median(int(r["tokens_out"] or 0) for r in rows)
    else:
        tin, cached, tout = DEEPER_TOKENS
    from . import robot_models
    p = robot_models.price(model or robot_models.install_model())
    tout = tout * DEEP_OUTPUT_FACTOR
    return (cached * p["hit"] + max(tin - cached, 0) * p["miss"] + tout * p["out"]) / 1e6


def _pass_refusal(b: dict, model: str) -> str | None:
    from . import dsh_runner, robot_models, runtimes
    rt = runtimes.get(runtimes.effective(b))
    if not rt or rt.id != "hyperc":
        return WORDS["no_pro"]
    try:
        ok, why = rt.ready()
    except Exception as e:
        return f"{WORDS['no_pro']} ({type(e).__name__})"
    if not ok:
        return why or WORDS["no_pro"]
    if not robot_models.is_offered(model):
        return f"{robot_models.label(model)} is not in the robots' model list."
    if not robot_models.effort_for(model, DEEP_EFFORT):
        return f"{robot_models.label(model)} has no selectable thinking effort."
    if runtimes.hyperc_harness({"business_id": b["id"], "role": ROLE}, model) == "dsh":
        if not dsh_runner.available():
            return "DeepSeek Harness is unavailable. Restore DSH or choose Codex in Settings → Agents."
    elif model not in codex_runner.catalog_slugs():
        return f"{robot_models.label(model)} is not in the Codex model list."
    return None


def _pass_label(cost: float) -> str:
    return f"{OPTION_PRO} ({_cost_words(cost)})"


def _pass_option(b: dict) -> dict:
    """Quote and check the same model the business's next run would use, again when the member accepts."""
    from . import robot_models
    resolved = robot_models.resolve(b)
    model = resolved["model"]
    cost = deeper_cost(model)
    why = resolved["why"] if resolved["state"] == "refused" else _pass_refusal(b, model)
    why = why or gate(b, scheduled=False, need=cost)
    return {"ok": not why, "label": _pass_label(cost), "cost": round(cost, 4), "why": why or ""}


def _senior_label(cap: float | None, label: str | None = None) -> str:
    from . import senior
    price = f"up to {senior._cr(float(cap))}" if cap else "no HyperC credits"
    name = label if label and label != senior.SOL else senior.SOL_LABEL
    return f"{OPTION_SENIOR} ({name}, {price})"


def deeper_options(b: dict) -> dict:
    """The Data tab and the member's question share the same two offers and access checks."""
    from . import senior
    pro = _pass_option(b)
    try:
        p = senior.check(b, kind="review")
        cap = p.get("cap")
        sen = {"ok": True, "label": _senior_label(cap, p.get("label")), "cap": cap, "why": ""}
    except senior.Refused as e:
        sen = {"ok": False, "label": f"{OPTION_SENIOR} ({senior.SOL_LABEL})", "cap": None, "why": str(e)}
    except Exception as e:
        sen = {"ok": False, "label": f"{OPTION_SENIOR} ({senior.SOL_LABEL})", "cap": None,
               "why": f"the senior reviewer cannot be reached ({type(e).__name__})"}
    return {"pro": pro, "senior": sen}


def _deeper(st: dict) -> dict:
    return db.jload(st.get("deeper"), {}) or {}


def open_deeper(bid: str) -> dict | None:
    """The open deeper-labelling offer — the supervisor's outcomes question that is not a labelling item's dispute (ref label_issue:<id>, label_issues.py)."""
    return db.q1("SELECT * FROM tasks WHERE business_id=? AND list='question' AND status='open' AND category=? AND "
                 "created_by='supervisor' AND COALESCE(ref, '') NOT LIKE ? ORDER BY id DESC LIMIT 1",
                 (bid, CATEGORY, label_issues.REF + "%"))


def _deeper_question(why: str, choices: dict[str, str]) -> dict:
    """The question text and answer buttons always describe the same offers."""
    lines = ["The robot that labels this market’s outcomes asked for a closer look.", "",
             "> " + why.replace("\n", "\n> "), ""]
    if "pro" in choices:
        lines.append(f"- **{choices['pro']}** — your usual robot uses its highest supported thinking effort to "
                     "check the evidence, look for new outcome sources and revise the labels.")
    if "senior" in choices:
        lines.append(f"- **{choices['senior']}** — the senior reviewer checks how the outcomes were labelled "
                     "without changing them. Your robot then works through the report.")
    lines.extend([f"- **{OPTION_NOT_NOW}** — the robot goes on with what it has.", "",
                  "Only you decide whether to pay for more work. The robot goes on meanwhile."])
    return {"body": "\n".join(lines), "options": db.jdump([*choices.values(), OPTION_NOT_NOW])}


def refresh_deeper_questions() -> None:
    """Update saved offers on startup, including paused businesses."""
    from . import robot_models, senior
    rows = db.q("SELECT t.id, t.business_id, t.options, s.deeper FROM tasks t JOIN label_state s "
                "ON s.business_id=t.business_id WHERE t.list='question' AND t.status='open' AND t.category=? "
                "AND t.created_by='supervisor' AND COALESCE(t.ref,'')='' AND t.title=?", (CATEGORY, DEEPER_TITLE))
    for row in rows:
        d = _deeper(row)
        old = db.jload(row["options"], [])
        if not isinstance(d, dict) or d.get("task") != row["id"] or not isinstance(d.get("why"), str):
            continue
        if not isinstance(old, list) or not all(isinstance(o, str) for o in old) or old[-1:] != [OPTION_NOT_NOW]:
            continue
        choices = {_choice_of(o): o for o in old[:-1]}
        if "not_now" in choices or len(choices) != len(old) - 1:
            continue
        if "pro" in choices and not choices["pro"].startswith(OPTION_PRO):
            model = robot_models.resolve(db.business(row["business_id"]))["model"]
            choices["pro"] = _pass_label(deeper_cost(model))
        if "senior" in choices and senior.SOL_LABEL not in choices["senior"]:
            choices["senior"] = _senior_label(senior.cap())
        if old == [*choices.values(), OPTION_NOT_NOW]:
            continue
        fresh = _deeper_question(d["why"], choices)
        db.x("UPDATE tasks SET body=?, options=? WHERE id=? AND status='open' AND options=?",
             (fresh["body"], fresh["options"], row["id"], row["options"]))


def ask_deeper(b: dict, why: str, run_id: str | None = None, now: float | None = None) -> dict:
    now = now or time.time()
    bid = b["id"]
    why = (why or "").strip()
    if not why:
        raise ValueError("--why is required: what is hard about these outcomes, and what a deeper pass should look at")
    if len(why) > 2000:
        raise ValueError("--why: at most 2,000 characters — the details belong in research/LABELS.md")
    have = open_deeper(bid)
    if have:
        return {"ok": True, "id": have["id"], "stored": "unchanged", "note": WORDS["deeper_open"].format(tid=have["id"])}
    st = state(bid)
    d = _deeper(st)
    if d.get("answer") == "not_now" and d.get("answered_at") and now - float(d["answered_at"]) < DECLINED_QUIET_S:
        raise ValueError(WORDS["deeper_declined"].format(ago=_ago(d["answered_at"], now),
                                                         after=_clock(float(d["answered_at"]) + DECLINED_QUIET_S)))
    opts = deeper_options(b)
    choices = {k: o["label"] for k, o in opts.items() if o["ok"]}
    if not choices:
        raise ValueError(WORDS["deeper_none"].format(why="; ".join(o["why"] for o in opts.values() if o["why"])))
    register_hooks()
    tid = db.insert("tasks", {"business_id": bid, "list": "question", "title": DEEPER_TITLE,
                              **_deeper_question(why, choices), "links": db.jdump([]), "owner": "user",
                              "status": "open", "created_by": "supervisor", "category": CATEGORY, "ref": "",
                              "holds": "nothing", "created_at": now, "updated_at": now})
    _set_state(bid, deeper=db.jdump({"task": tid, "asked_at": now, "why": why[:2000], "run_id": run_id}))
    db.notify(bid, "info", f"“{b['name']}”: the robot asks whether to think deeper about the outcomes.", task_id=tid)
    events.emit("supervisor", f"question #{tid}: {DEEPER_TITLE}", business_id=bid, run_id=run_id)
    events.state(bid, "tasks")
    return {"ok": True, "id": tid, "stored": "applied",
            "note": "The member decides (it costs credits); do not wait — go on with what you have. A deeper pass or a "
                    "senior review starts only when they choose it."}


def start_deeper(b: dict, choice: str, who: str = caller.MEMBER, why: str | None = None) -> dict:
    from . import senior
    if not caller.is_member(who):
        return {"ok": False, "detail": WORDS["agent_deeper"], "status": 403}
    bid = b["id"]
    why = why if why is not None else _deeper(state(bid)).get("why")
    if choice == "pro":
        refusal = base_refusal(b, scheduled=False) or _pass_option(b)["why"]
        if refusal:
            return {"ok": False, "detail": refusal}
        if active_pass(bid):
            return {"ok": False, "detail": WORDS["busy"]}
        rid = queue_pass(b, "deeper", member=True, by=caller.third_person(who), why=why)
        if not rid:
            return {"ok": False, "detail": WORDS["busy"]}
        return {"ok": True, "run_id": rid}
    if choice == "senior":
        steer = SENIOR_FOCUS + (("\nThe robot's reason for asking: " + why.strip()) if why else "")
        try:
            rev = senior.start_review(bid, trigger="labels", steer=steer[:senior.STEER_MAX])
        except senior.Refused as e:
            return {"ok": False, "detail": str(e)}
        return {"ok": True, "review_id": rev, "run_id": (senior.review_row(rev) or {}).get("run_id")}
    raise ValueError("choice: pro | senior")


def _choice_of(answer: str) -> str:
    low = answer.strip().lower()
    if low.startswith(OPTION_PRO_WORDS):
        return "pro"
    if low.startswith(OPTION_SENIOR.lower()):
        return "senior"
    return "not_now"


def _answer_hook(task: dict, answer: str) -> bool:
    """Answers to this feature's questions (category outcomes)."""
    if task.get("category") != CATEGORY or not task.get("business_id"):
        return False
    if label_issues.is_question(task):
        return label_issues.answer_hook(task, answer)
    bid = task["business_id"]
    b = db.business(bid)
    if not b:
        return True
    st = state(bid)
    if task.get("created_by") == "supervisor":
        who = task.get("answered_by") or caller.MEMBER
        d = _deeper(st)
        if not caller.is_member(who):
            events.emit("supervisor", f"the deeper-labelling question is the member's — {who}'s answer is not acted on",
                        business_id=bid)
            return True
        choice = _choice_of(answer)
        d.update(answer=choice, answered_at=time.time(), by=who)
        if choice == "not_now":
            _set_state(bid, deeper=db.jdump(d))
            events.emit("supervisor", "deeper labelling: not now — the robot goes on with what it has", business_id=bid)
            return True
        out = start_deeper(b, choice, who, why=d.get("why"))
        d.update(started=bool(out.get("ok")), refused=None if out.get("ok") else out.get("detail"),
                 run_id=out.get("run_id"), review_id=out.get("review_id"))
        _set_state(bid, deeper=db.jdump(d))
        if not out.get("ok"):
            db.notify(bid, "warn", f"“{b['name']}”: the deeper labelling could not start — {out.get('detail')} "
                                   "The Data tab offers it again.")
            events.emit("error", f"the deeper labelling could not start: {out.get('detail')}", business_id=bid)
        return True
    ids = _answers(st)
    if task.get("id") and int(task["id"]) not in ids:
        _set_state(bid, answers=db.jdump((ids + [int(task["id"])])[-20:]))
    events.emit("supervisor", "the answer about outcomes is kept for the next labelling pass", business_id=bid)
    events.state(bid, "data")
    if b.get("status") == "needs_user" and task.get("run_id"):
        from . import orchestrator
        last = orchestrator.last_main(bid) or {}
        if last.get("id") == task["run_id"] and last.get("signal") == "blocked":
            return False
    return True


def register_hooks(hooks: list | None = None) -> None:
    if hooks is None:
        from . import app as _app
        hooks = _app.ANSWER_HOOKS
    if _answer_hook not in hooks:
        hooks.append(_answer_hook)


def answer_rule_of(t: dict) -> tuple[str, str] | None:
    if (t.get("category") or "") == CATEGORY and label_issues.is_question(t):
        return label_issues.answer_rule(t)
    if (t.get("category") or "") == CATEGORY and t.get("created_by") == "supervisor":
        return "money", "the offer of a deeper labelling pass or a senior review (it is paid in credits)"
    return None



REFUSED_COMMANDS = ("p34_fit", "p34_diagnose", "p34_budget", "escalate", "trade_propose", "trade_commit", "trade_cart",
                    "portfolio_monitor", "portfolio_status", "position_upsert", "position_source_add", "menu_ready",
                    "menu_no_trade", "menu_fail", "menu_reassemble", "menu_phase", "schedule_set", "line_item_set",
                    "cadence_recommend", "market_publish", "subtask_spawn", "projection_report", "estimate_report",
                    "estimate_script", "estimate_engine", "funnel_report", "applicability_report", "scheme_report",
                    "description_send", "market_summary", "p34_context", "instrument_set", "instrument_lines_set",
                    "instrument_competition_set", "instrument_bounds_set", "instrument_regroup_none",
                    "instrument_proposal_withdraw", "instrument_discrepancy_withdraw", "groups_review",
                    "exit_plan", "exit_gate", "exit_test", "exit_record", "exit_discover", "exit_retro", "costs_set", "costs_rebuilt",
                    "risk_paths", "risk_propose", "risk_rebuilt",
                    "image_create", "image_edit", "image_cutout", "image_fetch", "source_text", "rights_draft",
                    "rights_request", "listing_set",
                    "process_set", "process_channel", "process_design", "process_verdict", "process_way",
                  "process_tried", "process_done",
                    "process_partner", "process_choose", "process_test", "process_report", "process_ask",
                    "process_result", "process_adjust", "process_entry", "process_statement", "process_mail",
                    "process_issue", "process_judged", "process_reviewed", "process_variant")


def command_refusal(cmd: str, body: Any, ctx: dict) -> str | None:
    """Why a robot's `hcb` command is refused because it is the outcomes robot's (agent_api.agent_call) — None for every allowed command and every other robot."""
    if cmd not in REFUSED_COMMANDS or not ctx.get("run_id"):
        return None
    r = db.q1("SELECT role FROM runs WHERE id=?", (ctx["run_id"],))
    if r and (r["role"] or "") == ROLE:
        return (f"the “{TITLE}” robot works only on the history's outcomes: `hcb {cmd.replace('_', ' ')}` is not its "
                "— say what you would change in your report or your `hcb done` summary")
    return None


def ask_category(ctx: dict, body: dict, errs: list[str]) -> str | None:
    why = label_issues.option_refusal(body.get("options"))
    if why:
        errs.append(why)
        return None
    run = db.q1("SELECT role, kind FROM runs WHERE id=?", (ctx.get("run_id"),)) if ctx.get("run_id") else None
    mine = bool(run) and (run.get("role") or "") == ROLE
    if not body.get("outcomes") and not mine:
        return None
    if body.get("vault"):
        return None if mine else (errs.append("--outcomes is a question about outcomes, not a credential") or None)
    if body.get("menu") not in (None, "") or body.get("portfolio") not in (None, ""):
        errs.append("--outcomes asks about the history's outcomes: not about a menu or a portfolio")
        return None
    if body.get("holds") not in (None, "", "nothing"):
        errs.append("--outcomes questions hold nothing: you go on (leave --holds off, or --holds nothing)")
        return None
    register_hooks()
    return CATEGORY


def _cmd_schema(ctx, body):
    out = {"ok": True, "classes": {c: CLASS_WORDS[c] for c in (*CLASSES, "unstated", "none")}, "example": EXAMPLE,
           "rules": schema_rules(), "file": REPORT_FILE, "methods_file": LABELS_FILE,
           "columns": {"menus": list(LABEL_COLS), "sales": list(SALE_COLS)},
           "declarations": {"exit_evidence": {g: EVIDENCE_WORDS[g] for g in EXIT_EVIDENCE},
                            "class_stands_for": dict(CLASS_GRADE), "coverage": list(COVERAGE),
                            "leans": list(LEANS), "cross_check": [f"data/label_checks{x}"
                                                                  for x in CROSS_CHECK_SUFFIXES]}}
    if (ctx or {}).get("b"):
        out["open"] = label_issues.robot_items(ctx["b"]["id"])
    return out


def inferred_methods(doc: dict | None) -> dict[str, int]:
    """A report's inferred methods that label rows — speculated or calculated: {id: rows}."""
    out = {}
    for m in (doc or {}).get("methods") or []:
        if isinstance(m, dict) and m.get("class") in ("speculated", "calculated"):
            try:
                rows = int(m.get("rows") or 0)
            except (TypeError, ValueError):
                rows = 0
            if rows > 0:
                out[str(m.get("id"))] = rows
    return out


def auto_review_due(b: dict, now: float | None = None) -> str | None:
    from . import menus, senior
    now = now or time.time()
    if not b.get("started") or b.get("status") in ("paused", "archived"):
        return AUTO_REVIEW_WAIT["status"].format(status=b.get("status") or "not started")
    if not senior.sol_on():
        return AUTO_REVIEW_WAIT["sol_off"]
    if senior.first_fit(b):
        return AUTO_REVIEW_WAIT["first_fit"]
    if not (menus.operating(b) or db.q1("SELECT 1 FROM fits WHERE business_id=? LIMIT 1", (b["id"],))):
        return AUTO_REVIEW_WAIT["no_fit"]
    last = float((b.get("meta") or {}).get("labels_review_auto_at") or 0)
    if now - last < NEW_METHOD_REVIEW_S:
        return AUTO_REVIEW_WAIT["week"].format(ago=_ago(last, now))
    return None


def _each(order: list[str]) -> int:
    """The characters one trigger's steer line may have (_steer's clip) with these triggers due."""
    from . import senior
    room = senior.STEER_MAX - len(SENIOR_FOCUS) - len(order)
    return max(80, min(AUTO_REVIEW_LINE_MAX, room // max(1, len(order))))


def _steer_line(t: str, what: str) -> str:
    return " ".join(AUTO_REVIEW_LINES[t].format(what=what).split())


def _steer(due: dict[str, str], order: list[str]) -> str:
    each = _each(order)
    lines = []
    for t in order:
        line = _steer_line(t, due[t])
        lines.append(line if len(line) <= each else line[:each - 1].rstrip() + "…")
    return SENIOR_FOCUS + "\n" + "\n".join(lines)


def _fit_pending(due: dict[str, str], pend: list[dict]) -> list[dict]:
    from . import senior
    if not pend:
        return []
    each = _each([t for t in senior.AUTO_LABEL_TRIGGERS if t in due or t == "audit"])
    base = due.get("audit")
    took: list[dict] = []
    for p in pend:
        what = "; ".join(x for x in (base, *(q["line"] for q in took), p["line"]) if x)
        if (base or took) and len(_steer_line("audit", what)) > each:
            break
        took.append(p)
    return took


def auto_review(b: dict, due: dict[str, str], now: float | None = None, *,
                audit_ids: list[str] | None = None) -> str | None:
    from . import senior
    now = now or time.time()
    due = {t: " ".join(str(w).split()) for t, w in (due or {}).items() if t in senior.AUTO_LABEL_TRIGGERS and w}
    bid = b["id"]
    with _auto_lock:
        b = db.business(bid) or b
        pend = _fit_pending(due, _pending_audit(b))
        if pend:
            due["audit"] = "; ".join(x for x in (due.get("audit"), *(p["line"] for p in pend)) if x)
        if not due or auto_review_due(b, now):
            return None
        return _start_auto(b, due, now, audit_ids, pend)


def _pending_audit(b: dict) -> list[dict]:
    """The measure triggers' review lines the week held (meta.audit_review_pending — audit_watch.py writes them through `pend_audit_line`): [{id, line, at}]."""
    return [p for p in ((b.get("meta") or {}).get(AUDIT_PENDING_KEY) or [])
            if isinstance(p, dict) and isinstance(p.get("line"), str) and p["line"].strip()]


def pend_audit_line(bid: str, item: dict) -> None:
    with _auto_lock:
        b = db.business(bid) or {}
        cur = [p for p in _pending_audit(b) if p.get("id") != item.get("id")]
        db.merge_meta(bid, **{AUDIT_PENDING_KEY: [*cur, item][-AUDIT_PENDING_MAX:]})


def _start_auto(b: dict, due: dict[str, str], now: float, audit_ids: list[str] | None, pend: list[dict]) -> str | None:
    """Keep later triggers with the same waiting request."""
    from . import review_queue, senior
    bid = b["id"]
    order = [t for t in senior.AUTO_LABEL_TRIGGERS if t in due]
    request = {"due": {t: due[t][:senior.STEER_MAX] for t in order},
               "audit_ids": audit_ids or [], "pending": [p["id"] for p in pend]}
    if "refused" in due:
        fit = db.q1("SELECT id FROM fits WHERE business_id=? ORDER BY submitted_at DESC LIMIT 1", (bid,))
        if fit:
            request["refused_fit"] = fit["id"]
    if joined := review_queue.merge(bid, request):
        return joined
    if review_queue.already_reviewed(b, request):
        return None
    try:
        rev = senior.start_review(bid, trigger=order[0], hand=False, auto=True, steer=_steer(due, order),
                                  meta={"triggers": order, "request": request})
    except senior.Refused as e:
        from .task_views import clip_words, no_stop
        why = no_stop(str(e))
        events.emit("supervisor", AUTO_REVIEW_REFUSED[order[0]].format(
            what=clip_words(due[order[0]], AUTO_REFUSED_WHAT), why=why), business_id=bid)
        old = (b.get("meta") or {}).get(AUTO_REVIEW_HELD)
        old = old if isinstance(old, dict) else {}
        db.merge_meta(bid, labels_review_refused_at=now, **{AUTO_REVIEW_HELD: {
            "at": float(old.get("at") or now), "tried_at": now, "why": clip_words(why, AUTO_REFUSED_WHAT),
            "limit": "senior limit" in why.lower(), "triggers": order,
            "keep": {t: clip_words(due[t], AUTO_REVIEW_LINE_MAX) for t in order if t in ("refused", "labels_new")}}})
        return None
    db.merge_meta(bid, labels_review_refused_at=None, **{AUTO_REVIEW_HELD: None})
    row = senior.review_row(rev) or {}
    db.notify(bid, "info", WORDS["auto_review"].format(
        name=b["name"], why="; ".join(AUTO_REVIEW_WHY[t].format(what=_clip_what(due[t])) for t in order),
        model=senior.SOL_LABEL, cap=senior._cr(float(row.get("cap") or senior.cap()))))
    return rev


def complete_review(bid: str, request: dict, basis: dict, now: float) -> None:
    """Advance only the evidence actually carried by a successful review."""
    from . import audit_watch
    with _auto_lock, db._write_lock:
        b = db.business(bid)
        if not b:
            return
        stamp = {**basis, "labels_review_auto_at": now}
        done = request.get("pending") or []
        if done:
            stamp[AUDIT_PENDING_KEY] = [p for p in _pending_audit(b) if p["id"] not in done] or None
        if request.get("audit_ids"):
            seen = dict.fromkeys([*request["audit_ids"], *(b["meta"].get("audit_reviewed") or [])])
            stamp["audit_reviewed"] = list(seen)[:AUDIT_REVIEWED_MAX]
        db.merge_meta(bid, **stamp)
    if done:
        audit_watch.reviewed(bid, done)


def _clip_what(what: str) -> str:
    from .task_views import clip_words
    return clip_words(what, AUTO_REFUSED_WHAT)


def held_review(b: dict) -> dict | None:
    h = (b.get("meta") or {}).get(AUTO_REVIEW_HELD)
    if not isinstance(h, dict) or not auto_reviews_on() or _held_stale(b, h):
        return None
    from .task_views import end_stop
    return {**h, "line": AUTO_REVIEW_HELD_WORDS.format(ago=_ago(h.get("at")) or "now",
                                                       why=end_stop(str(h.get("why") or "")) or "—.")}


def _held_stale(b: dict, h: dict) -> bool:
    return float((b.get("meta") or {}).get("labels_review_auto_at") or 0) >= float(h.get("at") or 0) > 0


def retry_held(now: float | None = None) -> list[str]:
    if not auto_reviews_on():
        return []
    from . import senior
    now = now or time.time()
    short: Any = None
    tried = []
    for b in db.businesses():
        h = (b.get("meta") or {}).get(AUTO_REVIEW_HELD)
        if not isinstance(h, dict) or b.get("status") == "archived":
            continue
        if h.get("limit"):
            if short is None:
                short = senior.outcome_review_short() or ""
            if short:
                continue
        elif now - float(h.get("tried_at") or 0) < AUTO_REVIEW_RETRY_S:
            continue
        if auto_review_due(b, now):
            continue
        with _auto_lock:
            fresh = db.business(b["id"]) or {}
            h2 = (fresh.get("meta") or {}).get(AUTO_REVIEW_HELD)
            if not isinstance(h2, dict) or h2.get("at") != h.get("at"):
                continue
            if _held_stale(fresh, h2):
                db.merge_meta(b["id"], **{AUTO_REVIEW_HELD: None})
                continue
            if auto_review_due(fresh, now):
                continue
            db.merge_meta(b["id"], **{AUTO_REVIEW_HELD: {**h2, "tried_at": now}})
        _thread(db.business(b["id"]) or b, held=True)
        tried.append(b["id"])
    return tried


def _new_methods_due(b: dict, doc: dict, prev: dict | None, now: float) -> dict[str, int]:
    new = {k: v for k, v in inferred_methods(doc).items() if k not in inferred_methods((prev or {}).get("doc"))}
    if not new or auto_review_due(b, now):
        return {}
    return new


def _new_methods_what(new: dict[str, int]) -> str:
    return ", ".join(f"{k}: {_plural(v, 'row')}" for k, v in sorted(new.items()))


def review_new_methods(b: dict, doc: dict, prev: dict | None, now: float | None = None) -> str | None:
    now = now or time.time()
    b = db.business(b["id"]) or b
    new = _new_methods_due(b, doc, prev, now)
    if not new:
        return None
    return auto_review(b, {"labels_new": _new_methods_what(new)}, now)



def _rows_doc(doc: dict | None) -> dict | None:
    """A labels report's document with only its methods that have rows (`methods[].rows` > 0)."""
    if not isinstance(doc, dict):
        return None
    keep = []
    for m in doc.get("methods") or []:
        try:
            if isinstance(m, dict) and int(m.get("rows") or 0) > 0:
                keep.append(m)
        except (TypeError, ValueError):
            continue
    return {**doc, "methods": keep}


def review_basis(b: dict, only: set[str] | None = None) -> dict | None:
    """labelling_basis.basis of the newest labels report's methods that have rows (`only`: of those, these ids) — what an automatic review compares (labels_changed)."""
    from . import labelling_basis
    rep = latest(b["id"])
    doc = _rows_doc((rep or {}).get("doc"))
    if doc is None:
        return None
    if only is not None:
        doc = {**doc, "methods": [m for m in doc["methods"] if m.get("id") in only]}
    return labelling_basis.basis(b, doc)


def _md_ids(b: dict, also: Any = ()) -> set[str]:
    rep = latest(b["id"])
    ids = {m["id"] for m in ((rep or {}).get("doc") or {}).get("methods") or []
           if isinstance(m, dict) and isinstance(m.get("id"), str)}
    return ids | {str(i) for i in also or ()}


def labels_md_parts(b: dict, ids: Any) -> dict[str, str] | None:
    from . import labelling_basis as lb
    import hashlib
    folder = b.get("folder")
    if not folder or not os.path.isdir(str(folder)):
        return None
    try:
        root, _ = lb._roots(folder)
        got = lb._file(root, LABELS_FILE, skip=False)
        if not got:
            return None
        real, st = got
        if st is None:
            return {}
        if st.st_size > lb.FILE_MAX:
            return {"": f"large:{st.st_size}"}
        with open(real, "rb") as fh:
            text = lb.normalise(fh.read(lb.FILE_MAX + 1)).decode("utf-8", errors="replace")
    except OSError:
        return None
    known = sorted({str(i) for i in ids if i}, key=len, reverse=True)
    pats = [(i, re.compile(rf"(?<![\w.-]){re.escape(i)}(?![\w-]|\.\w)", re.I)) for i in known]
    parts: dict[str, list[str]] = {}
    owner, level = "", 0
    for ln in text.split("\n"):
        h = _MD_HEADING.match(ln)
        if h:
            lv = len(h.group(1))
            if not owner or lv <= level:
                named = next((i for i, p in pats if p.search(h.group(2))), None) if lv >= 2 else None
                owner, level = (named, lv) if named else ("", 0)
        parts.setdefault(owner, []).append(ln)
    return {k: hashlib.sha1("\n".join(v).strip("\n").encode()).hexdigest()[:16] for k, v in parts.items()}


def _basis_stamp(b: dict) -> dict:
    from . import labelling_basis
    cur = review_basis(b)
    if not cur:
        return {}
    md = labels_md_parts(b, _md_ids(b, cur.get("methods") or ()))
    return {"labels_review_basis": cur, "labels_review_fp": labelling_basis.fp(cur), "labels_review_md": md}


def labelling_check(b: dict) -> dict:
    from . import labelling_basis, senior
    bid = b["id"]
    meta = b.get("meta") or {}
    none: dict[str, Any] = {"changed": None, "new": {}}
    old = meta.get("labels_review_basis")
    if not isinstance(old, dict) or not isinstance(old.get("methods"), dict) or senior.first_fit(b):
        st = _basis_stamp(b)
        if st and (st["labels_review_fp"] != meta.get("labels_review_fp")
                   or st["labels_review_md"] != meta.get("labels_review_md")):
            db.merge_meta(bid, **st)
        return none
    whole = review_basis(b)
    if whole is None or not isinstance(whole.get("methods"), dict):
        return none
    om, nm = old["methods"], whole["methods"]
    added, removed = set(nm) - set(om), set(om) - set(nm)
    common = set(om) & set(nm)
    inferred = inferred_methods((latest(bid) or {}).get("doc"))
    out = {"changed": None, "new": {k: inferred[k] for k in sorted(added) if k in inferred}}
    old_md = meta.get("labels_review_md") if isinstance(meta.get("labels_review_md"), dict) else None
    new_md = labels_md_parts(b, _md_ids(b, om))
    cur = review_basis(b, only=common) if common else None
    if cur is not None and cur.get("methods"):
        common &= set(cur["methods"])
        osc = old.get("scripts") if isinstance(old.get("scripts"), dict) else {}
        nsc = cur.get("scripts") if isinstance(cur.get("scripts"), dict) else {}
        was = {**old, "methods": {k: v for k, v in om.items() if k in common},
               "scripts": {k: v for k, v in osc.items() if k in nsc}}
        if old_md is not None and new_md is not None:
            keys = common | (set() if added or removed else {""})
            md = any(old_md.get(k) != new_md.get(k) for k in keys)
        else:
            md = not (added or removed) and old.get("labels_md") != cur.get("labels_md")
        c = labelling_basis.changed(was, cur)
        if md or c["reclassed"] or c["files"]:
            now_ = {**cur, "labels_md": cur.get("labels_md") if md else was.get("labels_md")}
            out["changed"] = labelling_basis.change_words(was, now_) or None
    quiet = (added - set(out["new"])) | removed
    if quiet:
        mine = review_basis(b, only=added - set(out["new"])) if added - set(out["new"]) else None
        osc = old.get("scripts") if isinstance(old.get("scripts"), dict) else {}
        base = {**old, "methods": {**{k: v for k, v in om.items() if k not in removed},
                                   **{k: nm[k] for k in added - set(out["new"])}},
                "scripts": {**((mine or {}).get("scripts") or {}), **osc}}
        if old_md is None or new_md is None:
            base["labels_md"] = whole.get("labels_md") if not out["changed"] else old.get("labels_md")
        st = {"labels_review_basis": base, "labels_review_fp": labelling_basis.fp(base)}
        if old_md is not None and new_md is not None:
            st["labels_review_md"] = {**{k: v for k, v in old_md.items() if k not in removed},
                                      **{k: new_md[k] for k in (added - set(out["new"])) | {""} if k in new_md}}
        db.merge_meta(bid, **st)
    return out


def labels_changed_what(b: dict) -> str | None:
    """labelling_check's `changed`: the labelling changed under the same method ids since the last automatic review saw it — in a few words, or None."""
    return labelling_check(b)["changed"]


def _audit_unseen(b: dict) -> list[dict]:
    from . import outcome_audit
    seen = set((b.get("meta") or {}).get("audit_reviewed") or [])
    new = [x for x in outcome_audit.findings(b) if x.get("serious") and x["id"] not in seen]
    return new if new and outcome_audit.profile_current(b) else []


def _audit_words(new: list[dict]) -> str:
    from . import outcome_audit
    return " ".join(f"({i}) {outcome_audit.compact_text(x)}" for i, x in enumerate(new, 1))


def audit_what(b: dict) -> str | None:
    return _audit_words(_audit_unseen(b)) or None


def auto_reviews_on() -> bool:
    return os.environ.get("HCB_AUTO_REVIEW", "on").strip().lower() != "off"


def _collect(b: dict, due: dict[str, str] | None = None, *, audit: bool = True) -> tuple[dict[str, str], list[str]]:
    out = dict(due or {})
    ids: list[str] = []
    try:
        lab = labelling_check(b)
        if lab["changed"] and "labels_changed" not in out:
            out["labels_changed"] = lab["changed"]
        if lab["new"] and "labels_new" not in out:
            out["labels_new"] = AUTO_REVIEW_UNSEEN.format(methods=_new_methods_what(lab["new"]))
    except Exception as e:
        events.emit("error", f"the labels_changed check of the outcomes failed: {type(e).__name__}: {e}"[:600],
                    business_id=b["id"])
    if audit and "audit" not in out:
        try:
            new = _audit_unseen(b)
        except Exception as e:
            events.emit("error", f"the audit check of the outcomes failed: {type(e).__name__}: {e}"[:600],
                        business_id=b["id"])
            new = []
        if new:
            out["audit"] = _audit_words(new)
            ids = [x["id"] for x in new]
    return out, ids


def _review_quietly(b: dict, due: dict[str, str] | None = None, *, audit: bool = True,
                    doc: dict | None = None, prev: dict | None = None, retry_gap: bool = False,
                    held: bool = False) -> None:
    try:
        now = time.time()
        b = db.business(b["id"]) or b
        due, ids = dict(due or {}), []
        h = (b.get("meta") or {}).get(AUTO_REVIEW_HELD) if held else None
        if isinstance(h, dict) and _held_stale(b, h):
            with _auto_lock:
                cur = ((db.business(b["id"]) or {}).get("meta") or {}).get(AUTO_REVIEW_HELD)
                if isinstance(cur, dict) and cur.get("at") == h.get("at"):
                    db.merge_meta(b["id"], **{AUTO_REVIEW_HELD: None})
            return
        if isinstance(h, dict):
            due.update({t: w for t, w in (h.get("keep") or {}).items() if isinstance(w, str) and w})
        if doc is not None:
            new = _new_methods_due(b, doc, prev, now)
            if new:
                due["labels_new"] = _new_methods_what(new)
        if auto_reviews_on():
            due, ids = _collect(b, due, audit=audit)
            b = db.business(b["id"]) or b
        if not due:
            if held:
                db.merge_meta(b["id"], **{AUTO_REVIEW_HELD: None})
            return
        if retry_gap and now - float((b.get("meta") or {}).get("labels_review_refused_at") or 0) < AUTO_REVIEW_RETRY_S:
            return
        auto_review(b, due, now, audit_ids=ids)
    except Exception as e:
        events.emit("error", f"the automatic senior review of the outcomes could not start ({type(e).__name__}: {e})",
                    business_id=b["id"])


def _review_new_quietly(b: dict, doc: dict, prev: dict | None) -> None:
    """After a stored labels report: a new inferred method (labels_new) and the changed labelling (labels_changed)."""
    _review_quietly(b, audit=False, doc=doc, prev=prev)


def _thread(b: dict, **kw: Any) -> None:
    threading.Thread(target=_review_quietly, args=(b,), kwargs=kw, daemon=True,
                     name=f"labels-review-{b['id']}").start()


def review_after_audit(b: dict) -> None:
    if not auto_reviews_on() or not b or not b.get("id") or not b.get("started"):
        return
    _thread(db.business(b["id"]) or b, retry_gap=True)


def review_refused(b: dict, what: str, *, confirm: bool = False) -> bool:
    try:
        if not auto_reviews_on() or auto_review_due(db.business(b["id"]) or b):
            return False
        if confirm:
            from . import investigation
            _review_quietly(b, due={"refused": what})
            return bool(investigation.label_review(b["id"]))
        _thread(b, due={"refused": what})
        return True
    except Exception as e:
        events.emit("error", f"the senior review after P34's empty answers could not start: {type(e).__name__}: {e}",
                    business_id=b.get("id"))
        return False


def _cmd_report(ctx, body):
    from .agent_api import Bad, _b, _emit
    b = _b(ctx)
    doc = (body or {}).get("doc")
    try:
        iss = label_issues.for_report(b, ctx)
    except Exception as e:
        iss = None
        _emit(ctx, "error", f"the open labelling items could not be read: {type(e).__name__}: {e}")
    adm = None
    out_of: dict[str, Any] = {"families": [], "methods": [], "errors": 0}
    said: dict[str, Any] = {}

    def nxt(family):
        if family not in said:
            try:
                from . import risk_step
                said[family] = risk_step.admit_next(b, ctx, family=family)
            except Exception:
                said[family] = None
        return said[family]
    try:
        from . import risk_step
        if risk_step.strict(b, ctx):
            def adm(family):
                ok = risk_step.admitted(b, family)
                if not ok:
                    out_of["families"].append(str(family))
                    out_of["errors"] += 1
                return ok
    except Exception:
        adm = None
    errs, warns = validate(doc, folder=b["folder"], measured=_measured(b["id"]), issues=iss, admitted=adm,
                           admit_next=nxt, grouping=grouping_context(b))
    warns.extend(own_line_warnings(b, doc))
    try:
        from . import risk_step
        if b.get("label_risk") or b.get("risk_brief") or risk_step._on():
            more_errs, more_warns = risk_step.report_check(b, doc, ctx, seen=out_of, next_words=nxt)
            errs.extend(more_errs)
            warns.extend(more_warns)
    except Exception as e:
        _emit(ctx, "error", f"the report's reconstruction families could not be checked: {type(e).__name__}: {e}")
    try:
        from . import recon
        if b.get("label_risk") or recon.scores_path(b["folder"]):
            bad, maybe = recon.leak_check(b["folder"])
            (errs if recon.enabled() and label_issues.strict(ctx) else warns).extend(bad)
            warns.extend(maybe)
    except Exception as e:
        _emit(ctx, "error", f"the P34 tables' columns could not be checked for scores: {type(e).__name__}: {e}")
    try:
        from . import competition_check
        c_errs, c_warns = competition_check.report_checks(b, doc)
        (errs if label_issues.strict(ctx) else warns).extend(c_errs)
        warns.extend(c_warns)
    except Exception as e:
        _emit(ctx, "error", f"the report's competition numbers could not be checked: {type(e).__name__}: {e}")
    if errs:
        try:
            if out_of["errors"]:
                from . import risk_step
                mids = [str(m.get("id")) for m in (doc.get("methods") or []) if isinstance(m, dict)
                        and m.get("family") in out_of["families"] and m.get("id")] if isinstance(doc, dict) else []
                risk_step.note_refused(b, ctx, families=out_of["families"], methods=[*out_of["methods"], *mids],
                                       by="labels_report", only=out_of["errors"] >= len(errs))
        except Exception:
            pass
        _set_state(b["id"], last_error="labels report rejected:\n" + "\n".join(errs[:20]))
        _emit(ctx, "error", "labels report rejected:\n" + "\n".join(errs[:20]))
        raise Bad(errs)
    prev = latest(b["id"])
    rid = store_report(b, doc, ctx.get("run_id"))
    applied = None
    try:
        strict = iss["strict"] if isinstance(iss, dict) else label_issues.strict(ctx)
        applied = label_issues.apply_report(b, rid, doc, run_id=ctx.get("run_id"), strict=strict)
    except Exception as e:
        _emit(ctx, "error", f"the labels report's answers to the open items were not recorded: {type(e).__name__}: {e}")
    if _new_methods_due(b, doc, prev, time.time()) or auto_reviews_on():
        threading.Thread(target=_review_new_quietly, args=(b, doc, prev), daemon=True,
                         name=f"labels-review-{b['id']}").start()
    c = doc["counts"]
    _emit(ctx, "tool", f"labels report: {_split_line(c)}; {_plural(int(c.get('none') or 0), 'row')} without outcome — "
                       f"{doc['summary'][:300]}")
    events.state(b["id"], "data")
    events.state(b["id"], "market")
    bl = blocker({"doc": doc})
    if bl == "method":
        note = ("Recorded — a `method` blocker is work, not a wait: apply the standard for a reconstructed outcome "
                "(skills/data-build.md), label what it allows and report again in this run. Collect data does not "
                "end on it; past Collect data, a repair pass follows.")
    elif bl:
        note = (f"Recorded (blocker {bl}: {BLOCKERS[bl]}). Label what the record allows meanwhile; `hcb blocked "
                "--reason waiting_data` only while nothing can be labelled yet.")
    else:
        note = "Recorded. The member reads it on the Data tab; the next revision pass starts from it."
    note += label_issues.note(applied)
    out = {"ok": True, "accepted": True, "id": rid, "warnings": warns, "blocker": bl, "note": note}
    if applied and (applied.get("closed") or applied.get("answered") or applied.get("open")):
        out["issues"] = {"closed": applied["closed"], "open": applied["open"]}
    return out


def _cmd_deeper(ctx, body):
    from .agent_api import Bad, _b, _emit
    b = _b(ctx)
    if not ctx.get("run_id"):
        raise Bad("only a robot run asks the member (a script cannot)")
    try:
        out = ask_deeper(b, str((body or {}).get("why") or ""), ctx.get("run_id"))
    except ValueError as e:
        raise Bad(str(e))
    if out["stored"] == "applied":
        _emit(ctx, "tool", f"Question #{out['id']} for the member: {DEEPER_TITLE}")
    return out


def register_agent_commands() -> None:
    """`hcb labels schema | report | deeper` (app.py calls it once, after every module is imported)."""
    from .agent_api import handler
    for name, fn in (("labels_schema", _cmd_schema), ("labels_report", _cmd_report), ("labels_deeper", _cmd_deeper)):
        handler(name)(fn)



def _step(i: int, state_: str, label: str, line: str) -> dict:
    key, title, goal = STEP_TITLES[i]
    return {"n": i + 1, "step_label": f"Step {i + 1}", "key": key, "title": title, "goal": goal, "state": state_,
            "track": TRACK[state_], "label": label, "line": line}


def _step1_split(b: dict, prof: dict | None) -> dict | None:
    try:
        blk = profile.block(b["id"], b)
        if not blk.get("horizon"):
            return None
        sp = profile.split_totals(prof, blk) if prof else None
        if not sp or not sp["known"]:
            return {"menus": UNSETTLED_UI["step1_pending"], "rows": None}
        u = sp["unsettled"]["menus"]
        if not u:
            return None
        s_ = sp["counted"]["menus"] - (u if sp["learned"] else 0)
        split = _unsettled.split_words(s_, u, profile.until_first(b["id"], blk), sp["learned"])
        return {"menus": split, "rows": sp["unsettled"]["rows"] or None}
    except Exception:
        return None


def _step1_line(b: dict, meas: dict, prof: dict | None) -> str:
    hist, cur = meas.get("history") or {}, meas.get("current") or {}
    late = _step1_split(b, prof) or {}
    parts = []
    if hist.get("menus") is not None:
        menus = _plural(int(hist["menus"]), "historical menu")
        parts.append(UNSETTLED_UI["step1_menus"].format(menus=menus, split=late["menus"]) if late.get("menus")
                     else menus)
    if hist.get("rows") is not None:
        rows = _plural(int(hist["rows"]), "option row")
        parts.append(UNSETTLED_UI["step1_rows"].format(rows=rows, u=_n(late["rows"])) if late.get("rows") else rows)
    if cur.get("rows"):
        parts.append(f"{_n(cur['rows'])} deals now")
    if prof:
        newest, avg = profile.newest_menu_value(b["id"]), profile.per_menu_value(prof)
        if newest is not None and newest > 0:
            parts.append(f"{profile._money(newest, b)} of options in the newest menu")
        if avg is not None and avg > 0:
            parts.append(f"{profile._money(avg, b)} a menu on average")
    return " · ".join(parts)


def _plan(rep: dict | None) -> str:
    un = (rep or {}).get("doc", {}).get("unlabeled")
    return str((un if isinstance(un, dict) else {}).get("plan") or "").strip()


def _plan_cut(plan: str) -> str:
    if len(plan) <= PLAN_IN_STEP:
        return plan
    cut = plan[:PLAN_IN_STEP - 1]
    cut = cut.rsplit(" ", 1)[0] if " " in cut[PLAN_IN_STEP // 2:] else cut
    return cut.rstrip(" ,;:.—–-") + "…"


def _delta_line(rep: dict | None, prev: dict | None) -> str:
    if not rep:
        return ""
    a = (prev or {}).get("doc", {}).get("counts") or {}
    c = rep["doc"].get("counts") or {}
    parts = []
    if prev:
        for k in (*CLASSES, "unstated"):
            d = int(c.get(k) or 0) - int(a.get(k) or 0)
            if d:
                parts.append(f"{'+' if d > 0 else '−'}{_n(abs(d))} {'not classified' if k == 'unstated' else k}")
    else:
        moved: dict[str, int] = {}
        for ch in rep["doc"].get("changes") or []:
            if isinstance(ch, dict) and _nonneg_int(ch.get("rows")):
                moved[ch.get("to")] = moved.get(ch.get("to"), 0) + ch["rows"]
                moved[ch.get("from")] = moved.get(ch.get("from"), 0) - ch["rows"]
        parts = [f"{'+' if d > 0 else '−'}{_n(abs(d))} {k}" for k, d in moved.items() if d and k in CLASSES]
    return ", ".join(parts)


def steps(b: dict, now: float | None = None, sp: dict | None = None) -> list[dict]:
    out = _steps(b, now, sp)
    cur = next((i for i, s in enumerate(out[:2]) if s["state"] != "done"), 2)
    for i, s in enumerate(out):
        s["position"] = "current" if i == cur else "before" if i < cur else "after"
        s["now_label"] = "now" if i == cur else None
    return out


def _steps(b: dict, now: float | None = None, sp: dict | None = None) -> list[dict]:
    from . import datastream, orchestrator
    now = now or time.time()
    bid = b["id"]
    meas = _measured(bid)
    hist, cur = meas.get("history") or {}, meas.get("current") or {}
    rep = latest(bid)
    st = state(bid)
    main = orchestrator.main_active(bid)
    lab_run = active_pass(bid)
    stage_i = _stage_i(b)
    collect_i = prompts.STAGES.index("collect")
    prof = profile.totals(bid)
    out = []
    has_hist, has_cur = int(hist.get("menus") or 0) >= 1, int(cur.get("rows") or 0) >= 1
    line1 = _step1_line(b, meas, prof)
    try:
        coll = datastream.collecting(b, now)
    except Exception:
        coll = None
    if coll and coll.get("state") == "attention":
        out.append(_step(0, "attention", coll.get("label") or "Data collection stuck", line1 or coll.get("label") or ""))
    elif has_hist and has_cur:
        out.append(_step(0, "done", "done", line1))
    elif stage_i < collect_i:
        out.append(_step(0, "todo", "after discovery", "Collect data comes after discovery"))
    elif stage_i == collect_i and main and not hist:
        out.append(_step(0, "working", "collecting", "The robot builds the collectors — nothing measured yet"))
    else:
        out.append(_step(0, "working", "collecting", line1 or "Collecting — nothing measured yet"))
    step1_done = out[0]["state"] == "done" or (has_hist and has_cur)
    cl = classes(b, rep, meas)
    rows, lab, counts = cl["rows"], cl["labelled"], cl["counts"]
    line2 = split_outcome_line(cl, sp if isinstance(sp, dict) else unsettled_split(b, prof))
    labelling = bool(lab_run) or (stage_i == collect_i and bool(main) and step1_done)
    measured_lab = hist.get("labeled_rows") if isinstance(hist.get("labeled_rows"), int) else None
    any_lab = (measured_lab if measured_lab is not None else lab) > 0
    bl = blocker(rep)
    try:
        issues = label_issues.step_words(bid)
    except Exception:
        issues = None

    def also(line: str) -> str:
        return label_issues.WORDS_UI["step_also"].format(line=line, label=issues[0]) if issues else line
    if labelling:
        out.append(_step(1, "working", "labelling", line2))
    elif not step1_done and not rep:
        out.append(_step(1, "todo", "after the deals", "Outcomes are labelled once the deals are collected"))
    elif bl == "method":
        n = method_streak(bid)
        out.append(_step(1, "attention", "The labelling rule blocks the outcomes",
                         also("The robot's rule rejects evidence the standard accepts — "
                              + ("a repair pass follows" if n <= REPAIR_MAX else
                                 f"{n} reports in a row: a steer or a changed labelling policy resets it"))))
    elif rep and (not any_lab or bl):
        plan = _plan(rep)
        what = ("No outcome can be obtained yet" if not bl else
                f"{'No outcome yet' if not any_lab else 'Below P34’s floor'} — {BLOCKERS[bl]}")
        out.append(_step(1, "attention", "Waiting for outcomes",
                         also(what + (f" — plan: {_plan_cut(plan)}" if plan else ""))))
    elif counts.get("unstated"):
        out.append(_step(1, "attention", f"{_n(counts['unstated'])} not classified yet", also(line2)))
    elif issues:
        out.append(_step(1, "attention", issues[0], issues[1]))
    elif rep and any_lab:
        out.append(_step(1, "done", "done", line2))
    else:
        out.append(_step(1, "todo", "not labelled yet", line2))
    days = period_days(bid, st)
    if not rep:
        out.append(_step(2, "todo", "after the first labels report",
                         "Revised as history grows, once the outcomes were reported"))
        return out
    reps = reports(bid, 2)
    delta = _delta_line(reps[0] if reps else None, reps[1] if len(reps) > 1 else None)
    nxt = next_at(b, st, rep)
    last = f"last pass {_ago(float(rep['at']), now)}" + (f": {delta}" if delta else "")
    spec_methods = [m for m in rep["doc"].get("methods") or [] if isinstance(m, dict) and m.get("class") == "speculated"]
    no_plan = (counts.get("speculated") or 0) > 0 and (not spec_methods or
                                                       any(not _text(m.get("revisit")) for m in spec_methods))
    nxt_words = ((f"; next revision {_clock(nxt)}" if nxt > now + 90 else "; next revision due now") if nxt
                 else "")
    if lab_run:
        out.append(_step(2, "working", "revising", last + nxt_words))
    elif int(st.get("failures") or 0) > 0:
        out.append(_step(2, "attention", "the last pass failed",
                         last + f"; {st.get('last_error') or 'it ended without a labels report'}"[:300] + nxt_words))
    elif no_plan:
        out.append(_step(2, "attention", "speculated labels with no revisit plan",
                         last + "; the speculated methods do not say what would replace them" + nxt_words))
    elif not days:
        out.append(_step(2, "off", "off — revise on request", last))
    else:
        label = f"scheduled — next revision {_clock(nxt)}" if nxt and nxt > now + 90 else "scheduled — due now"
        out.append(_step(2, "scheduled", label, last))
    return out


def current_step(b: dict, now: float | None = None, ss: list[dict] | None = None) -> dict:
    """The Overview's data lane: the step the business is at — the first that is not done (step 3 once 1 and 2 are) — {n, title, state, label, line}."""
    ss = ss if ss is not None else steps(b, now)
    return next(s for s in ss if s["position"] == "current")



CARD_TITLE = "How this market's data is built"
REPORT_TITLE = "How the outcomes were obtained"
ASSUMPTIONS_UI = {
    "head": "What the robot assumes",
    "share": "{share} of the labelled deals rest on it",
    "methods": "methods: {methods}",
    "trade_only": "only a trade can test it",
}
LEANING_UI = {
    "line": ("Half or more of the labelled deals rest on {which} that, by the robot's own labels report, {how}: "
             "{list}. P34 learns these outcomes as the market itself{so} — what each stands for and what would test "
             "it are under “What the robot assumes”."),
    "one": "an assumption", "many": "{n} assumptions",
    "how": {"hurts": ("makes the results look worse", "make the results look worse"),
            "flatters": ("flatters the results", "flatter the results"),
            "mixed": ("", "lean one way (some make the results look worse, some flatter them)")},
    "so": {"hurts": ", so it may pass on deals that would pay", "flatters": ", so it may buy deals that lose",
           "mixed": ""},
    "item": "{id} ({share})",
    "attn": {"hurts": ("Half or more of the labelled deals rest on it, and it makes their results look worse: P34 "
                       "may pass on deals that would pay."),
             "flatters": ("Half or more of the labelled deals rest on it, and it flatters their results: P34 may buy "
                          "deals that lose.")},
}
DOSSIER_LEANING = {
    "head": ("The robot's newest labels report ({at}) declares these assumptions, each carrying half or more of the "
             "labelled deals and leaning one way (its own `leans` and `share`):"),
    "line": ("- `{id}` — {leans} — {share} of the labelled deals — methods: {methods}{only}: “{stands_for}”; what "
             "would test it: “{test}”{offer}"),
    "only": "; only a trade can test it",
    "offer": " — test trade offer #{oid} (question #{tid}): {status}",
}
CARD_TEXT = ("Every deal is collected first, its outcome left aside. Then the outcomes that can be learned are labelled "
             "— observed, calculated, speculated or ours — and revised as history grows. Labelling only some is normal: "
             "the deals whose outcome cannot be known stay in the history without one.")
SHARE_TITLE = "The history's deals by how their outcome was obtained"
SOURCE_WORDS = {
    "measured": "measured by the app {ago}",
    "report": ("as the robot's labels report counts them ({ago}) — the app's own count follows within 30 minutes of a "
               "change to data/menus"),
    "none": ("the app counts the rows with an outcome; how each was obtained is not said yet (no label_source) — the "
             "robot classifies them"),
}
NO_REPORT = ("No labels report yet — the robot reports how each outcome was obtained at Collect data, or in its first "
             "“Revise the outcomes” pass.")
SCHEDULE_TIP = ("How often a robot revises the outcomes: it upgrades speculated ones where evidence arrived, folds in "
                "our settled positions and reports what changed (each pass is charged like any robot run). Earlier "
                "when our positions settle or the sales tape grows; off: only “Revise the outcomes now”.")
WORDS_UI = {"steps_aria": "The three steps of this market's data",
            "hint_mouse": "hover a bar for its values", "hint_touch": "tap a bar for its values",
            "watch": "watch it", "steer_key": "label_revision",
            "charts_fold": "Charts — outcomes by source over time, historical menus"}
DEEPER = {"label": "Think deeper…",
          "tip": "A deeper look at how this market's outcomes are labelled — at your request only: each costs credits",
          "text": "Only you decide: each costs credits. The robot goes on meanwhile."}
CONFIDENCE_WORDS = {"high": "high confidence", "medium": "medium confidence", "low": "low confidence"}


def _part_var(cls: str | None) -> dict:
    return next((g for g in GROUPS if cls in g["classes"]), GROUPS[-2])


EXIT_UI = {
    "chip": "{grade}",
    "tip": "What this method's outcomes rest on at their exit, as the labels report declares it: {grade} — {what}",
    "no_rule": "Unsold or unknown: {text}",
    "always": "Always sells — no branch ends unsold (an assumption the report states)",
    "always_unnamed": "Always sells — no branch ends unsold (no assumption of the report names it yet)",
}


CHECK_UI = {
    "tip": "The app's cross-check of this method (research/OUTCOME_AUDIT.md). The labels report's own evidence: {text}",
    "tip_none": "The app's cross-check of this method (research/OUTCOME_AUDIT.md)",
}


def _exit_view(m: dict, assumed: set[str]) -> dict:
    out: dict[str, Any] = {}
    ee = m.get("exit_evidence")
    if ee in EXIT_EVIDENCE:
        part = next(p for p in profile.EVIDENCE_PARTS if p["id"] == ee)
        out.update(exit_evidence=ee, exit_label=EXIT_UI["chip"].format(grade=EVIDENCE_WORDS[ee]), exit_var=part["var"],
                   exit_tip=EXIT_UI["tip"].format(grade=EVIDENCE_WORDS[ee], what=part["tip"]))
    if m.get("always_sells") is True:
        out["no_rule_label"] = EXIT_UI["always" if m.get("id") in assumed else "always_unnamed"]
    elif _text(m.get("no_rule")):
        out["no_rule_label"] = EXIT_UI["no_rule"].format(text=_text(m["no_rule"]))
    return out


def _assumptions_view(doc: dict) -> list[dict]:
    from . import label_issues, outcome_audit
    out = []
    for a in (doc.get("assumptions") if isinstance(doc.get("assumptions"), list) else [])[:ASSUMPTIONS_MAX]:
        if not isinstance(a, dict):
            continue
        what = label_issues._safe(a.get("stands_for") or a.get("id"), SOURCE_TEXT_MAX)
        if not what:
            continue
        try:
            share = float(a["share"]) if a.get("share") is not None else None
        except (TypeError, ValueError):
            share = None
        ms = [label_issues._safe(m, 60) for m in (a.get("methods") if isinstance(a.get("methods"), list) else [])
              if isinstance(m, str) and m.strip()]
        bits = [outcome_audit.WORDS["leans"].get(str(a.get("leans") or "")),
                ASSUMPTIONS_UI["share"].format(share=f"{share:.0%}") if share is not None and 0 <= share <= 1
                else None,
                ASSUMPTIONS_UI["methods"].format(methods=", ".join(ms)) if ms else None,
                ASSUMPTIONS_UI["trade_only"] if a.get("trade_only") is True else None]
        lean = _leans(a)
        out.append({"id": label_issues._safe(a.get("id"), 60) or None, "text": what, "leans": a.get("leans"),
                    "detail": " · ".join(x for x in bits if x) or None,
                    "attention": lean is not None, "lean_label": LEANING_UI["attn"][lean] if lean else None})
    return out


SHARE_ASSUMPTION_UI = {
    "text": "Our share of the market's units: {mode} — {share} of the venue's reconstructed sales",
    "by_app": "written by the app",
    "measured": "own trades measured {real} ({lots} lots)",
    "unmeasured": "not measured yet: own trades will test it",
}


def share_assumption(b: dict, doc: dict | None) -> dict | None:
    """The assumption every reconstruction rests on, written by the APP (never declared by the robot): the share of the market's units the instrument's competition mode credits us."""
    try:
        from . import competition_check as cc
        meths = cc.reconstructing(doc)
        if not meths:
            return None
        w = cc.wins_view(b) or {}
        credited = w.get("share")
        if credited is None:
            return None
        rows = sum(int(m.get("rows") or 0) for _i, m in meths)
        labelled = _labelled((doc or {}).get("counts") or {}) or 0
        cal = ((b.get("meta") or {}).get("competition_calibration")) if isinstance(b.get("meta"), dict) else None
        real = cal.get("realised") if isinstance(cal, dict) else None
        leans = "unclear"
        if isinstance(real, (int, float)) and not isinstance(real, bool):
            from . import competition_math as cm
            if not cm.close(float(credited), float(real)):
                leans = "flatters" if float(credited) > float(real) else "hurts"
        return {"id": "competition-share", "stands_for": "our share of the market's units under the competition mode",
                "leans": leans, "share": round(min(1.0, rows / labelled), 4) if labelled else None,
                "test": "own trades' realised share of the venue's reconstructed units", "trade_only": True,
                "methods": [str(m.get("id")) for _i, m in meths], "mode": w.get("mode"), "credited": credited,
                "measured": None if real is None else {"share": real, "lots": (cal or {}).get("lots")}}
    except Exception:
        return None


def _share_assumption_view(b: dict, doc: dict | None) -> dict | None:
    """The app's share assumption on the card, beside the robot's."""
    a = share_assumption(b, doc)
    if not a:
        return None
    from . import competition_math as cm, outcome_audit
    m = a.get("measured")
    bits = [outcome_audit.WORDS["leans"].get(a["leans"]),
            ASSUMPTIONS_UI["share"].format(share=f"{a['share']:.0%}") if a.get("share") is not None else None,
            SHARE_ASSUMPTION_UI["measured"].format(real=f"{m['share']:.0%}", lots=m.get("lots"))
            if m else SHARE_ASSUMPTION_UI["unmeasured"], SHARE_ASSUMPTION_UI["by_app"]]
    lean = _leans(a)
    return {"id": a["id"], "text": SHARE_ASSUMPTION_UI["text"].format(
        mode=cm.MODE_WORDS.get(a.get("mode") or "", a.get("mode") or ""), share=f"{float(a['credited']):.0%}"),
        "leans": a["leans"], "detail": " · ".join(x for x in bits if x), "attention": lean is not None,
        "lean_label": LEANING_UI["attn"][lean] if lean else None, "by_app": True}


def _leans(a: Any) -> str | None:
    if not isinstance(a, dict) or a.get("leans") not in ("hurts", "flatters"):
        return None
    sh = a.get("share")
    if isinstance(sh, bool) or not isinstance(sh, (int, float)) or not LEANS_SHARE <= float(sh) <= 1:
        return None
    return a["leans"]


def leaning(doc: dict | None) -> list[dict]:
    from . import label_issues
    out = []
    asm = (doc or {}).get("assumptions") if isinstance(doc, dict) else None
    for a in (asm if isinstance(asm, list) else [])[:ASSUMPTIONS_MAX]:
        lean = _leans(a)
        aid = label_issues._safe(a.get("id"), 60) if lean else ""
        if not aid:
            continue
        ms = a.get("methods") if isinstance(a.get("methods"), list) else []
        out.append({"id": aid, "stands_for": label_issues._safe(a.get("stands_for"), SOURCE_TEXT_MAX),
                    "leans": lean, "share": float(a["share"]),
                    "methods": [label_issues._safe(m, 60) for m in ms if isinstance(m, str) and m.strip()],
                    "trade_only": a.get("trade_only") is True,
                    "test": label_issues._safe(a.get("test"), SOURCE_TEXT_MAX)})
    return sorted(out, key=lambda x: (-x["share"], x["id"]))


def leaning_view(doc: dict | None) -> dict | None:
    """The card's one line above its folds on the leaning assumptions ({text, ids}) — None when none leans."""
    from .outcome_audit import _pct
    ls = leaning(doc)
    if not ls:
        return None
    dirs = {x["leans"] for x in ls}
    d = dirs.pop() if len(dirs) == 1 else "mixed"
    many = len(ls) > 1
    text = LEANING_UI["line"].format(
        which=LEANING_UI["many"].format(n=len(ls)) if many else LEANING_UI["one"],
        how=LEANING_UI["how"][d][1 if many else 0],
        list=", ".join(LEANING_UI["item"].format(id=x["id"], share=_pct(x["share"])) for x in ls),
        so=LEANING_UI["so"][d])
    return {"text": text, "ids": [x["id"] for x in ls]}


def dossier_lines(b: dict) -> str:
    from . import outcome_audit, test_trades
    rep = latest(b["id"])
    ls = leaning((rep or {}).get("doc"))
    if not ls:
        return ""
    offers = test_trades.rows(b["id"])
    lines = [DOSSIER_LEANING["head"].format(at=time.strftime("%Y-%m-%d %H:%M UTC", time.gmtime(float(rep["at"]))))]
    for x in ls:
        o = next((r for r in offers if r["assumption"] == x["id"]), None)
        lines.append(DOSSIER_LEANING["line"].format(
            id=x["id"], leans=outcome_audit.WORDS["leans"][x["leans"]], share=outcome_audit._pct(x["share"]),
            methods=", ".join(x["methods"]) or "—", only=DOSSIER_LEANING["only"] if x["trade_only"] else "",
            stands_for=x["stands_for"] or "—", test=x["test"] or "—",
            offer=DOSSIER_LEANING["offer"].format(oid=o["id"], tid=o.get("task_id") or "—", status=o["status"])
            if o else ""))
    return "\n".join(lines)


def _method_view(m: dict, assumed: set[str] | None = None, checked: dict | None = None) -> dict:
    """One method of the labels report on the card."""
    cls = m.get("class")
    group = _part_var(cls)
    where = [str(w) for w in (m.get("where") or []) if isinstance(w, str)]
    ck = (checked or {}).get(m.get("id")) if isinstance(m.get("id"), str) else None
    ev = {"evidence_label": ck["evidence"], "evidence_measured": True, "check_status": ck.get("status"),
          "evidence_tip": (CHECK_UI["tip"].format(text=m["evidence"]) if m.get("evidence") else CHECK_UI["tip_none"])
          } if ck else {}
    return {**_exit_view(m, assumed or set()),
            "id": m.get("id"), "class": cls, "class_label": (cls or "").capitalize(), "group": group["id"],
            "color": group["color"], "var": group["var"], "how": m.get("how"), "where": where,
            "where_label": ("Where: " + ", ".join(where)) if where else None, "evidence": m.get("evidence"),
            "evidence_label": f"Evidence: {m['evidence']}" if m.get("evidence") else None,
            **ev,
            "rows": m.get("rows"), "rows_label": _plural(int(m.get("rows") or 0), "row"),
            "rows_tip": f"{int(m.get('rows') or 0):,} rows labelled by this method",
            "confidence": m.get("confidence"), "confidence_label": CONFIDENCE_WORDS.get(m.get("confidence") or ""),
            "revisit": m.get("revisit") or None,
            "revisit_label": (f"Replaced by: {m['revisit']}" if m.get("revisit") else
                              "no revisit plan" if cls == "speculated" else None),
            "attention": bool(cls == "speculated" and not m.get("revisit")),
            **_wins_view(m)}


def _report_late(mv: dict, policy: dict | None, sp: dict | None) -> dict:
    try:
        late = {m["id"]: m.get("unsettled_rows") for m in ((policy or {}).get("blank") or {}).get("methods") or []
                if isinstance(m, dict) and m.get("id")}
        u = late.get(mv.get("id"))
        if not isinstance(u, int) or isinstance(u, bool) or u <= 0:
            return mv
        until = _unsettled.out_until((sp or {}).get("until"), ((sp or {}).get("unsettled") or {}).get("menus") or 2)
        return {**mv, "unsettled_rows": u, "rows_label": UNSETTLED_UI["method_rows"].format(rows=mv["rows_label"],
                                                                                            u=_n(u)),
                "rows_tip": (mv.get("rows_tip") or "") + UNSETTLED_UI["method_tip"].format(u=_n(u), until=until)}
    except Exception:
        return mv


def _wins_view(m: dict) -> dict:
    w = m.get("wins") if isinstance(m.get("wins"), dict) else None
    s = w.get("sentence") if w else None
    if not isinstance(s, str) or not s.strip():
        return {}
    out = {"wins_label": s.strip()[:300]}
    try:
        mu, ou = float(w.get("market_units")), float(w.get("our_units"))
        if mu > 0:
            out["wins_app_label"] = f"Stated: {ou:,.0f} of {mu:,.0f} market units ({ou / mu:.0%})."
    except (TypeError, ValueError):
        pass
    return out


def schedule_view(b: dict, st: dict | None = None, rep: dict | None = None, now: float | None = None) -> dict:
    now = now or time.time()
    st = st or state(b["id"])
    rep = rep if rep is not None else latest(b["id"])
    days = period_days(b["id"], st)
    nxt = next_at(b, st, rep)
    held = held_words(b, st, rep) if trigger(b, st, now, rep) or not days or int(st.get("failures") or 0) >= FAIL_MAX \
        else None
    held = held or st.get("held") or None
    nl = (_clock(nxt) if nxt and nxt > now + 90 else "due now") if nxt else None
    by = caller.third_person(st["days_by"]) if st["days_by"] else None
    line = "" if rep else (f"Revised {_days_words(days)}" + (f" — next {nl}" if nl and nl != "due now" else
                                                             " — due now" if nl else "")
                           if days else "Not revised automatically")
    off = WORDS["archived"] if b.get("status") == "archived" else None
    return {"title": "Revision", "select_label": "Revise the outcomes", "tip": SCHEDULE_TIP,
            "disabled": bool(off), "why": off,
            "days": int(days) if float(days).is_integer() else days, "label": _days_words(days), "by": by,
            "by_label": f"set by {by}" if by else None,
            "choices": [{"days": c, "label": _days_words(c)} for c in DAYS_CHOICES],
            "next_at": nxt, "next_label": nl, "line": line,
            "held": held, "failures": int(st.get("failures") or 0),
            "last_error": (st.get("last_error") or "").split("\n", 1)[0][:300] or None,
            "route": f"businesses/{b['id']}/labels/schedule"}


def _share(bid: str, now: float, sp: dict | None = None) -> dict:
    t = profile.totals(bid)
    g = (t or {}).get("groups") if isinstance((t or {}).get("groups"), dict) else {}
    every = sum(int(v or 0) for v in g.values())
    st = (sp or {}).get("state")
    un = (sp or {}).get("unsettled") or {}
    late: dict = {}
    if st == "apart" and isinstance((sp.get("counted") or {}).get("groups"), dict):
        g, late = sp["counted"]["groups"], un.get("groups") or {}
    deals = sum(int(v or 0) for v in g.values())
    parts = []
    for grp in GROUPS:
        n = sum(int(g.get(c) or 0) for c in grp["classes"])
        u = sum(int(late.get(c) or 0) for c in grp["classes"])
        share = n / deals if deals else 0.0
        pct = (f"{100 * share:.0f}%" if share >= 0.01 or not n else "<1%") if deals else "—"
        parts.append({"id": grp["id"], "label": grp["label"], "var": grp["var"],
                      "tip": f"{grp['tip']} — {n:,} deals" + (f" {not_counted(u, 'deals')}" if u else ""),
                      "deals": n, "rows": n, "rows_label": _n(n), "share": round(share, 4), "pct_label": pct,
                      "text": f"{_n(n)} ({pct})", **({"unsettled_deals": u} if late else {})})
    src = "measured" if deals else "none"
    source = SOURCE_WORDS["measured"].format(ago=_ago(t.get("at"), now) or "earlier") if deals else ""
    legend = [p for p in parts if p["deals"] > 0]
    empty = None if deals else ("No historical deals yet — the bar fills once data/menus has historical menus and the "
                                "app has profiled them (in the background, within 30 minutes of a change).")
    label = profile.outcome_line(g, "deals") if deals else "No historical deals yet"
    line = None
    try:
        from . import unsettled
        until, n_m = (sp or {}).get("until"), un.get("menus") or 2
        if st == "apart" and un.get("deals"):
            line = {"label": UNSETTLED_UI["share_apart"].format(deals=_unit("deals", un["deals"]),
                                                                menus=_unit("menus", un.get("menus")),
                                                                until=unsettled.out_until(until, n_m)),
                    "tip": unsettled.WORDS["band"]}
            label = (label if deals else UNSETTLED_UI["none_settled"].format(unit="deals")) + \
                f" {not_counted(un['deals'], 'deals')}"
            if not deals and every:
                empty = UNSETTLED_UI["share_empty"].format(until=unsettled.out_until(until, n_m))
        elif st == "learned" and un.get("deals"):
            line = {"label": UNSETTLED_UI["share_learned"].format(n=_n(un["deals"]),
                                                                  menus=_unit("menus", un.get("menus")),
                                                                  until=unsettled.out_until(until, 1).strip()),
                    "tip": unsettled.WORDS["learned"]}
        elif st == "pending" and every:
            line = {"label": UNSETTLED_UI["share_pending"], "tip": unsettled.WORDS["band"]}
    except Exception:
        line = None
    return {"title": SHARE_TITLE, "label": label,
            "source": src, "source_label": source, "parts": parts, "legend": legend, "empty": empty,
            "tip": profile.DEAL_RULE, "colour_by": dict(profile.COLOUR_BY["class"]),
            **({"unsettled_line": line} if (sp or {}).get("horizon") else {}),
            "aria": f"{SHARE_TITLE}: " + ("; ".join(f"{p['label']} {p['text']}" for p in legend) if deals else
                                          "no settled deal yet" if every and st == "apart" else
                                          "no historical deals yet") + (f". {line['label']}" if line else "")}


def _days_view(days: int) -> dict:
    from . import datastream
    return {"value": days, "label": "Window", "tip": "How far back “Outcomes by source over time” reaches",
            "choices": [{"days": d, "label": f"{d} days"} for d in datastream.GROWTH_DAYS]}


def view(b: dict, now: float | None = None, days: int | None = None) -> dict:
    from . import datastream, label_policy
    now = now or time.time()
    days = datastream._days(days)
    bid = b["id"]
    st = state(bid)
    rep = latest(bid)
    cl = classes(b, rep)
    sp = unsettled_split(b)
    rows = cl["rows"] or 0
    whole = max(rows, sum(int(v or 0) for v in cl["counts"].values()))
    by_group = []
    for g in GROUPS:
        n = sum(int(cl["counts"].get(c) or 0) for c in g["classes"])
        by_group.append({**{k: g[k] for k in ("id", "label", "color", "var", "classes")}, "rows": n,
                         "rows_label": _n(n), "share": round(n / whole, 4) if whole else 0.0})
    reps = reports(bid, 2)
    run = active_pass(bid)
    opts = deeper_options(b) if b.get("started") else None
    d = _deeper(st)
    q = open_deeper(bid)
    why_no = base_refusal(b, scheduled=False)
    actions = [{"action": "label_revision", "label": "Revise the outcomes now",
                "tip": "A robot pass now: it classifies, upgrades speculated outcomes where evidence arrived, folds in "
                       "our settled positions and reports what changed (charged like any robot run).",
                "route": f"businesses/{bid}/action", "body": {"action": "label_revision"}, "steer": True,
                "done": f"“{TITLE}” is queued — watch it in the thinking console.",
                "disabled": bool(why_no or run), "why": why_no or (WORDS["busy"] if run else None)}]
    for key in ("pro", "senior"):
        o = (opts or {}).get(key) or {}
        actions.append({"action": f"deeper_{key}", "label": o.get("label") or (OPTION_PRO if key == "pro"
                                                                                else OPTION_SENIOR),
                        "tip": ("Use the robot’s usual model at its highest supported effort." if key == "pro" else
                                "A read-only review of how the outcomes were labelled; the robot works through it."),
                        "confirm": {"title": (f"{OPTION_PRO}?" if key == "pro" else f"{OPTION_SENIOR}?"),
                                    "text": (f"{o.get('label') or OPTION_PRO}. Your usual robot will check each "
                                             "method’s evidence, look for new outcome sources and revise the labels "
                                             "at its highest supported effort." if key == "pro" else
                                             f"{o.get('label') or OPTION_SENIOR}: a read-only review of how the "
                                             "outcomes were labelled; the robot then works through its report."),
                                    "ok": "Start it"},
                        "done": (f"The deeper labelling pass ({DEEP_LABEL}) is queued — watch it in the thinking "
                                 "console." if key == "pro" else
                                 "The senior review of the labels is starting — its report reaches the robot."),
                        "route": f"businesses/{bid}/labels/deeper", "body": {"choice": key}, "member_only": True,
                        "disabled": bool(why_no or not o.get("ok")), "why": why_no or o.get("why") or None})
    ss = steps(b, now, sp)
    policy = label_policy.view(b, cl, rep, sp)
    try:
        from . import outcome_audit
        audit = outcome_audit.view(b, now)
    except Exception as e:
        events.emit("error", f"the outcome audit could not be shown: {type(e).__name__}: {e}", business_id=bid)
        audit = None
    checked = (audit or {}).get("checks") or {}
    report = None
    if rep:
        doc = rep["doc"]
        un = doc.get("unlabeled") if isinstance(doc.get("unlabeled"), dict) else {}
        plan_in_step = (ss[1]["state"] == "attention" and "— plan: " in (ss[1]["line"] or "")
                        and len(_plan(rep)) <= PLAN_IN_STEP)
        notes = [{"label": "Without an outcome", "text": str(un["reason"])} if un.get("reason") else None,
                 {"label": "Plan", "text": str(un["plan"])} if un.get("plan") and not plan_in_step else None]
        nm = len([m for m in doc.get("methods") or [] if isinstance(m, dict)])
        delta = _delta_line(reps[0] if reps else None, reps[1] if len(reps) > 1 else None)
        exists = (pathlib.Path(b["folder"]) / LABELS_FILE).is_file() if b.get("folder") else False
        assumed = assumed_methods(doc)
        report = {"at": rep["at"], "ago": _ago(rep["at"], now), "run_id": rep["run_id"],
                  "title": REPORT_TITLE, "summary": doc.get("summary"),
                  "head": f"The robot's labels report, {_ago(rep['at'], now)}",
                  "methods": [_report_late(_method_view(m, assumed, checked), policy, sp) for m in
                              doc.get("methods") or [] if isinstance(m, dict)],
                  "methods_empty": "No method yet — nothing is labelled." if not doc.get("methods") else None,
                  "unlabeled": doc.get("unlabeled"), "notes": [n for n in notes if n], "changes": doc.get("changes") or [],
                  "assumptions": _assumptions_view(doc) + [x for x in (_share_assumption_view(b, doc),) if x],
                  "assumptions_head": ASSUMPTIONS_UI["head"],
                  "delta": delta, "delta_label": f"Since the report before: {delta}" if delta else None,
                  "file": LABELS_FILE, "file_exists": exists,
                  "file_lead": ("Every method is documented in " if nm else "Documented in ") if exists else None,
                  "file_label": LABELS_FILE if exists else
                                f"{LABELS_FILE} is not written yet — the robot writes it with its first labelled "
                                "method",
                  "fold_label": (f"{REPORT_TITLE} — " + (_plural(nm, "method") if nm else "no method yet")
                                 + f" · the robot's report, {_ago(rep['at'], now)}"),
                  "file_route": f"businesses/{bid}/labels/file" if exists else None,
                  "file_tip": f"Open {LABELS_FILE}: every method — how exactly, where, the evidence, what replaces it"}
    ans = d.get("answer")
    last = {k: d.get(k) for k in ("answer", "answered_at", "started", "refused", "run_id", "review_id")
            if d.get(k) is not None} or None
    if last:
        last["label"] = ({"pro": f"You chose a deeper labelling pass ({DEEP_LABEL})",
                          "senior": "You chose a senior review of the labels",
                          "not_now": "You said “Not now” to a deeper labelling pass"}.get(ans or "", "")
                         + (f" {_ago(d['answered_at'], now)}" if d.get("answered_at") else "")
                         + (f" — it could not start: {d['refused']}" if d.get("refused") else "")) or None
    try:
        issues = label_issues.view(b, now)
    except Exception as e:
        events.emit("error", f"the open labelling items could not be shown: {type(e).__name__}: {e}", business_id=bid)
        issues = None
    return {
        "title": CARD_TITLE, "text": CARD_TEXT, "words": dict(WORDS_UI),
        "steps": ss,
        "current": current_step(b, now, ss),
        "groups": [{k: g[k] for k in ("id", "label", "color", "var")} for g in GROUPS],
        "classes": {c: CLASS_WORDS[c] for c in COUNT_KEYS},
        "counts": {"source": cl["source"], "rows": rows, "labelled": cl["labelled"], "by_class": cl["counts"],
                   "by_group": by_group, "line": split_outcome_line(cl, sp), **({
                       "split": sp["state"],
                       "unsettled": _count_part(sp.get("unsettled")) if sp["state"] in ("apart", "learned")
                       and cl["source"] == "measured" else None,
                       "counted": _count_part(sp.get("counted")) if sp["state"] == "apart"
                       and cl["source"] == "measured" else None} if sp["horizon"] else {})},
        "share": _share(bid, now, sp),
        **({"unsettled": sp["block"]} if sp["horizon"] else {}),
        "leaning": leaning_view(rep["doc"]) if rep else None,
        "report": report, "report_empty": None if rep else NO_REPORT,
        "issues": issues,
        "audit": audit,
        "schedule": schedule_view(b, st, rep, now),
        "running": {"run_id": run["id"], "status": run["status"], "title": run["title"],
                    "label": f"“{run['title']}” is {'at work' if run['status'] == 'running' else 'queued'}",
                    "tip": "Watch its thinking in the console"} if run else None,
        "deeper": {**DEEPER, "open": {"id": q["id"], "title": q["title"],
                                      "label": f"The robot asked you (Question #{q['id']}): your answer starts it",
                                      "route": f"#/b/{bid}/tasks?q={int(q['id'])}"} if q else None,
                   "options": opts, "last": last},
        "actions": actions,
        "policy": policy,
        "profitability": profile.profitability(bid, b),
        "charts": {"labels": profile.labels_chart(bid, days, now), "history": profile.history_chart(bid, b=b),
                   "days": _days_view(days)},
    }


def screen(b: dict, now: float | None = None) -> dict | None:
    from . import label_policy
    now = now or time.time()
    if not b.get("started"):
        return None
    st = state(b["id"])
    rep = latest(b["id"])
    cl = classes(b, rep)
    sv = schedule_view(b, st, rep, now)
    sp = unsettled_split(b)
    return {"steps": [{k: s[k] for k in ("n", "title", "state", "label", "line")} for s in steps(b, now, sp)],
            "counts": {**cl["counts"], "source": cl["source"], "rows": cl["rows"], "labelled": cl["labelled"],
                       **({"unsettled": _unsettled_part(cl, sp)} if sp["horizon"] else {})},
            "report_ago_s": int(now - float(rep["at"])) if rep else None,
            "methods": len(rep["doc"].get("methods") or []) if rep else 0,
            "schedule": f"{sv['label']}" + (f" — next {sv['next_label']}" if sv["next_label"] else ""),
            "held": sv["held"], "failures": sv["failures"], "last_error": sv["last_error"],
            "running": bool(active_pass(b["id"])), "pending": st.get("pending") or None,
            "issues_open": label_issues.counts(b["id"]),
            "leaning": [x["id"] for x in leaning(rep["doc"])] if rep else [],
            "policy": label_policy.screen(b, cl, sp), "profile": profile.screen(b["id"], now)}


def unclassified(b: dict, now: float | None = None) -> dict | None:
    now = now or time.time()
    first = first_report_at(b["id"])
    if not first or now - first < UNCLASSIFIED_AFTER_S:
        return None
    cl = classes(b)
    if cl.get("stale"):
        return None
    n = int(cl["counts"].get("unstated") or 0)
    return {"rows": n, "since": first, "source": cl["source"]} if n > 0 else None


def report_drift(b: dict) -> dict | None:
    rep = latest(b["id"])
    if not rep:
        return None
    meas = _measured(b["id"])
    if float(_measured_at(b["id"]) or 0) < float(rep["at"]):
        return None
    mod = float(((meas.get("files") or {}).get("menus") or {}).get("modified") or 0)
    if mod > float(rep["at"]):
        return None
    c = rep["doc"].get("counts") or {}
    t = profile.totals(b["id"])
    mc = measured_classes(b["id"], t or {})
    if mc is not None and profile_current(b, t):
        for k in (*CLASSES, "unstated"):
            r, m = int(c.get(k) or 0), int(mc.get(k) or 0)
            if _far(r, m):
                return {"report_id": rep["id"], "reported": r, "measured": m, "what": f"{k} rows"}
        return None
    m = (meas.get("history") or {}).get("labeled_rows")
    r = _labelled(c)
    if isinstance(m, int) and r is not None and _far(r, m):
        return {"report_id": rep["id"], "reported": r, "measured": m, "what": "labelled rows"}
    return None


def revision_stuck(b: dict, now: float | None = None) -> dict | None:
    now = now or time.time()
    st = state(b["id"])
    rep = latest(b["id"])
    days = period_days(b["id"], st)
    if not days or not b.get("started") or not eligible(b, rep) or active_pass(b["id"]):
        return None
    last = max(float(rep["at"]) if rep else 0.0, float(st.get("run_at") or 0)) or float(st.get("eligible_at") or 0)
    if not last or now - last <= STUCK_FACTOR * days * DAY:
        return None
    why = held_words(b, st, rep) or st.get("held") or "nothing holds it — the schedule's pass has not queued it"
    return {"due_since": last + days * DAY, "period": days, "why": why}


REVIEW_CHECKS = ("labels_unclassified", "labels_report_drift", "label_revision_stuck", "label_method_stuck")


def review(b: dict, now: float, apply: bool, only: str | None = None) -> list[dict]:
    out: list[dict] = []
    if b.get("status") == "archived" or not b.get("started"):
        return out
    bid = b["id"]
    st = state(bid)
    busy = bool(active_pass(bid)) or (bool(st.get("run_at")) and now - float(st["run_at"]) < TRIGGER_GAP_S)
    busy_fix = "none — a revision pass is at work or ran less than a day ago; the next review asks again if it stays"
    known = not classes(b).get("stale")
    for check, why, found in (("labels_unclassified", "unclassified",
                               unclassified(b, now) if only in (None, "labels_unclassified") else False),
                              ("labels_report_drift", "drift",
                               report_drift(b) if only in (None, "labels_report_drift") else False)):
        if found is None and known and apply and st.get("pending") == why:
            _set_state(bid, pending="")
            st = state(bid)
        if not found:
            continue
        if why == "unclassified":
            asked = apply and not busy and request(bid, "unclassified", now)
            out.append({"check": check,
                        "problem": "Labelled history rows still do not say how their outcome was obtained",
                        "evidence": f"{_n(found['rows'])} labelled rows are “not classified yet” "
                                    f"({found['source']} counts), {_ago(found['since'], now)} after the first "
                                    "labels report",
                        "fix": "a revision pass is asked to classify them (label_source)" if asked else busy_fix if busy
                               else "none — a revision pass was asked already; it classifies them when its turn comes"
                               if st.get("pending") == why else
                               "none — a pass was asked less than a day ago; the next review asks again if it stays",
                        "applied": bool(asked)})
        else:
            asked = apply and not busy and st.get("drift_report") != found["report_id"] and request(bid, "drift", now)
            if asked:
                _set_state(bid, drift_report=found["report_id"])
            out.append({"check": check,
                        "problem": "The robot's labels report disagrees with the tables",
                        "evidence": f"the newest labels report counts {_n(found['reported'])} {found['what']}; the app "
                                    f"measured {_n(found['measured'])} in data/menus.* (unchanged since the report)",
                        "fix": "a revision pass is asked to count them again and report" if asked else
                               busy_fix if busy else "none — reported; the next revision pass counts them again",
                        "applied": bool(asked)})
    s = revision_stuck(b, now) if only in (None, "label_revision_stuck") else None
    if s:
        out.append({"check": "label_revision_stuck",
                    "problem": "The outcomes' revision is overdue",
                    "evidence": f"due {_ago(s['due_since'], now)} ({_days_words(s['period'])}); it waits: {s['why']}",
                    "fix": "none — reported with why; “Revise the outcomes now” on the Data tab runs one",
                    "applied": False})
    n = method_streak(bid) if only in (None, "label_method_stuck") else 0
    if n > REPAIR_MAX:
        rep = latest(bid)
        told = bool(rep) and st.get("stuck_report") == rep["id"]
        if apply and rep and not told:
            db.notify(bid, "warn", WORDS["method_stuck"].format(name=b["name"], n=n))
            _set_state(bid, stuck_report=rep["id"])
        out.append({"check": "label_method_stuck",
                    "problem": "The labelling rule still blocks the outcomes after the repair passes",
                    "evidence": f"the newest {n} labels reports name the rule as the blocker (`method`) with the "
                                f"history below P34's floor of {LABEL_FLOOR} labelled rows",
                    "fix": "the member is told once per report: a steer or a changed “## Labelling policy” resets "
                           "the rule; “Revise the outcomes now” runs a pass" if not told else
                           "none — the member was told; a new report is judged again",
                    "applied": bool(apply and rep and not told)})
    return out



def _biz(bid: str) -> dict:
    b = db.business(bid)
    if not b:
        raise HTTPException(404, "unknown business")
    return b


@router.get("/api/businesses/{bid}/labels")
def get_labels(bid: str, days: str | None = None):
    return view(_biz(bid), days=days)


FILE_MAX = 200_000


@router.get("/api/businesses/{bid}/labels/file")
def get_labels_file(bid: str):
    import os
    b = _biz(bid)
    folder = pathlib.Path(b["folder"]).resolve()
    p = folder / LABELS_FILE
    if p.is_symlink() or not p.is_file() or p.resolve().parent != (folder / "research").resolve():
        raise HTTPException(404, f"{LABELS_FILE} is not written yet — the robot writes it with its labels report")
    try:
        st = p.stat()
        if st.st_size > FILE_MAX:
            raise HTTPException(422, {"errors": [f"{LABELS_FILE} is larger than {FILE_MAX // 1000} KB — open it in the "
                                                 "business folder"]})
        with os.fdopen(os.open(p, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0)), "rb") as fh:
            data = fh.read(FILE_MAX + 1)
    except OSError:
        raise HTTPException(404, f"{LABELS_FILE} is not readable now") from None
    if len(data) > FILE_MAX or b"\x00" in data:
        raise HTTPException(422, {"errors": [f"{LABELS_FILE} is not a text file of at most {FILE_MAX // 1000} KB"]})
    return {"name": LABELS_FILE, "text": data.decode("utf-8", errors="replace"), "bytes": len(data),
            "modified": st.st_mtime}


@router.put("/api/businesses/{bid}/labels/schedule")
def put_schedule(bid: str, request: Request, body: Any = Body(default={})):
    b = _biz(bid)
    from . import archive
    archive.refuse_if_archived(b)
    try:
        said = set_days(b, (body or {}).get("days") if isinstance(body, dict) else None, caller.label(request))
    except ValueError as e:
        raise HTTPException(403 if "agent" in str(e) else 422, str(e))
    return {"ok": True, "said": said, **view(db.business(bid) or b)}


@router.post("/api/businesses/{bid}/labels/deeper")
def post_deeper(bid: str, request: Request, body: Any = Body(default={})):
    b = _biz(bid)
    from . import archive
    archive.refuse_if_archived(b)
    c = caller.of(request)
    if c["agent"]:
        raise HTTPException(403, WORDS["agent_deeper"])
    choice = (body or {}).get("choice") if isinstance(body, dict) else None
    if choice not in ("pro", "senior"):
        raise HTTPException(422, "choice: pro | senior")
    out = start_deeper(b, choice, c["label"])
    if not out.get("ok"):
        raise HTTPException(int(out.get("status") or 409), out.get("detail") or "refused")
    q = open_deeper(bid)
    if q:
        db.x("UPDATE tasks SET status='answered', answer=?, answered_by=?, answer_seen=1, updated_at=? WHERE id=?",
             (OPTION_PRO if choice == "pro" else OPTION_SENIOR, c["label"], time.time(), q["id"]))
        events.state(bid, "tasks")
    st = state(bid)
    d = _deeper(st)
    d.update(answer=choice, answered_at=time.time(), by=c["label"], started=True, refused=None,
             run_id=out.get("run_id"), review_id=out.get("review_id"))
    _set_state(bid, deeper=db.jdump(d))
    return {"ok": True, **{k: out[k] for k in ("run_id", "review_id") if out.get(k)}}
