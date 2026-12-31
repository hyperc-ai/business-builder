from __future__ import annotations

import hashlib
import json
import math
import os
import pathlib
import re
import statistics
import string
import threading
import time
from typing import Any

from fastapi import APIRouter, Body, HTTPException, Request

from . import caller, column_notes, db, events, labelling_basis, workflow_schema

router = APIRouter()


CHECKS = ("design", "pipeline")
CHECK_TITLES = {"design": "Design check", "pipeline": "Pipeline check"}
CHECK_WHEN = {"design": "Before data collection", "pipeline": "Before the first P34 fit"}
LEVELS = ("must", "recommended", "note", "conditional")
LEVEL_WORDS = {"must": "Must", "recommended": "Recommended", "note": "Note", "conditional": "If required"}
LEVEL_TIPS = {"must": "Must hold", "recommended": "Highly recommended — a warning only, never failing",
              "note": "A note — it never gates",
              "conditional": "Must hold if required by the construction (otherwise not required: N/A)"}
ITEMS: tuple[tuple[int, str, str], ...] = (
    (1, "must", "Executable business instrument"),
    (2, "recommended", "Natural observation of outcomes"),
    (3, "must", "Historical menus covering the deployment distribution"),
    (4, "note", "Extrapolation without compulsory exploration"),
    (5, "must", "Substantial genuine choice"),
    (6, "must", "Complete source coverage"),
    (7, "must", "Faithful opportunity sets"),
    (8, "must", "Decision-time integrity"),
    (9, "must", "Natural quantity"),
    (10, "must", "Coherent volume response"),
    (11, "must", "Complete economic accounting"),
    (12, "must", "Predetermined investment horizon"),
    (13, "must", "Terminal liquidation or write-off"),
    (14, "conditional", "Explicit streaming context"),
    (15, "conditional", "External business mutexes"),
    (16, "conditional", "Coherent alternative universes"),
    (17, "must", "Evidence-based applicability decision"),
    (18, "must", "Items identifiable across all venues"),
)
ITEM = {n: {"n": n, "level": lvl, "title": title} for n, lvl, title in ITEMS}
N_ITEMS = len(ITEMS)
LATER_ITEMS = (18,)
LATER_LEVEL = "recommended"


def lines_required(b: dict | None) -> bool:
    if not b:
        return False
    try:
        from . import instrument
        return bool(instrument.line_items_required(b))
    except Exception:
        return False


def level_of(b: dict | None, n: int) -> str:
    lvl = ITEM[n]["level"]
    if n in LATER_ITEMS and not lines_required(b):
        return LATER_LEVEL
    return lvl


def _levels(b: dict | None) -> dict[int, str]:
    """Every item's level for `b` (one question to the instrument, not one per item)."""
    later = None
    out = {}
    for n, lvl, _ in ITEMS:
        if n in LATER_ITEMS:
            later = lines_required(b) if later is None else later
            lvl = lvl if later else LATER_LEVEL
        out[n] = lvl
    return out


VERDICTS = ("PASS", "FAIL", "UNVERIFIED", "N/A")
VERDICT_WORDS = {"PASS": "Passes", "FAIL": "Fails", "UNVERIFIED": "Not verified yet", "N/A": "Not required"}
VERDICT_TONES = {"PASS": "ok", "FAIL": "bad", "UNVERIFIED": "warn", "N/A": "muted"}
VERDICT_PARTS = {"PASS": ("pass", "--green"), "FAIL": ("fail", "--red"), "UNVERIFIED": ("unverified", "--gold"),
                 "N/A": ("na", "--ink3")}
NA_ITEMS = (4, 14, 15, 16)
SUMMARY_FIELDS = (
    ("source_completeness", "Source completeness"),
    ("bias_evidence", "Evidence of selection and observation bias"),
    ("choice_counts", "Genuine choice counts"),
    ("outcomes", "Observed and unknown outcomes"),
    ("sizing", "Sizing behaviour"),
    ("size_uncertainty", "Unobserved-size uncertainty (extent and causes)"),
    ("horizon", "Investment horizon"),
    ("terminal_policy", "Terminal policy"),
)
CONCLUSION_KEYS = ("applicable", "api_acceptance", "profitability")
EVIDENCE_MIN, EVIDENCE_MAX = 20, 1500
REMEDY_MIN, REMEDY_MAX = 10, 800
SUMMARY_MIN, SUMMARY_MAX = 10, 800
CONCLUSION_MIN, CONCLUSION_MAX = 10, 400
DOC_MAX = 65_536
MIN_CHOICES = 100
TARGET_CHOICES = 1000
NEAR_CHOICES = 90
RECENT_MENUS = 24
CHECKS_KEPT = 20
REQUIRED_WAIT_S = 86400.0
MEASURE_WAIT_S = 120.0
PROFILE_WAIT_S = 120.0
POLL_S = 0.5
EXIT_SHARE = 0.01
EXIT_FIXED_SHARE, EXIT_FIXED_MIN = 0.9, 100
EXIT_FIXED_CLASSES = ("speculated", "unstated")
EXIT_JUDGED_CLASSES = ("speculated", "unstated")
EXIT_UNMATCHED_SHARE = 0.5
EXIT_DAY_HOURS = 24.0
EXIT_CODES = ("exit_early", "exit_late")
TIMING_FIELDS = ("earliest_exit_T", "latest_exit_T", "evidence", "t_unit_hours")
TIMING_BOUNDS = ("earliest_exit_T", "latest_exit_T", "t_unit_hours")
TIMING_EVIDENCE_MIN, TIMING_EVIDENCE_MAX = 20, 800
T_UNIT_RE = re.compile(r"(?:(\d+(?:\.\d+)?)\s*|(one|an?)\s+)?(hour|day|week|month)s?", re.I)
T_UNIT_SPANS = {"hour": (1.0, 1.0), "day": (24.0, 24.0), "week": (168.0, 168.0), "month": (672.0, 744.0)}
TIMING_RECHECK = "applicability_timing_recheck"
TIMING_REF = "exit_timing_ref"
COLUMN_SHIFT_PSI = 0.25
COLUMN_UNLEARNED_BLANK = 0.99
COLUMN_FILLED_MIN = 0.5
COLUMN_SHIFT_WAIT_S = 120.0
COLUMN_PRICES = ("unit_price", "unit_cost")
COLUMN_RATIO = "unit_price / unit_cost"
COLUMN_DEFS = column_notes.FILE
COLUMN_SOURCE_MAX = 4_000_000
COLUMN_LISTED = 12
COLUMN_SHIFT_ENV = "HCB_COLUMN_SHIFT"
COLUMN_SHIFT_MODES = ("warning", "off")

CATEGORY = "applicability"
ACCEPT_OPTION = "Go ahead anyway — accept the failing check"
SKILL = "skills/applicability.md"
FILE = "research/APPLICABILITY.md"
REPORT_FILE = "research/applicability.json"
RUN_TITLE = "Applicability checks"
ACTION = "applicability"
MARKER = "<!-- hcb:applicability — written by the app after every `hcb applicability report`; never edit it -->"
FILE_MAX = 200_000
_KEEP_TAIL = ("on this check keeping it is the member's own “Go ahead anyway” (the app adds it, bound to the check): "
              "your option accepts nothing, and the member who picks it is asked again. Offer only work that changes "
              "the timing back — reconstruct the sales inside the former bounds — and leave keeping it to the app's "
              "option")

WORDS = {
    "agent_accept": ("Going ahead although a P34 applicability check fails is the member's decision — tell them; they "
                     "accept it on the Market tab (“Go ahead anyway”) or by answering the robot's question."),
    "archived": "The business is archived — unarchive it first.",
    "not_started": "Start the business first — the robot checks the design at the end of Discover.",
    "busy": "The business's robot is at work — “Assess now” waits until its run ends.",
    "run_off": "RUN is off — switch it on to assess at this stage (or wait for the next stage).",
    "not_failing": "This check does not fail — nothing to accept.",
    "not_newest": "A newer {check} check was recorded since — accept that one, if it fails.",
    "stale": "This check is out of date — {why}. The robot records it again first.",
    "already": "You accepted this check already.",
    "unknown": "No such applicability check for this business.",
    "check_id": "check_id: the id of the failing check to accept (the card's “Go ahead anyway”).",
    "robot": ("Only the member accepts a failing applicability check — a robot reconsiders and fixes the design, or "
              "asks with `hcb ask \"…\" --applicability`."),
    "agent_fit": ("A P34 fit while the applicability pipeline check does not let it go ({missing}) is the member's "
                  "decision — their own “Fit now”. Tell them; they may also accept the failing check on the Market "
                  "tab (“Go ahead anyway”)."),
    "paused": "The business is paused (DATA is off) — switch it on first; “Assess now” is a robot run.",
    "held": "The business is held ({status}) — “Assess now” is a robot run: it can start once the business runs again.",
    "waiting": ("The robot waits for your answer to its question about a failing applicability check — answer it "
                "first (“Go ahead anyway”, or what to change)."),
    "measuring": ("the app is measuring the rebuilt tables (or they changed while it measured them) — its own counts "
                  "of the deals (items 3 and 5) are part of the pipeline check: record it again in a minute. If this "
                  "repeats, `hcb p34 validate` says what keeps the tables from being read"),
    "profiling": ("the app is profiling the rebuilt history (data/menus.* changed since its last count of the deals "
                  "per historical menu, item 5) — {waits} — record the pipeline check again in a few minutes"),
    "kept": ("KEPT, not recorded yet: the app is counting the deals per historical menu of the rebuilt history "
             "(item 5 — data/menus.* changed since its last count) and judges the pipeline check on that count — "
             "{waits}. Your report passed validation: the app records it itself as soon as the count lands. Do NOT "
             "run `hcb applicability report` again for it."),
    "kept_next": ("Go on with the stage (`hcb menu ready …`, then `hcb done --summary \"…\"`): the supervisor waits "
                  "for the check and goes on to the P34 fit once it lets the fit go; a check that fails comes back to "
                  "the robot with what to fix."),
    "kept_next_assess": ("Nothing else to do for it: end the run (`hcb done --summary \"…\"`) — the app records the "
                         "check when the count lands."),
    "waits_none": "its profile starts in a moment",
    "waits_again": "its profile has not counted these tables yet ({why})",
    "waits_own_starting": "its profile is starting",
    "waits_own_waiting": "its profile waits for memory since {at}",
    "waits_own_running": "its profile runs since {at}",
    "waits_other_starting": "behind {name}'s profile, which is starting",
    "waits_other_waiting": "behind {name}'s profile, which waits for memory since {at}",
    "waits_other_running": "behind {name}'s profile, running since {at}",
    "kept_hold": ("“First menu” is done but for its P34 applicability pipeline check, kept until the app has "
                  "counted the rebuilt history — the supervisor goes on once the app has recorded it"),
    "kept_recorded": "the pipeline check kept since {at} is recorded: {head}",
    "kept_dropped": "the pipeline check kept since {at} is not recorded: {why}",
    "kept_left": "the business left “{stage}” since",
    "kept_expired": "the app could not count the rebuilt history within {h} hours ({waits})",
    "kept_refused": "the app refuses it now: {errors}",
    "kept_run_missing": ("The app recorded the P34 applicability pipeline check you reported at {at} (kept while it "
                         "counted the rebuilt history): {note}\nFirst menu's exit still needs: {missing}. Do that, "
                         "then end with `hcb done --summary \"…\"`: the supervisor goes on to the fit once the exit "
                         "check passes."),
    "kept_run_dropped": ("The P34 applicability pipeline check you reported at {at} was kept until the app had counted "
                         "the rebuilt history, and is NOT recorded: {why}.\nRecord it again (" + SKILL + ") — after "
                         "`hcb p34 validate` passes again when a table changed — then end with `hcb done --summary "
                         "\"…\"`: the supervisor goes on to the fit once the check lets it."),
    "accept_option": ("--option: accepting a failing check is the app's own action — do not word an option as "
                      "“Accept the timing”, “Approve the failing check” or “Go ahead anyway”. Record the current "
                      "failing check first; the app adds its exact acceptance option. Word your options as the "
                      "changes the member may choose"),
    "accept_unbound": ("this question asks the member to accept an applicability check, but no current failing "
                       "check can be attached to it. Record the check first with its honest FAIL verdicts and "
                       "conclusions.applicable=false (a rejected report was not stored), then ask without your "
                       "own acceptance option: the app adds the action bound to that check. A question choosing "
                       "different work may still be asked; its answer accepts no check"),
    "ask_stale": ("the {check} check is out of date — {why}: record it again first (`hcb applicability report --check "
                  "{check} --file " + REPORT_FILE + "`), then ask. An out-of-date check carries no “Go ahead anyway”: "
                  "no answer to a question asked now could accept it, and the member would be asked again (a "
                  "question about other work goes without --applicability)"),
    "timing_keep": "--option “{option}” keeps the moved timing ({what}): " + _KEEP_TAIL,
    "timing_keep_yes": ("--option “{option}” agrees to your question keeping the moved timing ({what}): "
                        + _KEEP_TAIL),
    "question_changed": ("the existing question was not about this failing applicability check — its acceptance "
                         "action was not changed. Ask a new question with a new title explaining the current "
                         "failing check and the choices; never reuse an earlier question to accept a new risk"),
    "uncovered": (" The member said “Go ahead anyway” to check #{id}, and that does not count for this one: {why}. When the design "
                  "is to stay as it is, ask them again (`hcb ask \"…\" --applicability`): the app adds “Go ahead anyway” itself. What they "
                  "sell and what is online already is theirs to change, not a way to pass a check."),
    "never_game": ("Never make it pass by masking known outcomes, inventing uncertainty, dropping deals, cutting "
                   "recorded sales from the tape, giving a sale a sale_source it does not have, padding menus with "
                   "duplicates, expired deals or quantity variants, or moving the declared timing to fit the tape — "
                   "reconstruct the sales on the operation's own timeline."),
    "resume": ("The member accepted the failing P34 applicability {check} check ({items}) — “Go ahead anyway”: its "
               "gate passes now. Finish this stage's work and end with `hcb done --summary \"…\"`."),
    "resume_timing": ("The member accepted the failing P34 applicability {check} check ({items}) — “Go ahead "
                      "anyway”. It was recorded before the app checked the Sales exits against the business's "
                      "declared timing: record the pipeline check again with `timing` first (`hcb applicability "
                      "report --check pipeline --file {file}`) — the acceptance carries to it if the app finds "
                      "nothing new. Then finish this stage's work and end with `hcb done --summary \"…\"`."),
    "stale_labels": "the labelling changed after it",
    "stale_labels_what": "the labelling changed after it ({what})",
    "timing": ("timing is required at the pipeline check: an object {earliest_exit_T, latest_exit_T, evidence, "
               "t_unit_hours} — the delays after the decision (the menu row's T, in the menus' T unit) between which "
               "a sale can happen under the business's policy (`hcb applicability schema` shows it)"),
    "timing_field": "timing.{k}: unknown field (allowed: earliest_exit_T, latest_exit_T, evidence, t_unit_hours)",
    "timing_earliest": ("timing.earliest_exit_T is required: a number ≥ 0 — the first moment after the decision a unit "
                        "can be sold (clock start + delivery + inspection + listing), in T"),
    "timing_latest": ("timing.latest_exit_T is required: a number ≥ earliest_exit_T — the horizon after the decision "
                      "(the write-off point), in T"),
    "timing_order": ("timing.latest_exit_T: {latest} is before earliest_exit_T {earliest} — the latest exit comes at "
                     "or after the earliest"),
    "timing_evidence": ("timing.evidence is required: {lo}–{hi} characters — where the business states the delays "
                        "(business_description.md ## Horizon and write-off, the scheme's steps) and how they add up"),
    "timing_evidence_long": "timing.evidence: at most {hi} characters ({n:,})",
    "timing_unit": "timing.t_unit_hours: a number > 0 (the hours one T stands for), or null (sessions, ticks)",
    "applicable_found": "; the app found: {found}",
    "exits_off": "the app's history profile is off on this install",
    "exits_pending": "the history's profile has not counted data/sales.* as it is now",
    "exits_failed": "the history's profile failed: {why}",
    "exits_unmatched": "{n} with a key no historical menu holds",
    "exits_ambiguous": "{n} on a key historical menus hold at two different T",
    "exits_no_t": "{n} without a T",
    "at_least": "at least {n}",
    "count_range": "at least {lo} and up to {hi}",
    "share_range": "{lo} to {hi}",
    "delay_one": "{a} T", "delay_span": "{a}–{b} T", "delay_span_hours": "{a}–{b} T ({x} to {y})",
    "delay_early": "as early as {a}", "delay_late": "as late as {b}",
    "exit_blank": (" (counted with any reconstructed sales rows of {methods}, which P34 is not sent — the member "
                   "leaves those methods blank; the app times the exits by class, not by method)"),
    "exit_risk": (" (counted with any reconstructed sales rows the member's risk settings leave out of what P34 is "
                  "sent — {words}; the app times the exits by class)"),
    "bound": "{t}: {evidence}",
    "moved_early": "the earliest exit from {old} to {new}",
    "moved_late": "the latest exit from {old} to {new}",
    "moved_and": " and ",
    "moved_timing": "{lo} to {hi}: {evidence}",
    "moved_timing_check": "check #{check}, {lo} to {hi}: {evidence}",
    "moved_notice": ("“{name}”: the robot moved the Sales timing of the P34 applicability pipeline check — {what} — "
                     "and the reconstructed Sales rows the earlier timing failed now pass ({n} of {of} reconstructed "
                     "or unclassified rows P34 is sent). Whether the business can sell that soon (or that late) is "
                     "your decision: “Go ahead anyway” on the Market tab accepts the new timing; otherwise the robot "
                     "reconstructs the sales on the operation's timeline."),
    "moved_unit": ", with one T from {old} to {new}",
    "moved_uncovered": " The “Go ahead anyway” you gave the earlier one does not cover it.",
    "moved_also": " The check also fails {items} — the robot reconsiders the design; the Market tab says why.",
    "asked_replaced": ("“Go ahead anyway”: the check the question was about was replaced by a newer one failing other "
                       "items, moving the timing further than the member saw, or no longer failing — nothing is "
                       "accepted; the robot reads the answer"),
    "unit_range": "{lo} to {hi}",
    "zero_delay_at": "a sale at the decision itself",
    "zero_delay_day": "under a day after the decision",
    "t_hours": "{t} T ({span})",
    "span": {"hour": ("hour", "hours"), "day": ("day", "days"), "week": ("week", "weeks")},
    "stale_timing": ("it was recorded before the app checked the Sales exits against the business's declared timing "
                     "(the report's `timing`)"),
    "stale_exits": "the app counted the Sales tape again after it: {what}",
    "stale_exits_policy": "the outcome policy changed after it: {what}",
    "stale_exit_early": ("{n} of {of} reconstructed or unclassified Sales rows P34 is sent sell before the earliest "
                         "exit it declares ({t})"),
    "stale_exit_late": ("{n} of {of} reconstructed or unclassified Sales rows P34 is sent sell past the latest exit it "
                        "declares ({t})"),
    "column_how": " — optional source reference in {file}: \"{column}\": \"<file>:<function>\"",
    "column_how_named": " — {file} names {function} for it, but {why}",
    "column_how_ratio": (" — optional references for unit_price and unit_cost in {file}: \"unit_price\": "
                         "\"<file>:<function>\", \"unit_cost\": \"<file>:<function>\""),
    "column_how_broken": " — {why}",
    "column_def_none": "no function named",
    "column_error": "the comparison failed",
    "column_pending": "the comparison was still running after {s} s",
    "column_ref": "the comparison did not read the history P34 learns from",
    "column_none_settled": ("no settled menu yet: P34 learns from none of the menus it is sent (each is still within "
                            "its write-off)"),
    "column_no_task": "today's menu has no rows",
    "column_off": "the column check is switched off on this install ({env}=off)",
}

WORDS_UI = {
    "title": "P34 applicability",
    "text": ("Before collecting data and again before the first P34 fit, the robot checks this business against "
             f"P34's {N_ITEMS} applicability requirements."),
    "design": CHECK_TITLES["design"], "pipeline": CHECK_TITLES["pipeline"],
    "design_when": CHECK_WHEN["design"], "pipeline_when": CHECK_WHEN["pipeline"],
    "chip_none": "Not yet", "chip_legacy": "Not assessed yet", "chip_pass": "Passes", "chip_fail_one": "Fails 1 item",
    "chip_fail": "Fails {n} items", "chip_accepted": "Accepted by you", "chip_stale": "Out of date",
    "conclusions": "Three separate conclusions",
    "applicability": "Applicability", "api_acceptance": "API acceptance", "profitability": "Profitability",
    "robot_says": "The robot says",
    "problems": "What the app found", "problems_tip": "The app's own counts: each fails the check whatever the robot "
                                                      "says about the item",
    "warnings": "Worth a look", "warnings_tip": "Shown, never failing",
    "facts": "What the app measured",
    "items": f"The {N_ITEMS} requirements", "item_later": "Not assessed yet", "shown": "Verdicts of the {check}, {ago}",
    "col_n": "#", "col_requirement": "Requirement", "col_level": "Level", "col_verdict": "Verdict",
    "col_evidence": "Evidence", "col_remedy": "Remedy",
    "summary": "The robot's report",
    "more": "Show more", "less": "Show less",
    "accept": "Go ahead anyway", "cancel": "Cancel",
    "assess": "Assess now", "open_file": "Open APPLICABILITY.md",
    "verdicts": dict(VERDICT_WORDS), "levels": dict(LEVEL_WORDS), "level_tips": dict(LEVEL_TIPS),
    "empty": ("Not assessed yet — the robot checks the design at the end of Discover and the pipeline before the "
              "first P34 fit."),
    "legacy": ("This business started before the checks existed; “Assess now” runs them (a robot run, charged like "
               "any)."),
    "verdict_by_app": VERDICT_WORDS["FAIL"], "robot_verdict": "By the app's count — the robot says “{verdict}”",
    "question": "The robot asked you about this check (Question #{id}): “{title}”",
    "question_holds": "It is stopped until you answer.",
    "question_accept": "“Go ahead anyway” here answers it too.",
    "question_link": "Answer it on the Tasks tab",
    "question_about": ("What “Go ahead anyway” accepts: the {check} check failing {items} — every verdict on the "
                       "Market tab"),
    "running": "The robot is assessing now — watch it in the thinking console.",
    "accepted": "Accepted — the robot goes ahead although the check fails.",
    "resumes": "It resumes now.",
    "still_waits": "The robot still waits for your answer to “{title}”.",
    "answered_by_accept": "Go ahead anyway — you accepted the failing P34 applicability check (Market tab)",
    "feasibility_held": "The P34 applicability check below holds the fit until it passes (or you accept it).",
    "chip_stale_labels": "Out of date — the labelling changed",
    "stale_labels_line": "The labelling changed after this check.",
    "stale_labels_line_what": "The labelling changed after this check ({what}).",
    "accept_found": "It accepts what the app found too — {found}.",
    "chip_stale_timing": "Out of date — the Sales timing",
    "stale_timing_line": ("The app now checks the Sales exits against the business's declared timing, which this "
                          "check predates."),
    "chip_stale_exits": "Out of date — the Sales exits",
    "stale_exits_line": "The app counted the Sales tape again after this check: {what}.",
    "chip_stale_policy": "Out of date — the outcome policy",
    "stale_policy_line": "The outcome policy changed after this check: {what}.",
    "fact_timing": "Exit timing (declared)",
    "fact_timing_span": "{lo}–{hi} T after the decision", "fact_timing_one": "{lo} T after the decision",
    "fact_timing_unit": " (1 T = {span})",
    "fact_exits": "Sales after their decision",
    "fact_exits_value": ("{matched} of {rows} rows timed against their decision — {classes}; {early} before the "
                         "earliest exit, {late} past the latest"),
    "fact_exits_kept": ("; of them {early} recorded sales before the earliest exit and {late} past the latest — kept on "
                        "the tape (the whole record), never counted for their line item"),
    "fact_exits_class": "{cls}: fewest {lo}, median {mid}, most {hi} T",
    "fact_exits_several": ("; {keys} in menus at several T — a sale timed after the earliest of its key's decisions "
                           "whose window holds it, {rows} inside two windows or more (P34 counts them for each)"),
    "fact_exits_none": "not measured — {why}",
    "fact_outcomes": "Outcomes in the history",
    "fact_outcomes_deals": "{labelled} of {deals} deals labelled · {none} without one ({rows} rows: {lrows} labelled)",
    "fact_outcomes_rows": "{labelled} of {rows} rows labelled · {none} without one",
    "fact_audit": "The outcome audit (by deal)",
    "fact_audit_value": "{labelled} of {deals} deals with an outcome ({share}) · {unknown} without{split} · {found}",
    "fact_audit_split": " · the outcomes change kind at menu {menu} (T {T})",
    "fact_audit_found": "{n} finding{s} ({k} serious) — research/OUTCOME_AUDIT.md",
    "fact_audit_none": "no finding — research/OUTCOME_AUDIT.md",
    "fact_audit_older": ("{labelled} of {deals} deals with an outcome ({share}) · {unknown} without — measured on "
                         "older tables (they changed since): its findings are judged with the next profile — "
                         "research/OUTCOME_AUDIT.md"),
    "fact_columns": "Today's columns against the history P34 learns from",
    "fact_columns_value": "{n} columns against {learned}",
    "fact_columns_moved": " · {k} moved (PSI ≥ {floor}): {moved}",
    "fact_columns_still": " · none moved (PSI ≥ {floor}){largest}",
    "fact_columns_unlearned": " · {u} filled today and blank there",
    "fact_columns_none": "not measured — {why}",
}

db.register_schema("""
CREATE TABLE IF NOT EXISTS applicability_checks (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  business_id TEXT NOT NULL,
  "check" TEXT NOT NULL,
  at REAL NOT NULL,
  run_id TEXT,
  stage TEXT NOT NULL DEFAULT '',
  items TEXT NOT NULL DEFAULT '[]',
  summary TEXT NOT NULL DEFAULT '{}',
  conclusions TEXT NOT NULL DEFAULT '{}',
  facts TEXT NOT NULL DEFAULT '{}',
  problems TEXT NOT NULL DEFAULT '[]',
  warnings TEXT NOT NULL DEFAULT '[]',
  result TEXT NOT NULL DEFAULT 'fail',
  failing TEXT NOT NULL DEFAULT '[]',
  fingerprint TEXT,
  line_item_at REAL,
  accepted_at REAL,
  accepted_by TEXT,
  accepted_via TEXT
);
CREATE INDEX IF NOT EXISTS applicability_checks_business ON applicability_checks(business_id, "check", id);
""")
db.ensure_column("tasks", "applicability_check", "INTEGER")
db.ensure_column("applicability_checks", "labelling", "TEXT")
db.ensure_column("applicability_checks", "labelling_basis", "TEXT")
db.ensure_column("applicability_checks", "timing", "TEXT")
db.register_schema("""
CREATE TABLE IF NOT EXISTS applicability_kept (
  business_id TEXT PRIMARY KEY,
  "check" TEXT NOT NULL,
  doc TEXT NOT NULL,
  run_id TEXT,
  stage TEXT NOT NULL DEFAULT '',
  at REAL NOT NULL,
  fingerprint TEXT,
  labelling TEXT,
  waits TEXT NOT NULL DEFAULT '',
  tries INTEGER NOT NULL DEFAULT 0,
  tried_at REAL,
  error TEXT NOT NULL DEFAULT ''
);
""")
workflow_schema.BUSINESS_TABLES = (*workflow_schema.BUSINESS_TABLES,
                                   *(t for t in ("applicability_checks", "applicability_kept")
                                     if t not in workflow_schema.BUSINESS_TABLES))


class Invalid(ValueError):
    """A report refused: every error at once."""

    def __init__(self, errors: list[str]):
        super().__init__("; ".join(errors))
        self.errors = errors


class Pending(Invalid):

    def __init__(self, errors: list[str], waits: str = "", measured: dict | None = None):
        super().__init__(errors)
        self.waits = waits
        self.measured = measured



def _ago(ts: float | None, now: float | None = None) -> str:
    from .datastream import _ago as ago
    return ago(ts, now) if ts else ""


def _utc(ts: float | None) -> str:
    return time.strftime("%Y-%m-%d %H:%M UTC", time.gmtime(float(ts))) if ts else "never"


def _n(v: Any) -> str:
    try:
        return f"{int(v):,}"
    except (TypeError, ValueError):
        return "?"


def _items_words(ns: list[int], titles: bool = True, most: int = 6) -> str:
    ns = sorted({int(n) for n in ns})
    head = ", ".join(str(n) for n in ns)
    if titles and ns and len(ns) <= most:
        head += " (" + "; ".join(ITEM[n]["title"] for n in ns if n in ITEM) + ")"
    return head


def _item_word(ns: list[int]) -> str:
    return "item" if len(ns) == 1 else "items"



EXAMPLE = {
    "check": "design",
    "items": [
        {"n": 1, "verdict": "PASS",
         "evidence": "decision_line_item.md: one line = one lot bought at the hammer price + 12 % buyer's fee, resold "
                     "on the dealer platform within 8 weeks; feasible size 1 lot (a unique machine); the cash returns "
                     "with the resale payout (business_description.md, ## Realized-profit formula)."},
        {"n": 2, "verdict": "PASS",
         "evidence": "Realized outcomes are known for the lots we (or a dealer) bought and resold; a lot nobody "
                     "bought gets the outcome its model's next dealer sale shows where the dealer feed covers it, and "
                     "stays blank where it does not: the auction house publishes hammer prices, never what a lot "
                     "nobody bought would have resold for (research/discovery.md, Sources)."},
        {"n": 3, "verdict": "UNVERIFIED",
         "evidence": "The auction house's archive keeps every catalogue since 2021 (research/discovery.md): each past "
                     "catalogue is the menu as it stood on its sale day.",
         "remedy": "Verified at First menu: deals per historical menu against the current catalogue's size, from the "
                   "built data/menus.* (the pipeline check)."},
        {"n": 4, "verdict": "N/A",
         "evidence": "No exploratory or random trade is planned: P34 is fitted on the history as it is."},
        {"n": 5, "verdict": "UNVERIFIED",
         "evidence": "Catalogues hold 300–1,200 lots a week (sampled 6 catalogues, research/discovery.md); quantity "
                     "variants do not exist (unique machines).",
         "remedy": "Count distinct lots per historical menu and on the current menu once data/menus.* is built "
                   "(First menu)."},
        {"n": 6, "verdict": "PASS",
         "evidence": "Every source found is planned: the catalogue archive, hammer prices, dealer resale listings, "
                     "transport quotes (research/discovery.md, Sources table: 4 of 4 planned)."},
        {"n": 7, "verdict": "PASS",
         "evidence": "Eligibility rule written in research/discovery.md: every lot in the Midwest region with a "
                     "condition grade, the same rule for history and today's catalogue; no outcome is used."},
        {"n": 8, "verdict": "PASS",
         "evidence": "Features are the catalogue's fields as published 48 h before the sale (America/Chicago); the "
                     "hammer and resale prices go only into profit and the Sales tape."},
        {"n": 9, "verdict": "PASS",
         "evidence": "Quantity = lots bought (0 or 1 per unique machine); order_limits: at most 1 per key, budget "
                     "$40,000 a week (business_description.md, ## Parameters)."},
        {"n": 10, "verdict": "PASS",
         "evidence": "One unit per key (a unique machine): buying 0 commits nothing, 1 commits the hammer price + "
                     "fee. Sale side: the dealer platform resells a machine once, so a bought lot sells its one unit "
                     "or none (one Sales row at most); no key has a second quantity option, so no proportional "
                     "scaling is assumed — the pipeline check counts both sides in the built files."},
        {"n": 11, "verdict": "PASS",
         "evidence": "profit = resale payout − hammer − 12 % fee − transport − $15/week storage − 8 % dealer "
                     "commission (business_description.md, ## Realized-profit formula), in USD."},
        {"n": 12, "verdict": "PASS",
         "evidence": "Horizon: 8 weeks from the sale day (the clock starts at the hammer); no early exit except a "
                     "sale; the same for history and today's catalogue (## Horizon and write-off)."},
        {"n": 13, "verdict": "PASS",
         "evidence": "Unsold after 8 weeks: liquidated to a dealer at 60 % of the price guide within 1 week; if that "
                     "fails, written off to 0; later recoveries are recorded apart (## Horizon and write-off)."},
        {"n": 14, "verdict": "N/A",
         "evidence": "Not required: every weekly catalogue holds 300+ lots, so no past opportunities are needed as "
                     "scoring context."},
        {"n": 15, "verdict": "N/A",
         "evidence": "Not required: no two lots share a resource beyond the weekly budget, which the app sizes after "
                     "P34's selection."},
        {"n": 16, "verdict": "N/A",
         "evidence": "Not required: one menu and one Sales tape; no alternative universes are built."},
        {"n": 17, "verdict": "UNVERIFIED",
         "evidence": "Each requirement is recorded here with its evidence; the counts that need data come at the "
                     "pipeline check.",
         "remedy": "The pipeline check at First menu, after `hcb p34 validate` passes, verifies items 3 and 5 and "
                   "states applicability."},
        {"n": 18, "verdict": "PASS",
         "evidence": "research/INSTRUMENT.md, ## Line items: one lot is one line (product ID exact match on the "
                     "auction house's lot number, column `lot_id`); the dealer platform lists the machine under its "
                     "model and build number (column `model_build`), which the catalogue page also states — the "
                     "member and both venues can tell which machine a line is. The rule was recorded before any "
                     "outcome was rebuilt and is the same for past catalogues, today's catalogue and the sales."},
    ],
    "summary": {
        "source_completeness": "4 of 4 sources found are planned: the catalogue archive, hammer prices, dealer "
                               "listings and transport quotes — nothing withheld.",
        "bias_evidence": "Outcomes are observed only for the lots bought and resold; lots nobody bought have one only "
                         "where the dealer feed covers their model — the selection bias P34 corrects.",
        "choice_counts": "300–1,200 distinct lots a weekly catalogue (6 catalogues sampled); no quantity variants.",
        "outcomes": "Observed: our resales; speculated: the next dealer sale of the same model and condition within "
                    "8 weeks (once per catalogue), none in a covered week = the write-off; unknown: lots the "
                    "dealer feed does not cover.",
        "sizing": "0 or 1 lot per machine; the weekly budget is sized by the app after P34's selection.",
        "size_uncertainty": "None from quantity (one unit per key); the uncertainty is the resale price and time.",
        "horizon": "8 weeks from the hammer, the same for history and today's catalogue.",
        "terminal_policy": "Liquidation to a dealer at 60 % of the price guide within 1 week, else a write-off to 0.",
    },
    "conclusions": {
        "applicable": False,
        "api_acceptance": "Not validated yet: no table is built before data collection.",
        "profitability": "Not demonstrated: no trade yet.",
    },
    "timing": {"earliest_exit_T": 1, "latest_exit_T": 9, "t_unit_hours": 168,
               "evidence": "T is one week (## Parameters). ## Horizon and write-off: collection and transport take "
                           "up to a week after the hammer, so a lot lists for resale 1 week after its sale day at "
                           "the earliest; unsold at 8 weeks it is liquidated within 1 week (week 9), else written "
                           "off — no sale after week 9."},
}


def schema_rules() -> list[str]:
    return [
        "check: design (end of Discover, before any data is collected) | pipeline (end of First menu, after "
        "`hcb p34 validate` passed, before the first P34 fit) — `--check` gives it",
        f"items[]: {N_ITEMS} entries, n 1..{N_ITEMS} once each — n, verdict PASS | FAIL | UNVERIFIED | N/A, evidence "
        f"({EVIDENCE_MIN}–{EVIDENCE_MAX} characters: what and where — file paths, counts, formulas), remedy "
        f"({REMEDY_MIN}–{REMEDY_MAX}; required for FAIL and UNVERIFIED — at the design check: how and when it will be "
        "verified)",
        f"N/A only for items {', '.join(map(str, NA_ITEMS))} (with the evidence why this construction does not need it)",
        f"item {', '.join(map(str, LATER_ITEMS))} (Items identifiable across all venues) is the newest: a report "
        "without it is still accepted and reads “not assessed yet” on it — but the check of a business whose "
        "instrument must say how its units are grouped into lines (research/INSTRUMENT.md, ## Line items; `hcb "
        "instrument lines`) needs it; for every other business it is a warning only, never failing",
        f"summary: the 8 fields item 17 names, each {SUMMARY_MIN}–{SUMMARY_MAX} characters — "
        + ", ".join(k for k, _ in SUMMARY_FIELDS),
        f"conclusions: applicable (true | false), api_acceptance and profitability ({CONCLUSION_MIN}–{CONCLUSION_MAX} "
        "characters each) — three separate conclusions; applicable: true only when every applicable requirement "
        "passes (an item not verified yet is not a pass)",
        f"timing (the pipeline check's — required there): {{earliest_exit_T ≥ 0, latest_exit_T ≥ earliest_exit_T, "
        f"evidence ({TIMING_EVIDENCE_MIN}–{TIMING_EVIDENCE_MAX} characters), t_unit_hours (> 0, or null for sessions "
        "or ticks)} — inclusive delays after the decision (the menu row's T), in the menus' T unit, between which a "
        "sale can happen under the business's policy: earliest = clock start + delivery + inspection + listing (the "
        "first moment a unit can be sold), latest = the horizon (the write-off point). P34 replays a sale at "
        "Sales.T − T(menu of its key): the app measures that delay for every Sales row and fails item 12 when the "
        "rows P34 is sent sell outside it",
        "the app computes the result: design — no must-hold or required conditional item FAILs; pipeline — every "
        "must-hold item PASS, every conditional one PASS or N/A; and in both no problem in the app's own counts "
        f"(at least {MIN_CHOICES} distinct deals on the current menu and in the median historical menu, at least one "
        f"historical menu; at the pipeline check, under {EXIT_SHARE:.0%} of the Sales rows P34 is sent selling before "
        "the declared earliest exit or past the latest — item 12)",
        f"the whole document at most {DOC_MAX // 1024} KB; never a secret",
    ]


def _text(v: Any) -> str:
    return v.strip() if isinstance(v, str) else ""


def _int(v: Any) -> int | None:
    return v if isinstance(v, int) and not isinstance(v, bool) else None


def validate(doc: Any, check: Any = None) -> list[str]:
    """Every error of a report at once (paths like `items[4].remedy`)."""
    from . import secretscan
    errs: list[str] = []
    if not isinstance(doc, dict):
        return ["the report must be a JSON object (`hcb applicability schema` prints the format and an example)"]
    allowed = {"check", "items", "summary", "conclusions", "timing"}
    for k in sorted(set(doc) - allowed):
        errs.append(f"{k}: unknown field (allowed: {', '.join(sorted(allowed))})")
    own = doc.get("check")
    chk = check if check not in (None, "") else own
    if chk not in CHECKS:
        errs.append("check: design | pipeline (`--check design` at the end of Discover, `--check pipeline` at First "
                    "menu after `hcb p34 validate` passed)")
    elif own not in (None, "") and check not in (None, "") and own != check:
        errs.append(f"check: the document says {own!r} but --check says {check!r}")
    try:
        size = len(json.dumps(doc, ensure_ascii=False).encode())
    except (TypeError, ValueError):
        size = 0
        errs.append("the report holds a value that is not JSON")
    if size > DOC_MAX:
        errs.append(f"the report is {size:,} bytes — at most {DOC_MAX:,}: the details belong in files the evidence "
                    "names")
    items = doc.get("items")
    seen: dict[int, int] = {}
    if not isinstance(items, list):
        errs.append(f"items is required: a list of the {N_ITEMS} requirements, n 1..{N_ITEMS} once each")
        items = []
    for i, it in enumerate(items):
        p = f"items[{i}]"
        if not isinstance(it, dict):
            errs.append(f"{p}: an object {{n, verdict, evidence, remedy}}")
            continue
        for k in sorted(set(it) - {"n", "verdict", "evidence", "remedy"}):
            errs.append(f"{p}.{k}: unknown field (allowed: n, verdict, evidence, remedy)")
        n = _int(it.get("n"))
        if n is None or n not in ITEM:
            errs.append(f"{p}.n: a whole number 1..{N_ITEMS} (the requirement's number in skills/applicability.md)")
        elif n in seen:
            errs.append(f"{p}.n: item {n} is also items[{seen[n]}] — each requirement once")
        else:
            seen[n] = i
        v = it.get("verdict")
        if v not in VERDICTS:
            errs.append(f"{p}.verdict: PASS | FAIL | UNVERIFIED | N/A")
        elif v == "N/A" and n is not None and n not in NA_ITEMS:
            errs.append(f"{p}.verdict: N/A only for items {', '.join(map(str, NA_ITEMS))} — item {n} applies to every "
                        "construction (PASS, FAIL or UNVERIFIED)")
        ev = it.get("evidence")
        if not isinstance(ev, str) or len(ev.strip()) < EVIDENCE_MIN:
            errs.append(f"{p}.evidence is required: {EVIDENCE_MIN}–{EVIDENCE_MAX} characters — what and where (file "
                        "paths, counts, formulas)")
        elif len(ev.strip()) > EVIDENCE_MAX:
            errs.append(f"{p}.evidence: at most {EVIDENCE_MAX} characters ({len(ev.strip()):,}) — the details belong "
                        "in the files it names")
        rem = it.get("remedy")
        if rem is not None and not isinstance(rem, str):
            errs.append(f"{p}.remedy: text")
            rem = None
        rt = _text(rem)
        if v in ("FAIL", "UNVERIFIED"):
            if len(rt) < REMEDY_MIN:
                errs.append(f"{p}.remedy is required for {v}: {REMEDY_MIN}–{REMEDY_MAX} characters — "
                            + ("how and when it will be verified" if v == "UNVERIFIED" else "the concrete fix"))
        if len(rt) > REMEDY_MAX:
            errs.append(f"{p}.remedy: at most {REMEDY_MAX} characters ({len(rt):,})")
    missing = [n for n in ITEM if n not in seen and n not in LATER_ITEMS]
    first = N_ITEMS - len(LATER_ITEMS)
    if isinstance(doc.get("items"), list) and missing:
        errs.append(f"items: {len(missing)} of the {first} requirements missing — {', '.join(map(str, missing))} "
                    "(each once)")
    if isinstance(doc.get("items"), list) and len(items) > len(ITEM):
        errs.append(f"items: {len(items)} entries — at most {N_ITEMS}")
    summ = doc.get("summary")
    if not isinstance(summ, dict):
        errs.append("summary is required: {" + ", ".join(k for k, _ in SUMMARY_FIELDS) + "} — item 17's report")
        summ = {}
    else:
        keys = {k for k, _ in SUMMARY_FIELDS}
        for k in sorted(set(summ) - keys):
            errs.append(f"summary.{k}: unknown field (allowed: {', '.join(k for k, _ in SUMMARY_FIELDS)})")
        for k, label in SUMMARY_FIELDS:
            t = summ.get(k)
            if not isinstance(t, str) or len(t.strip()) < SUMMARY_MIN:
                errs.append(f"summary.{k} is required: {label.lower()} — {SUMMARY_MIN}–{SUMMARY_MAX} characters")
            elif len(t.strip()) > SUMMARY_MAX:
                errs.append(f"summary.{k}: at most {SUMMARY_MAX} characters ({len(t.strip()):,})")
    con = doc.get("conclusions")
    if not isinstance(con, dict):
        errs.append("conclusions is required: {applicable: true|false, api_acceptance, profitability} — three "
                    "separate conclusions")
        con = {}
    else:
        for k in sorted(set(con) - set(CONCLUSION_KEYS)):
            errs.append(f"conclusions.{k}: unknown field (allowed: {', '.join(CONCLUSION_KEYS)})")
        if not isinstance(con.get("applicable"), bool):
            errs.append("conclusions.applicable is required: true or false (true only when every applicable "
                        "requirement passes)")
        for k in ("api_acceptance", "profitability"):
            t = con.get(k)
            if not isinstance(t, str) or len(t.strip()) < CONCLUSION_MIN:
                errs.append(f"conclusions.{k} is required: {CONCLUSION_MIN}–{CONCLUSION_MAX} characters, apart from "
                            "applicability")
            elif len(t.strip()) > CONCLUSION_MAX:
                errs.append(f"conclusions.{k}: at most {CONCLUSION_MAX} characters ({len(t.strip()):,})")
    timing = doc.get("timing")
    if chk == "pipeline":
        errs += _timing_errors(timing)
    values = None
    texts: list[tuple[str, Any]] = []
    if chk == "pipeline" and isinstance(timing, dict):
        texts.append(("timing.evidence", timing.get("evidence")))
    for i, it in enumerate(items):
        if isinstance(it, dict):
            texts += [(f"items[{i}].evidence", it.get("evidence")), (f"items[{i}].remedy", it.get("remedy"))]
    texts += [(f"summary.{k}", summ.get(k)) for k, _ in SUMMARY_FIELDS]
    texts += [(f"conclusions.{k}", con.get(k)) for k in ("api_acceptance", "profitability")]
    for path, t in texts:
        if isinstance(t, str) and t.strip():
            try:
                values = secretscan.own_values() if values is None else values
                why = secretscan.refusal(t, path, values=values)
            except Exception:
                why = None
            if why:
                errs.append(why)
    return errs


def _number(v: Any) -> int | float | None:
    """A JSON number (never a boolean), finite — else None."""
    if isinstance(v, bool) or not isinstance(v, (int, float)):
        return None
    return v if math.isfinite(v) else None


def _timing_errors(t: Any) -> list[str]:
    """The pipeline report's `timing`: every error at once (paths like `timing.earliest_exit_T`)."""
    if not isinstance(t, dict):
        return [WORDS["timing"]]
    errs = [WORDS["timing_field"].format(k=k) for k in sorted(set(t) - set(TIMING_FIELDS))]
    lo, hi = _number(t.get("earliest_exit_T")), _number(t.get("latest_exit_T"))
    if lo is None or lo < 0:
        errs.append(WORDS["timing_earliest"])
    if hi is None or hi < 0:
        errs.append(WORDS["timing_latest"])
    elif lo is not None and lo >= 0 and hi < lo:
        errs.append(WORDS["timing_order"].format(latest=_tn(hi), earliest=_tn(lo)))
    ev = t.get("evidence")
    if not isinstance(ev, str) or len(ev.strip()) < TIMING_EVIDENCE_MIN:
        errs.append(WORDS["timing_evidence"].format(lo=TIMING_EVIDENCE_MIN, hi=TIMING_EVIDENCE_MAX))
    elif len(ev.strip()) > TIMING_EVIDENCE_MAX:
        errs.append(WORDS["timing_evidence_long"].format(hi=TIMING_EVIDENCE_MAX, n=len(ev.strip())))
    u = t.get("t_unit_hours")
    if u is not None and (_number(u) is None or u <= 0):
        errs.append(WORDS["timing_unit"])
    return errs


def _timing_of(doc: Any) -> dict | None:
    t = doc.get("timing") if isinstance(doc, dict) else None
    if not isinstance(t, dict) or _timing_errors(t):
        return None
    u = _number(t.get("t_unit_hours"))
    return {"earliest_exit_T": t["earliest_exit_T"], "latest_exit_T": t["latest_exit_T"],
            "t_unit_hours": u if u and u > 0 else None, "evidence": _text(t.get("evidence"))}


def _tn(v: Any) -> str:
    f = float(v)
    return f"{int(f):,}" if f.is_integer() and abs(f) < 1e15 else f"{f:.6g}"


def _span(hours: float) -> str:
    h = float(hours)
    unit, n = ("hour", h) if h < 48 else ("day", h / 24) if h < 24 * 14 else ("week", h / 168)
    n = round(n, 1)
    words = WORDS["span"][unit]
    return f"{_tn(n)} {words[0] if n == 1 else words[1]}"


def _t_words(t: Any, hours: Any = None) -> str:
    if hours:
        return WORDS["t_hours"].format(t=_tn(t), span=_span(float(t) * float(hours)))
    return WORDS["delay_one"].format(a=_tn(t))


def _verdicts(doc: dict) -> dict[int, str]:
    return {int(it["n"]): it["verdict"] for it in doc.get("items") or [] if isinstance(it, dict)
            and _int(it.get("n")) in ITEM and it.get("verdict") in VERDICTS}


def failing_items(check: str, verdicts: dict[int, str], problems: list[dict] | None = None,
                  b: dict | None = None) -> list[int]:
    out: set[int] = set()
    levels = _levels(b)
    for n, _lvl, _ in ITEMS:
        lvl = levels[n]
        v = verdicts.get(n)
        if n in LATER_ITEMS and v is None and lvl != "must":
            continue
        if check == "design":
            if lvl in ("must", "conditional") and v == "FAIL":
                out.add(n)
        elif lvl == "must" and v != "PASS":
            out.add(n)
        elif lvl == "conditional" and v not in ("PASS", "N/A"):
            out.add(n)
    for p in problems or []:
        if _int(p.get("item")) in ITEM:
            out.add(int(p["item"]))
    return sorted(out)


def _all_pass(verdicts: dict[int, str], b: dict | None = None) -> list[int]:
    levels = _levels(b)
    return [n for n, _lvl, _ in ITEMS if (levels[n] == "must" and verdicts.get(n) != "PASS")
            or (levels[n] == "conditional" and verdicts.get(n) not in ("PASS", "N/A"))]



FOUND: dict[str, tuple[int, str]] = {
    "unmeasured": (5, "the app could not measure the rebuilt tables — its own counts of the deals (items 3 and 5) are "
                      "not verified: record the check again once it has (within a few minutes)"),
    "no_history": (3, "no historical menu at all — P34 needs the full menus of past decision moments (data/menus.*, "
                      "T < 0), each as it stood then"),
    "choices_current": (5, "the current menu has {deals} distinct deals — at least {floor} genuinely different choices "
                           "are needed ({target} or more where the market has them): widen the sourcing or the "
                           "filters, or enhance the instrument"),
    "unprofiled": (5, "the app could not count the deals per historical menu of the rebuilt history ({why}) — not "
                      "verified: record the check again once the app has profiled data/menus.* (the Data tab's "
                      "history chart shows it)"),
    "choices_median": (5, "the median historical menu has {median} distinct deals{of} — at least {floor} are needed in "
                          "each menu P34 learns from"),
    "counted_short": (5, "the history's full profile could not run on these tables ({why}): the app counted only the "
                         "deals per historical menu{exits}, and judged this check on that — its outcome audit has not "
                         "seen these tables yet"),
    "profile_older": (5, "the app's profile of the historical menus is older than data/menus.* — the deals per "
                         "historical menu are not checked on it"),
    "menus_under": (5, "{under} of {menus} historical menus{of} have fewer than {floor} deals — fewest {fewest}"),
    "choices_current_near": (5, "the current menu has {deals} distinct deals — under {floor}, but at least {near} "
                                "while the newest {recent} historical menus have a median of {median}: a warning "
                                "only (under {near}, or with a recent median under {floor}, it fails item 5)"),
    "history_quarter": (3, "the median historical menu has {median} deals, under a quarter of the current menu's "
                           "{deals} — history should approach the deployment menu's size"),
    "profile_pending": (5, "the app has not profiled the historical menus yet (it does within about 30 minutes): the "
                           "deals per historical menu are not checked"),
    "current_pending": (5, "the app has not measured the current menu yet (it does every 2 minutes): its deals are not "
                           "checked"),
    "recommended_2": (2, "Highly recommended item 2 ({title}) {how} — a warning only"),
    "exit_early": (12, "{n} of {of} reconstructed or unclassified Sales rows P34 is sent ({share}, {classes}) sell "
                       "{delays} after their decision — before the earliest exit the business declares ({bound}): "
                       "their labels count sales the line item could not make yet — reconstruct them inside its "
                       "window (a recorded sale: give its sale_source; it stays on the tape, never counted there)"),
    "exit_late": (12, "{n} of {of} reconstructed or unclassified Sales rows P34 is sent ({share}, {classes}) sell "
                      "{delays} after their decision — past the latest exit the business declares ({bound}): their "
                      "labels count sales after the horizon — reconstruct them inside its window (past the horizon a "
                      "unit is written off — no Sales row; a recorded sale: give its sale_source; it stays on the tape, "
                      "never counted there)"),
    "exit_early_minor": (12, "{n} of {of} reconstructed or unclassified Sales rows P34 is sent ({share}, {classes}) "
                             "sell {delays} after their decision — before the earliest exit the business declares "
                             "({bound}); under {floor} of them: a warning"),
    "exit_late_minor": (12, "{n} of {of} reconstructed or unclassified Sales rows P34 is sent ({share}, {classes}) "
                            "sell {delays} after their decision — past the latest exit the business declares "
                            "({bound}); under {floor} of them: a warning"),
    "exit_early_unsent": (12, "{n} speculated Sales rows sell {delays} after their decision — before the earliest exit "
                              "the business declares ({bound}); the outcome policy (observed outcomes only) keeps "
                              "them out of P34's request: a warning"),
    "exit_late_unsent": (12, "{n} speculated Sales rows sell {delays} after their decision — past the latest exit the "
                             "business declares ({bound}); the outcome policy (observed outcomes only) keeps them out "
                             "of P34's request: a warning"),
    "exit_fixed": (12, "{n} of {of} {cls} Sales rows ({share}) sell exactly {delay} after their decision — is that the "
                       "operation's timeline or a reconstruction's assumption?"),
    "exit_unmatched": (12, "{n} of {of} Sales rows ({share}) could not be timed against their decision — {why}: a "
                           "sale's key is the key of its historical menu rows (each T of it a decision of its own)"),
    "exit_zero_delay": (12, "the business declares its earliest exit at {t} — {when} — while its scheme has a {role} "
                            "step ({party}): declare the first moment a unit can be sold (delivery, inspection and "
                            "listing take time)"),
    "exit_timing_moved": (12, "the declared timing moved: {what} — {n} of {of} reconstructed or unclassified Sales "
                              "rows P34 is sent ({share}) sell outside the timing declared before ({was}), which this "
                              "one lets through ({now}): the member decides; reconstruct the sales inside each line "
                              "item's window, never move the bounds to fit them"),
    "exit_unmeasured": (12, "the app has not measured the Sales exits yet ({why}) — they are not checked against the "
                            "declared timing: record the check again once it has"),
    "timing_unit": (12, "the declared timing says one T stands for {said} (t_unit_hours {n}) while the business's T "
                        "unit is “{unit}” (t_unit_hours {plain}) — the delays are counted in the menus' own T: declare "
                        "the hours one T of data/menus.* stands for"),
    "identity_not_recorded": (18, "the instrument does not say how units are grouped into lines or how bundling is "
                                  "handled — record it (`hcb instrument lines`, then `hcb instrument lines set …`), "
                                  "or the member sets it on the Instrument tab"),
    "identity_not_identifiable": (18, "{why} — every venue the business buys or sells on, and the member, must be "
                                      "able to tell exactly which item a menu line is: per venue, the id the venue "
                                      "uses and the column that holds it"),
    "identity_mismatch": (18, "the tables were not built with the instrument's grouping rule — {detail}"),
    "identity_unstable": (18, "{n} of {of} lines of the current menu ({share}) are lines the history never had — "
                              "over {floor}: P34 has no outcome for a line it never saw (is the grouping rule the "
                              "same on the task menu as on the historical menus?)"),
    "recommended_18": (18, "Highly recommended item 18 ({title}) {how} — a warning only: this business started "
                           "before line items were recorded, so the item cannot hold it"),
    "column_shift": (8, "{column}: PSI {psi} between today's menu and the history P34 learns from ({learned}) — "
                        "median {today} today against {median} there. Compare the sources, units and decision "
                        "cutoffs{how}"),
    "column_shift_market": (8, "{column}: PSI {psi} between today's menu and the history P34 learns from "
                               "({learned}) — median {today} today against {median} there. Check both sources, units "
                               "and time cutoffs. A declared function cannot establish the cause. Found {function}"),
    "column_unlearned": (8, "{what} filled on today's menu {verb} blank in at least {share} of the history P34 learns "
                            "from ({learned}) — P34 cannot learn from {it}: {names}"),
    "reference_unreviewed": (7, "the price-and-label groups are not reviewed — {detail}"),
    "column_shift_unmeasured": (8, "the app could not compare today's menu with the history P34 learns from, column "
                                   "by column ({why}) — the columns are not checked this time"),
}
IDENTITY_OLDER_WARNS = ("identity_not_recorded", "identity_not_identifiable")
IDENTITY_OLDER_TEXT = ("the instrument does not say how units are grouped into lines or how bundling is handled — a "
                       "note only, for a business from before line items: nothing to record in this run (keep "
                       "building the tables as they are built now); the member is asked, or sets it on the "
                       "Instrument tab")
IDENTITY_WHY = {
    "no": "the instrument says the items are not identifiable on its venues{note}",
}
FOUND_HOW = {"FAIL": "fails", "UNVERIFIED": "is not verified yet"}
_FOUND_RES = {code: re.compile("".join(re.escape(lit) + (".*?" if field is not None else "")
                                       for lit, field, _, _ in string.Formatter().parse(text)), re.S)
              for code, (_, text) in FOUND.items()}


def _found(code: str, **fields: Any) -> dict:
    """One problem or warning: {item, code, text}."""
    item, text = FOUND[code]
    return {"item": item, "code": code, "text": text.format(**fields)}


def code_of(p: dict) -> str:
    c = p.get("code") if isinstance(p, dict) else None
    if isinstance(c, str) and c:
        return c
    item = _int((p or {}).get("item")) if isinstance(p, dict) else None
    text = str((p or {}).get("text") or "") if isinstance(p, dict) else ""
    for code, rx in _FOUND_RES.items():
        if FOUND[code][0] == item and rx.fullmatch(text):
            return code
    return f"item{item}"


def codes(found: list | None) -> set[str]:
    """The codes of a check's problems (or warnings) — what an acceptance of it covers."""
    return {code_of(p) + (f":{p['column']}" if isinstance(p.get("column"), str) and p["column"] else "")
            for p in found or [] if isinstance(p, dict)}


RETIRED = ("all_labelled", "audit_labelled_share", "audit_bunched")
RETIRED_WORDS = "P34 needs the unobserved side too"


def _retired(w: Any) -> bool:
    """A stored warning of a code the app no longer raises (RETIRED)."""
    return isinstance(w, dict) and (w.get("code") in RETIRED or RETIRED_WORDS in str(w.get("text") or ""))


def _measured(bid: str) -> dict:
    return db.jload((db.q1("SELECT measured FROM data_status WHERE business_id=?", (bid,)) or {}).get("measured"),
                    {}) or {}


def _profile_current(t: dict | None, folder: str | pathlib.Path) -> bool:
    from . import profile_child
    if not t:
        return False
    try:
        sig = profile_child.file_sigs(folder)
        if json.loads(json.dumps(t.get("sig"))) != json.loads(json.dumps(sig)):
            return False
    except Exception:
        return False
    return sig[1] is None or int(t.get("v") or 1) >= profile_child.VERSION


def _label_deals(b: dict) -> dict | None:
    from . import labels, profile
    t = profile.totals(b["id"])
    g = (t or {}).get("groups")
    if not isinstance(g, dict) or not labels.profile_current(b, t):
        return None
    deals = sum(int(v or 0) for v in g.values())
    if deals <= 0:
        return None
    none = int(g.get("none") or 0)
    return {"deals": deals, "labelled": deals - none, "none": none}


def _menu_deals(bid: str, folder: str | pathlib.Path | None = None, count: dict | None = None) -> dict | None:
    from . import profile, profile_child
    if count:
        t = {"menus": count["total"], "at": count["at"]}
        cur = folder is None or count.get("sig") == profile_child.file_sigs(folder)
        ks = [int(k) for _T, k in sorted(reversed(count["deals"]), key=lambda d: (d[0] is None, -(d[0] or 0)))]
    else:
        t = profile.totals(bid)
        if not t:
            return None
        cur = _profile_current(t, folder) if folder is not None else True
        rs = db.q("SELECT keys FROM history_profile WHERE business_id=? AND keys IS NOT NULL "
                  "ORDER BY T DESC, rowid DESC", (bid,))
        ks = [int(r["keys"]) for r in rs]
    if not ks:
        return {"menus": 0, "at": t.get("at"), "current": cur}
    total = int(t.get("menus") or len(ks))
    rk = ks[:RECENT_MENUS]
    return {"menus": len(ks), "total": max(total, len(ks)), "min": min(ks), "median": int(statistics.median(ks)),
            "max": max(ks), "under": sum(1 for k in ks if k < MIN_CHOICES), "fewest": min(ks),
            "capped": len(ks) >= profile_child.MENUS_KEPT and total > len(ks), "recent": len(rk),
            "recent_median": int(statistics.median(rk)), "at": t.get("at"), "current": cur}


def _near_floor(deals: Any, md: dict | None, pst: str | None) -> dict | None:
    if not isinstance(deals, int) or not NEAR_CHOICES <= deals < MIN_CHOICES or not md or pst == "failed":
        return None
    if md.get("current") is not True or not md.get("recent") or md.get("recent_median") is None:
        return None
    return md if int(md["recent_median"]) >= MIN_CHOICES else None


_RAM_ADVICE = re.compile(r"(?:;\s*make it lighter|\s*Make it fit in \$HCB_RAM_MB \(smaller chunks\)"
                         r"(?:, or try again later)?\.?)\s*$")


def _profile_error(bid: str) -> str:
    """Why the business's last profile pass did not count its files, for the robot ('': it did, or none ran)."""
    e = str((db.q1("SELECT error FROM data_profile WHERE business_id=?", (bid,)) or {}).get("error") or "")
    return _RAM_ADVICE.sub("", e)[:300]


def _profile_wait(b: dict) -> dict:
    from . import p34, profile
    bid, folder = b["id"], b.get("folder") or ""
    try:
        if not p34.table_path(folder, "menus") or not profile.enabled():
            return {"state": "off"}
    except Exception:
        return {"state": "off"}
    deadline = time.monotonic() + PROFILE_WAIT_S
    started = urged = False
    while True:
        ran = started and bid not in profile._active
        if _profile_current(profile.totals(bid), folder):
            return {"state": "current"}
        count = profile.counted(bid, folder)
        if count:
            return {"state": "counted", "count": count, "why": _profile_error(bid)}
        if not urged:
            profile.awaited(bid, max(0.0, deadline - time.monotonic()) + 60)
            urged = True
        if ran:
            why = _profile_error(bid)
            if why:
                return {"state": "pending" if profile.did_not_run(why, bid) else "failed", "why": why}
            started = False
        if not started and bid not in profile._active:
            started = profile.start_now(bid, folder)
        if time.monotonic() >= deadline:
            return {"state": "pending"}
        time.sleep(POLL_S)


def _fingerprint(b: dict, measured: dict | None = None) -> str | None:
    from . import datastream
    try:
        info = datastream.tables(b["folder"], measured if measured is not None else _measured(b["id"]))
    except Exception:
        return None
    return datastream.fingerprint(info) if info is not None else None


def _fresh(b: dict, meas: dict) -> bool:
    from . import p34
    files = meas.get("files") or {}
    for n in ("menus", "current_menu", "sales"):
        path = p34.table_path(b.get("folder") or "", n)
        if not path:
            if n in files:
                return False
            continue
        try:
            mt = path.stat().st_mtime
        except OSError:
            continue
        f = files.get(n)
        if not f or abs(float(f.get("modified") or 0) - mt) > 1e-3:
            return False
    return True


def _measure_now(b: dict) -> tuple[dict, bool]:
    from . import orchestrator
    bid = b["id"]
    meas = _measured(bid)
    if _fresh(b, meas):
        return meas, True
    deadline = time.monotonic() + MEASURE_WAIT_S
    tries = 0
    while True:
        if bid in orchestrator._measuring:
            if time.monotonic() >= deadline:
                break
            time.sleep(POLL_S)
        else:
            if tries >= 2:
                break
            tries += 1
            try:
                orchestrator.measure_business(bid, b["folder"])
            except Exception:
                pass
        meas = _measured(bid)
        if _fresh(b, meas):
            return meas, True
        if time.monotonic() >= deadline:
            break
    return meas, False


def _tables_built(b: dict, meas: dict) -> bool:
    """The pipeline check needs the built tables: historical rows (measured) and a current menu (data/current_menu.*, or T=0 rows measured)."""
    from . import p34
    hist = meas.get("history") or {}
    cur = meas.get("current") or {}
    has_cur = bool(p34.table_path(b.get("folder") or "", "current_menu")) or bool(cur.get("rows"))
    return bool(hist.get("rows")) and has_cur


SALE_CLASSES = ("observed", "calculated", "speculated", "ours", "unstated")


def _exits_now(b: dict, folder: str | pathlib.Path, prof: dict | None = None) -> tuple[dict | None, str]:
    from . import profile
    state = (prof or {}).get("state")
    if state == "failed":
        return None, WORDS["exits_failed"].format(why=_clip((prof or {}).get("why") or "", 200))
    if state == "counted":
        count = prof["count"]
        ex = {**(count.get("exits") or {}), "at": count["at"]}
        if ex.get("error"):
            return None, WORDS["exits_failed"].format(why=_clip(ex["error"], 200))
        return (ex, "") if count.get("exits") else (None, WORDS["exits_pending"])
    if not _profile_current(profile.totals(b["id"]), folder):
        return None, WORDS["exits_pending"] if profile.enabled() else WORDS["exits_off"]
    ex = profile.exits(b["id"])
    if not ex:
        return None, WORDS["exits_pending"]
    if ex.get("error"):
        return None, WORDS["exits_failed"].format(why=_clip(ex["error"], 200))
    return ex, ""


def _exit_judge(b: dict, timing: dict | None, ex: dict) -> dict:
    from . import p34, profile
    policy = p34.policy_of(b)
    out: dict[str, Any] = {"classes": {}, "policy": policy, "sent": 0, "judged": 0, "exact": True,
                           **{f"{p}{side}{h}": 0 for p in ("", "sent_", "kept_") for side in ("early", "late")
                              for h in ("", "_hi")}}
    if p34.blank_of(b):
        out["blank"] = p34.blank_of(b)
    if b.get("label_risk"):
        from . import risk_cut
        risk = risk_cut.norm(b["label_risk"])
        if risk:
            out["risk"] = risk
    for cls in SALE_CLASSES:
        dist = (ex.get("classes") or {}).get(cls)
        if not isinstance(dist, dict) or not dist.get("rows"):
            continue
        early, early_hi = profile.bounds_below(dist, timing["earliest_exit_T"]) if timing else (0, 0)
        late, late_hi = profile.bounds_above(dist, timing["latest_exit_T"]) if timing else (0, 0)
        exact = early == early_hi and late == late_hi
        sent = not (policy == "observed" and cls == "speculated")
        judged = cls in EXIT_JUDGED_CLASSES
        rows = int(dist["rows"])
        out["classes"][cls] = {"rows": rows, "min": dist.get("min"), "median": dist.get("median"),
                               "max": dist.get("max"), "early": early, "early_hi": early_hi, "late": late,
                               "late_hi": late_hi, "exact": exact, "sent": sent, "judged": judged}
        out["exact"] = out["exact"] and exact
        for p in ("",) + (("sent_" if judged else "kept_",) if sent else ()):
            out[f"{p}early"] += early
            out[f"{p}early_hi"] += early_hi
            out[f"{p}late"] += late
            out[f"{p}late_hi"] += late_hi
        if sent:
            out["sent"] += rows
            out["judged"] += rows if judged else 0
    return out


def _count(n: int, exact: bool, hi: int | None = None) -> str:
    if exact or (hi is not None and hi <= n):
        return _n(n)
    if hi is None:
        return WORDS["at_least"].format(n=_n(n))
    return WORDS["count_range"].format(lo=_n(n), hi=_n(hi))


def _rows_share(lo: int, hi: int, of: int) -> str | None:
    from .fit_window import _pct
    a, z = _pct(lo, of), _pct(hi, of)
    return a if a == z else WORDS["share_range"].format(lo=a, hi=z)


def _delay_span(lo: Any, hi: Any, hours: Any = None) -> str:
    if hours:
        return WORDS["delay_span_hours"].format(a=_tn(lo), b=_tn(hi), x=_span(float(lo) * float(hours)),
                                                y=_span(float(hi) * float(hours)))
    return WORDS["delay_span"].format(a=_tn(lo), b=_tn(hi))


def _exit_words(j: dict, side: str, sent: bool, hours: Any = None) -> dict:
    cl = {c: v for c, v in j["classes"].items() if v["sent"] == sent and v.get("judged", True) and v[side]}
    n = sum(v[side] for v in cl.values())
    top = sum(v[f"{side}_hi"] for v in cl.values())
    names = (next(iter(cl)) if len(cl) == 1 else
             ", ".join(f"{_count(v[side], False, v[f'{side}_hi'])} {c}" for c, v in cl.items()))
    whole = all(v[side] == v[f"{side}_hi"] == v["rows"] for v in cl.values())
    lo, hi = min(v["min"] for v in cl.values()), max(v["max"] for v in cl.values())
    if whole:
        delays = _t_words(lo, hours) if lo == hi else _delay_span(lo, hi, hours)
    else:
        delays = (WORDS["delay_early"].format(a=_t_words(lo, hours)) if side == "early" else
                  WORDS["delay_late"].format(b=_t_words(hi, hours)))
    return {"n": _count(n, False, top), "classes": names, "delays": delays, "count": n, "hi": top}


def _exit_found(b: dict, timing: dict | None, ex: dict, j: dict) -> tuple[list[dict], list[dict]]:
    """The app's problems and warnings about the measured Sales exits (FOUND's exit_* codes): (problems, warnings)."""
    from . import fit_window, scheme
    problems: list[dict] = []
    warnings: list[dict] = []
    judged = j.get("judged", j["sent"])
    if timing:
        hours = timing.get("t_unit_hours")
        for side, code, t in (("early", "exit_early", timing["earliest_exit_T"]),
                              ("late", "exit_late", timing["latest_exit_T"])):
            bound = WORDS["bound"].format(t=_t_words(t, hours), evidence=_clip(timing.get("evidence"), 120))
            if j[f"sent_{side}"]:
                w = _exit_words(j, side, True, hours)
                fields = dict(n=w["n"], of=_n(judged), share=_rows_share(w["count"], w["hi"], judged),
                              classes=w["classes"], delays=w["delays"], bound=bound)
                if j.get("blank") or j.get("risk") or w["count"] < EXIT_SHARE * judged <= w["hi"]:
                    f = {"item": 12, "code": f"{code}_minor"}
                    f["text"] = (f"The profile counts {w['n']} of {_n(judged)} {w['classes']} sales "
                                 f"outside the {side} bound ({bound}). The submitted share is uncertain.")
                elif w["count"] >= EXIT_SHARE * judged:
                    f = _found(code, **fields)
                else:
                    f = _found(f"{code}_minor", **fields, floor=f"{EXIT_SHARE:.0%}")
                if j.get("blank"):
                    f["text"] += WORDS["exit_blank"].format(methods=", ".join(j["blank"]))
                if j.get("risk"):
                    from . import risk_cut
                    f["text"] += WORDS["exit_risk"].format(words=risk_cut.words(j["risk"]))
                (problems if f["code"] == code else warnings).append(f)
            if j[side] > j[f"sent_{side}"] + j.get(f"kept_{side}", 0):
                w = _exit_words(j, side, False, hours)
                warnings.append(_found(f"{code}_unsent", n=w["n"], delays=w["delays"], bound=bound))
    for cls, dist in (ex.get("classes") or {}).items():
        mode = dist.get("mode") if isinstance(dist, dict) else None
        rows = int((dist or {}).get("rows") or 0)
        if cls in EXIT_FIXED_CLASSES and rows >= EXIT_FIXED_MIN and mode and int(mode[1]) >= EXIT_FIXED_SHARE * rows:
            warnings.append(_found("exit_fixed", n=_n(mode[1]), of=_n(rows), cls=cls,
                                   share=fit_window._pct(mode[1], rows),
                                   delay=_t_words(mode[0], (timing or {}).get("t_unit_hours"))))
    rows = int(ex.get("rows") or 0)
    parts = [(int(ex.get("unmatched") or 0), "exits_unmatched"), (int(ex.get("ambiguous_rows") or 0),
                                                                   "exits_ambiguous"),
             (int(ex.get("no_T") or 0), "exits_no_t")]
    untimed = sum(n for n, _ in parts)
    if rows and untimed >= EXIT_UNMATCHED_SHARE * rows:
        warnings.append(_found("exit_unmatched", n=_n(untimed), of=_n(rows), share=fit_window._pct(untimed, rows),
                               why=", ".join(WORDS[k].format(n=_n(n)) for n, k in parts if n)))
    early = float(timing["earliest_exit_T"]) if timing else None
    hours = (timing or {}).get("t_unit_hours")
    if early is not None and (early == 0 or (hours and early * float(hours) < EXIT_DAY_HOURS)):
        steps = ((scheme.latest(b["id"]) or {}).get("doc") or {}).get("steps") or []
        step = next((st for st in steps if isinstance(st, dict) and st.get("role") in ("logistics", "custody")), None)
        if step:
            warnings.append(_found("exit_zero_delay", role=step["role"],
                                   party=_clip(step.get("party") or step.get("what") or "", 80),
                                   t=WORDS["delay_one"].format(a=_tn(0)) if early == 0 else _t_words(early, hours),
                                   when=WORDS["zero_delay_at" if early == 0 else "zero_delay_day"]))
    return problems, warnings


def timing_ref(b: dict) -> dict | None:
    """The business's reference timing (TIMING_REF, business meta) — None before a pipeline check declared one."""
    r = (b.get("meta") or {}).get(TIMING_REF)
    if not isinstance(r, dict) or _number(r.get("earliest_exit_T")) is None or _number(r.get("latest_exit_T")) is None:
        return None
    return r


def _scales(a: dict, b: dict) -> tuple[float, float]:
    """What puts timings `a` and `b` on one scale in hours: their hours per T when both say it, else 1 and 1 (the same T)."""
    ha, hb = _number(a.get("t_unit_hours")), _number(b.get("t_unit_hours"))
    return (float(ha), float(hb)) if ha and hb and ha > 0 and hb > 0 else (1.0, 1.0)


def _looser_by(new: dict, ref: dict, fn: float, fr: float) -> dict[str, bool]:
    out = {}
    for side, k, sign in (("early", "earliest_exit_T", -1), ("late", "latest_exit_T", 1)):
        x, r = float(new[k]) * fn, float(ref[k]) * fr
        out[side] = (x - r) * sign > 1e-9 * max(1.0, abs(r))
    return out


def _looser(new: dict, ref: dict) -> dict[str, bool]:
    t = _looser_by(new, ref, 1.0, 1.0)
    fn, fr = _scales(new, ref)
    if fn == fr:
        return t
    h = _looser_by(new, ref, fn, fr)
    return {s: t[s] or h[s] for s in t}


def _same_bounds(a: dict, b: dict) -> bool:
    """Timings `a` and `b` bound the same window: neither loosens the other on a side (_looser, both ways)."""
    return not any(_looser(a, b).values()) and not any(_looser(b, a).values())


def _set_ref(bid: str, timing: dict, cid: Any, now: float) -> None:
    """The business's reference timing becomes `timing` (check `cid`'s)."""
    cur = timing_ref(db.business(bid) or {})
    told = cur.get("told_at") if cur and _same_bounds(timing, cur) else None
    db.merge_meta(bid, **{TIMING_REF: {"earliest_exit_T": timing["earliest_exit_T"],
                                       "latest_exit_T": timing["latest_exit_T"],
                                       "t_unit_hours": timing.get("t_unit_hours"),
                                       "evidence": _clip(timing.get("evidence") or "", 300), "check_id": cid,
                                       "at": now, **({"told_at": told} if told else {})}})


def _keeps_ref(timing: dict | None, ref: dict | None, problems: list | None, accepted: bool) -> bool:
    if not timing:
        return False
    if not ref or not any(_looser(timing, ref).values()):
        return True
    return accepted and "exit_timing_moved" in codes(problems)


def _exit_union(classes: list[dict], limits: dict[str, float]) -> tuple[int, int]:
    """Rows outside the qualifying reference bounds, counted once (at least, at most)."""
    from . import profile
    early, late = limits.get("early"), limits.get("late")
    whole = (early is not None and late is not None
             and early - profile._eps(early) > late + profile._eps(late))
    lo = hi = 0
    for dist in classes:
        rows = int(dist.get("rows") or 0)
        if whole:
            a = z = rows
        else:
            a, z = profile.bounds_below(dist, early) if early is not None else (0, 0)
            c, d = profile.bounds_above(dist, late) if late is not None else (0, 0)
            a, z = a + c, min(rows, z + d)
        lo, hi = lo + a, hi + z
    return lo, hi


def _exit_moved(b: dict, timing: dict | None, ref: dict | None, ex: dict, found: set[str]) -> dict | None:
    if not timing or not ref:
        return None
    fn, fr = _scales(timing, ref)
    rh, nh = ref.get("t_unit_hours"), timing.get("t_unit_hours")
    ev = str(ref.get("evidence") or "")
    readings = [(_looser_by(timing, ref, 1.0, 1.0),
                 {"earliest_exit_T": float(ref["earliest_exit_T"]), "latest_exit_T": float(ref["latest_exit_T"]),
                  "t_unit_hours": rh, "evidence": ev})]
    if fn != fr:
        readings.append((_looser_by(timing, ref, fn, fr),
                         {"earliest_exit_T": float(ref["earliest_exit_T"]) * fr / fn,
                          "latest_exit_T": float(ref["latest_exit_T"]) * fr / fn, "t_unit_hours": nh,
                          "evidence": ev}))
    hit: dict[str, float] = {}
    sent = 0
    for loose, was in readings:
        if not any(loose.values()):
            continue
        j = _exit_judge(b, was, ex)
        sent = j["judged"]
        failed = {p["code"] for p in _exit_found(b, was, ex, j)[0]}
        for s in ("early", "late"):
            if loose[s] and f"exit_{s}" in failed and f"exit_{s}" not in found:
                bound = float(was["earliest_exit_T" if s == "early" else "latest_exit_T"])
                hit[s] = (max if s == "early" else min)(hit.get(s, bound), bound)
    sides = [s for s in ("early", "late") if s in hit]
    if not sides:
        return None
    keys = {"early": "earliest_exit_T", "late": "latest_exit_T"}
    what = WORDS["moved_and"].join(WORDS[f"moved_{s}"].format(old=_t_words(ref[keys[s]], rh),
                                                              new=_t_words(timing[keys[s]], nh)) for s in sides)
    if fn != fr:
        what += WORDS["moved_unit"].format(old=_span(fr), new=_span(fn))
    n, hi = _exit_union([ex["classes"][c] for c, v in j["classes"].items() if v["sent"] and v["judged"]], hit)
    old = dict(lo=_t_words(ref["earliest_exit_T"], rh), hi=_t_words(ref["latest_exit_T"], rh),
               evidence=_clip(ref.get("evidence"), 120))
    count = _count(n, False, hi)
    problem = _found("exit_timing_moved", what=what, n=count, of=_n(sent), share=_rows_share(n, hi, sent),
                     was=(WORDS["moved_timing_check"].format(check=ref["check_id"], **old) if ref.get("check_id")
                          else WORDS["moved_timing"].format(**old)),
                     now=WORDS["moved_timing"].format(lo=_t_words(timing["earliest_exit_T"], nh),
                                                      hi=_t_words(timing["latest_exit_T"], nh),
                                                      evidence=_clip(timing.get("evidence"), 120)))
    return {"problem": problem, "what": what, "n": count, "of": _n(sent)}


def _unit_hours(b: dict) -> tuple[float, float, str] | None:
    p = b.get("params") or {}
    if isinstance(p, str):
        p = db.jload(p, {}) or {}
    text = " ".join(str((p if isinstance(p, dict) else {}).get("t_unit") or "").split())
    m = T_UNIT_RE.fullmatch(text)
    if not m:
        return None
    n = float(m.group(1)) if m.group(1) else 1.0
    if n <= 0:
        return None
    lo, hi = T_UNIT_SPANS[m.group(3).lower()]
    return lo * n, hi * n, text


def _unit_found(b: dict, timing: dict | None) -> list[dict]:
    u = _number((timing or {}).get("t_unit_hours"))
    plain = _unit_hours(b) if u else None
    if not plain:
        return []
    lo, hi, unit = plain
    if lo * (1 - 1e-9) <= u <= hi * (1 + 1e-9):
        return []
    return [_found("timing_unit", said=_span(u), n=_tn(u), unit=_clip(unit, 60),
                   plain=_tn(lo) if lo == hi else WORDS["unit_range"].format(lo=_tn(lo), hi=_tn(hi)))]


def _exit_facts(ex: dict, j: dict) -> dict:
    classes = {c: {"rows": v["rows"], "min": v["min"], "median": v["median"], "max": v["max"], "early": v["early"],
                   "late": v["late"], "approx": not v["exact"], "sent": v["sent"], "judged": v["judged"]}
               for c, v in j["classes"].items()}
    return {"measured": True, "rows": int(ex.get("rows") or 0), "matched": int(ex.get("matched") or 0),
            "unmatched": int(ex.get("unmatched") or 0), "ambiguous_keys": int(ex.get("ambiguous_keys") or 0),
            "ambiguous_rows": int(ex.get("ambiguous_rows") or 0), "no_T": int(ex.get("no_T") or 0),
            "keys_several_t": int(ex.get("keys_several_t") or 0),
            "sales_several_windows": int(ex.get("sales_several_windows") or 0),
            "classes": classes, "policy": j["policy"], "sent": j["sent"], "judged": j["judged"],
            "sent_early": j["sent_early"],
            "sent_early_hi": j["sent_early_hi"], "sent_late": j["sent_late"], "sent_late_hi": j["sent_late_hi"],
            "kept_early": j["kept_early"], "kept_early_hi": j["kept_early_hi"], "kept_late": j["kept_late"],
            "kept_late_hi": j["kept_late_hi"],
            "early": j["early"], "early_hi": j["early_hi"], "late": j["late"], "late_hi": j["late_hi"],
            "approx": not j["exact"], "at": ex.get("at")}


def evaluate(b: dict, check: str, doc: dict, meas: dict | None = None, fresh: bool = True,
             prof: dict | None = None, ref: dict | None = None) -> dict:
    from . import datastream, labels, p34
    bid = b["id"]
    meas = meas if meas is not None else _measured(bid)
    hist = meas.get("history") or {}
    cur = meas.get("current") or {}
    facts: dict[str, Any] = {}
    folder = pathlib.Path(b.get("folder") or ".")
    li_src = b.get("line_item_source") or ""
    facts["line_item"] = {"source": li_src, "at": b.get("line_item_at"), "parts": _parts(b)}
    facts["definition"] = (folder / "market_definition.json").is_file()
    try:
        facts["discovery_bytes"] = (folder / "research" / "discovery.md").stat().st_size
    except OSError:
        facts["discovery_bytes"] = 0
    built = bool(hist.get("rows"))
    if check == "pipeline" or built:
        facts["history_menus"] = hist.get("menus")
        facts["history_rows"] = hist.get("rows")
        facts["current_deals"] = cur.get("keys")
        facts["current_rows"] = cur.get("rows")
        facts["qty_options"] = hist.get("qty_options")
        try:
            facts["menu_deals"] = _menu_deals(bid, folder, (prof or {}).get("count"))
        except Exception:
            facts["menu_deals"] = None
        try:
            cl = labels.classes(b)
            facts["labels"] = {"rows": cl["rows"], "labelled": cl["labelled"], "counts": cl["counts"],
                               "source": cl["source"]}
            dl = _label_deals(b)
            if dl:
                facts["labels"]["deals"] = dl
        except Exception:
            facts["labels"] = None
    lv = (b.get("meta") or {}).get("last_validate") or {}
    if lv:
        facts["validate"] = {"ok": bool(lv.get("ok")), "at": lv.get("at"), "local": bool(lv.get("local")),
                             "errors": len(lv.get("errors") or [])}
    v = datastream.latest_version(bid)
    facts["data_version"] = v["version"] if v else None
    timing = _timing_of(doc) if check == "pipeline" else None
    if timing:
        facts["timing"] = {**timing, "evidence": _clip(timing["evidence"], 300)}
    problems: list[dict] = []
    warnings: list[dict] = []
    if check == "pipeline" and not fresh:
        problems.append(_found("unmeasured"))
    elif check == "pipeline":
        if not hist.get("menus"):
            problems.append(_found("no_history"))
        ck = cur.get("keys")
        md = facts.get("menu_deals")
        pst = (prof or {}).get("state")
        if pst == "counted":
            timed = prof["count"].get("exits") or {}
            warnings.append(_found("counted_short", why=_clip(prof.get("why") or "it waits for memory", 200),
                                   exits=" and timed the Sales exits" if timed and not timed.get("error") else ""))
        if isinstance(ck, int) and ck < MIN_CHOICES:
            near = _near_floor(ck, md, pst)
            if near:
                warnings.append(_found("choices_current_near", deals=_n(ck), floor=MIN_CHOICES, near=NEAR_CHOICES,
                                       recent=_n(near["recent"]), median=_n(near["recent_median"])))
            else:
                problems.append(_found("choices_current", deals=_n(ck), floor=MIN_CHOICES,
                                       target=f"{TARGET_CHOICES:,}"))
        if pst == "failed" or (md and md.get("current") is False and pst not in (None, "off")):
            problems.append(_found("unprofiled", why=_clip((prof or {}).get("why") or "its profile did not finish",
                                                            200)))
        elif md and md.get("menus") and md.get("current") is False:
            warnings.append(_found("profile_older"))
        elif md and md.get("menus"):
            of = f" (of the newest {_n(md['menus'])})" if md.get("capped") else ""
            if md["median"] < MIN_CHOICES:
                problems.append(_found("choices_median", median=_n(md["median"]), of=of, floor=MIN_CHOICES))
            elif md["under"]:
                warnings.append(_found("menus_under", under=_n(md["under"]), menus=_n(md["menus"]), of=of,
                                       floor=MIN_CHOICES, fewest=_n(md["fewest"])))
            if isinstance(ck, int) and ck > 0 and md["median"] * 4 < ck:
                warnings.append(_found("history_quarter", median=_n(md["median"]), deals=_n(ck)))
        elif hist.get("rows"):
            warnings.append(_found("profile_pending"))
        if ck is None and not cur:
            warnings.append(_found("current_pending"))
        if p34.table_path(folder, "sales"):
            ex, why = _exits_now(b, folder, prof)
            if ex is None:
                facts["exits"] = {"measured": False, "why": why}
                warnings.append(_found("exit_unmeasured", why=why))
            else:
                j = _exit_judge(b, timing, ex)
                facts["exits"] = _exit_facts(ex, j)
                more_p, more_w = _exit_found(b, timing, ex, j)
                problems += more_p
                warnings += more_w
                if timing and ref:
                    facts["timing_ref"] = {k: ref.get(k) for k in ("earliest_exit_T", "latest_exit_T",
                                                                   "t_unit_hours", "check_id")}
                    moved = _exit_moved(b, timing, ref, ex, {p["code"] for p in more_p})
                    if moved:
                        problems.append(moved.pop("problem"))
                        facts["timing_moved"] = moved
        warnings += _unit_found(b, timing)
        more_p, more_w, cs = _column_shift_found(b, folder, timing=timing)
        problems += more_p
        warnings += more_w
        if cs is not None:
            facts["column_shift"] = cs
    if check == "pipeline":
        try:
            from . import grouping_check
            rg = meas.get("reference_groups") if isinstance(meas, dict) else None
            rg = rg if isinstance(rg, dict) else grouping_check.reference_check(b, folder)
            if isinstance(rg, dict):
                rf = grouping_check.reference_facts(rg)
                if rf:
                    facts["reference_groups"] = rf
                if rg.get("state") == "fail":
                    problems.append(_found("reference_unreviewed", detail=_clip(rg.get("detail"), 600).rstrip(".")))
        except Exception as e:
            events.emit("error", f"the price-and-label groups could not reach the pipeline check: "
                                 f"{type(e).__name__}: {e}"[:600], business_id=bid)
        from . import outcome_audit, profile
        try:
            au = outcome_audit.facts(_declared(b, timing))
            au_cur = bool(au) and _profile_current(profile.totals(bid), folder)
            facts["audit"] = outcome_audit.check_facts(b, au, current=au_cur)
            if au and au_cur:
                warnings += outcome_audit.check_lines(b, au)
        except Exception as e:
            events.emit("error", f"the outcome audit could not reach the pipeline check: {type(e).__name__}: {e}"[:600],
                        business_id=bid)
        from . import label_issues
        try:
            warnings += label_issues.check_lines(b)
            facts["issues_open"] = label_issues.open_facts(b)
        except Exception:
            pass
    try:
        more_p, more_w, ident = _identity_found(b, check, meas, folder)
        problems += more_p
        warnings += more_w
        if ident:
            facts["identity"] = ident
    except Exception as e:
        events.emit("error", f"the line items could not reach the {check} check: {type(e).__name__}: {e}"[:600],
                    business_id=bid)
    verdicts = _verdicts(doc)
    v2 = verdicts.get(2)
    if v2 in ("FAIL", "UNVERIFIED"):
        warnings.append(_found("recommended_2", title=ITEM[2]["title"], how=FOUND_HOW[v2]))
    for n in LATER_ITEMS:
        vn = verdicts.get(n)
        if vn in ("FAIL", "UNVERIFIED") and level_of(b, n) == LATER_LEVEL:
            warnings.append(_found(f"recommended_{n}", title=ITEM[n]["title"], how=FOUND_HOW[vn]))
    failing = failing_items(check, verdicts, problems, b)
    return {"facts": facts, "problems": problems, "warnings": warnings, "failing": failing,
            "result": "fail" if failing else "pass"}


def _share_words(x: float) -> str:
    return f"{x:.0%}" if x >= 0.1 or x == 0 else f"{x:.1%}"


def _identity_found(b: dict, check: str, meas: dict | None, folder: pathlib.Path) -> tuple[list, list, dict | None]:
    try:
        from . import instrument, line_items
        if not line_items.enabled():
            return [], [], None
        get = instrument.line_items_of
    except Exception:
        return [], [], None
    req = lines_required(b)
    problems: list[dict] = []
    warnings: list[dict] = []

    def add(code: str, problem: bool, **fields: Any) -> None:
        (problems if problem else warnings).append(_found(code, **fields))

    cur = get(b)
    if not cur or not cur.get("section"):
        if req:
            add("identity_not_recorded", True)
        else:
            warnings.append({"item": FOUND["identity_not_recorded"][0], "code": "identity_not_recorded",
                             "text": IDENTITY_OLDER_TEXT})
        return problems, warnings, {"recorded": False, "required": req}
    hard = req
    try:
        from . import grouping_check
        hard = req or bool(grouping_check.enforced(b, folder))
    except Exception:
        hard = req
    sec = cur["section"]
    fact: dict[str, Any] = {"recorded": True, "required": req, "summary": line_items.summary(sec),
                            "rule": cur.get("fingerprint") or "", "identifiable": sec.get("identifiable") or "",
                            "status": (cur.get("report") or {}).get("status") or ""}
    if sec.get("identifiable") == "no":
        note = _clip(sec.get("identifiable_note"), 200)
        add("identity_not_identifiable", hard, why=IDENTITY_WHY["no"].format(note=f" ({note})" if note else ""))
    if check != "pipeline":
        return problems, warnings, fact
    man = None
    try:
        man = line_items.read_manifest(folder)
    except Exception:
        man = None
    tables = (man or {}).get("tables") if isinstance(man, dict) else None
    tables = tables if isinstance(tables, dict) else {}
    g = (meas or {}).get("grouping") if isinstance(meas, dict) else None
    if not isinstance(g, dict):
        try:
            from . import grouping_check
            g = grouping_check.check(b, folder)
        except Exception:
            g = None
    if isinstance(g, dict):
        fact["intake"] = {"state": g.get("state") or "", "code": g.get("code") or ""}
        if g.get("state") == "fail":
            add("identity_mismatch", True, detail=_clip(g.get("detail") or g.get("code") or "the intake check fails",
                                                        500).rstrip("."))
    cm = tables.get("current_menu") if isinstance(tables.get("current_menu"), dict) else None
    top = _number(line_items.cal("new_line_share_max"))
    if cm and top is not None:
        new, of = _number(cm.get("new_lines")), _number(cm.get("lines"))
        if new is not None and of and of > 0:
            fact["new_lines"] = {"n": int(new), "of": int(of)}
            if new / of > top:
                add("identity_unstable", False, n=_n(int(new)), of=_n(int(of)), share=_share_words(new / of),
                    floor=_share_words(top))
    return problems, warnings, fact



COLUMN_SKEW = {"ref": "learned", "ratio": "1"}
_DEF_SPEC = re.compile(r"^\s*(?P<path>[^:\s][^:]*?)\s*:\s*(?P<name>[A-Za-z_][A-Za-z0-9_]*(?:\.[A-Za-z_][A-Za-z0-9_]*)*)"
                       r"\s*$")


def _declared(b: dict, timing: dict | None) -> dict:
    if not timing or timing_ref(b):
        return b
    return {**b, "meta": {**(b.get("meta") or {}),
                          TIMING_REF: {k: timing.get(k) for k in (*TIMING_BOUNDS, "evidence")}}}


def column_shift_mode() -> str:
    """Report shifts as warnings unless the comparison is switched off."""
    v = os.environ.get(COLUMN_SHIFT_ENV, "").strip().lower()
    return v if v in COLUMN_SHIFT_MODES else COLUMN_SHIFT_MODES[0]


def _column_ask(b: dict, wait_s: float = 0.0, timing: dict | None = None) -> dict:
    try:
        from . import analyst
        return analyst.answer(_declared(b, timing), "skew", dict(COLUMN_SKEW), wait_s=wait_s)
    except Exception as e:
        return {"state": "error", "why": f"{type(e).__name__}: {e}"[:300]}


def column_defs(folder: str | pathlib.Path) -> tuple[dict[str, str], str]:
    doc, err = column_notes.read(folder)
    if err:
        return {}, err
    out: dict[str, str] = {}
    for k, v in doc.items():
        fn = v if isinstance(v, str) else (v.get("function") if isinstance(v, dict) else None)
        if isinstance(fn, str) and fn.strip():
            out[k] = fn.strip()[:300]
    return out, ""


def def_missing(folder: str | pathlib.Path, spec: str) -> str | None:
    m = _DEF_SPEC.match(spec or "")
    if not m:
        return f"“{_clip(spec, 80)}” is not “<file>:<function>”"
    rel = m["path"]
    try:
        root = pathlib.Path(folder).resolve()
        path = (root / rel).resolve()
        path.relative_to(root)
    except (OSError, ValueError, RuntimeError):
        return f"{rel} is not a file of the business folder"
    try:
        if not path.is_file():
            return f"the business folder has no file {rel}"
        with open(path, "rb") as fh:
            text = fh.read(COLUMN_SOURCE_MAX).decode("utf-8", errors="replace")
    except OSError:
        return f"{rel} cannot be read"
    for part in m["name"].split("."):
        p = re.escape(part)
        if not re.search(rf"(?m)^[ \t]*(?:async[ \t]+def|def|class|function|func|fn)[ \t]+{p}\b"
                         rf"|^(?:export[ \t]+)?(?:const[ \t]+|let[ \t]+|var[ \t]+)?{p}[ \t]*(?::[^=\n]*)?=(?!=)", text):
            return f"{rel} has no def or class {part}"
    return None


def _num_words(v: Any) -> str:
    if not isinstance(v, (int, float)) or isinstance(v, bool) or not math.isfinite(v):
        return "—"
    a = abs(float(v))
    if a >= 1000:
        return f"{v:,.0f}"
    if a >= 1:
        return f"{v:,.2f}".rstrip("0").rstrip(".")
    return f"{v:.3g}"


def _psi_words(e: dict) -> str:
    if e.get("psi") is None:
        return "n/a (one value in that history, another today)"
    return f"{float(e['psi']):.2f}"


def _learned_words(lf: dict) -> str:
    settled = bool(lf.get("horizon")) and not lf.get("unsettled_learned")
    n = lf.get("menus")
    return (f"{_n(n)} {'settled ' if settled else ''}{'menu' if n == 1 else 'menus'}, "
            f"{_n(lf.get('rows'))} {'row' if lf.get('rows') == 1 else 'rows'}")


def _judged(e: dict) -> bool:
    return e.get("name") in (*COLUMN_PRICES, COLUMN_RATIO) or e.get("role") == "feature"


def _column_shift_found(b: dict, folder: pathlib.Path, got: dict | None = None, wait_s: float | None = None,
                        timing: dict | None = None) -> tuple[list, list, dict | None]:
    try:
        from . import p34
        if not p34.table_path(folder, "menus"):
            return [], [], None
        mode = column_shift_mode()
        if mode == "off":
            return [], [], {"measured": False, "why": WORDS["column_off"].format(env=COLUMN_SHIFT_ENV), "mode": mode}
        if got is None:
            cur = (db.business(b["id"]) if b.get("id") else None) or b
            got = _column_ask(cur, COLUMN_SHIFT_WAIT_S if wait_s is None else wait_s, timing)
        if got.get("state") != "ready":
            why = (got.get("why") or WORDS["column_error"]) if got.get("state") == "error" else \
                WORDS["column_pending"].format(s=int(COLUMN_SHIFT_WAIT_S if wait_s is None else wait_s))
            return [], [_found("column_shift_unmeasured", why=_clip(why, 300).rstrip("."))], \
                {"measured": False, "why": _clip(why, 300)}
        return _column_judge(folder, got.get("fields") or {})
    except Exception as e:
        why = f"{type(e).__name__}: {e}"
        events.emit("error", f"the column comparison could not reach the pipeline check: {why}"[:600],
                    business_id=b.get("id"))
        return [], [_found("column_shift_unmeasured", why=_clip(why, 300))], {"measured": False, "why": _clip(why, 300)}


def _column_judge(folder: pathlib.Path, d: dict) -> tuple[list, list, dict]:
    """Describe the shift regardless of whether a shared function was declared."""
    lf = dict(d.get("learned") or {})
    lf["rows"] = int(d.get("history_rows") or 0)
    base = {"ref": d.get("ref"), "rows": lf["rows"], "task_rows": int(d.get("task_rows") or 0),
            **{k: lf.get(k) for k in ("menus", "menus_sent", "menus_unsettled", "horizon", "unsettled_learned")}}
    if d.get("ref") != "learned":
        return [], [], {"measured": False, "why": WORDS["column_ref"], **base}
    if not lf["rows"]:
        return [], [], {"measured": False, "why": WORDS["column_none_settled"], **base}
    if not base["task_rows"]:
        return [], [], {"measured": False, "why": WORDS["column_no_task"], **base}
    learned = _learned_words(lf)
    defs, defs_err = column_defs(folder)
    found: dict[str, str | None] = {}

    def missing(col: str) -> str | None:
        if col not in found:
            found[col] = def_missing(folder, defs[col]) if col in defs else WORDS["column_def_none"]
        return found[col]

    unnamed_shifts: list[dict] = []
    warnings: list[dict] = []
    shifted: list[dict] = []
    unlearned: list[str] = []
    rows = [e for e in d.get("columns") or [] if isinstance(e, dict) and _judged(e)]
    for e in rows:
        col = str(e["name"])
        psi = e.get("psi")
        moved = (isinstance(psi, (int, float)) and psi >= COLUMN_SHIFT_PSI) or e.get("const_shift") is True
        tn = e.get("task_null_share")
        filled = not e.get("missing_on_task") and isinstance(tn, (int, float)) and 1 - tn >= COLUMN_FILLED_MIN
        hn = e.get("hist_null_share")
        blank = e.get("missing_on_history") is True or (isinstance(hn, (int, float)) and hn >= COLUMN_UNLEARNED_BLANK)
        if filled and blank:
            unlearned.append(col)
            continue
        if not moved:
            continue
        if col == COLUMN_RATIO and col not in defs and all(c in defs for c in COLUMN_PRICES):
            why = next((w for w in (missing(c) for c in COLUMN_PRICES) if w), None)
            fn = " and ".join(defs[c] for c in COLUMN_PRICES)
        else:
            why = missing(col)
            fn = defs.get(col)
        fields = {"column": col, "psi": _psi_words(e), "learned": learned, "today": _num_words(e.get("task_p50")),
                  "median": _num_words(e.get("hist_p50"))}
        shifted.append({"column": col, "psi": psi, "smd": e.get("smd"), "const": e.get("const_shift") is True,
                        "learned_p50": e.get("hist_p50"), "today_p50": e.get("task_p50"),
                        **({"function": fn} if fn else {}), "declared_function_found": why is None, "market": None})
        if why is None:
            warnings.append(_found("column_shift_market", function=fn, **fields))
            continue
        how = WORDS["column_how_ratio" if col == COLUMN_RATIO else "column_how"].format(file=COLUMN_DEFS, column=col)
        if fn:
            how = WORDS["column_how_named"].format(file=COLUMN_DEFS, function=fn, why=why)
        elif defs_err:
            how = WORDS["column_how_broken"].format(why=defs_err)
        p = _found("column_shift", how=how, **fields)
        p["column"] = col
        unnamed_shifts.append(p)
    if unlearned:
        n = len(unlearned)
        names = ", ".join(unlearned[:COLUMN_LISTED]) + (f" and {n - COLUMN_LISTED} more" if n > COLUMN_LISTED else "")
        warnings.append(_found("column_unlearned", what=f"{n} column" + ("" if n == 1 else "s"),
                               verb="is" if n == 1 else "are", share=_share_words(COLUMN_UNLEARNED_BLANK),
                               learned=learned, it="it" if n == 1 else "them", names=names))
    big = max((e for e in rows if isinstance(e.get("psi"), (int, float))), key=lambda e: e["psi"], default=None)
    facts = {"measured": True, **base, "compared": len(rows), "floor": COLUMN_SHIFT_PSI,
             "shifted": sorted(shifted, key=lambda s: -(s["psi"] if isinstance(s["psi"], (int, float)) else 1e9)),
             "unlearned": unlearned[:200],
             "largest": {"column": big["name"], "psi": big["psi"]} if big else None,
             "sampled": bool(d.get("sampled")), **({"defs_error": defs_err} if defs_err else {})}
    unnamed_shifts.sort(key=lambda p: next((i for i, s in enumerate(facts["shifted"]) if s["column"] == p["column"]), 0))
    facts["mode"] = "warning"
    return [], unnamed_shifts + warnings, facts



def _row(r: dict | None) -> dict | None:
    if not r:
        return None
    out = dict(r)
    for k, default in (("items", []), ("summary", {}), ("conclusions", {}), ("facts", {}), ("problems", []),
                       ("warnings", []), ("failing", [])):
        out[k] = db.jload(r.get(k), default)
        if out[k] is None:
            out[k] = default
    if isinstance(out["warnings"], list):
        out["warnings"] = [w for w in out["warnings"] if not _retired(w)]
    lb = db.jload(r.get("labelling_basis"), None)
    out["labelling_basis"] = lb if isinstance(lb, dict) else None
    tm = db.jload(r.get("timing"), None)
    out["timing"] = tm if isinstance(tm, dict) else None
    return out


def latest(bid: str, check: str) -> dict | None:
    """The newest check of this kind: the row with items, summary, conclusions, facts, problems, warnings and failing parsed — or None."""
    return _row(db.q1('SELECT * FROM applicability_checks WHERE business_id=? AND "check"=? ORDER BY id DESC LIMIT 1',
                      (bid, check)))


def get(cid: Any) -> dict | None:
    try:
        cid = int(cid)
    except (TypeError, ValueError):
        return None
    return _row(db.q1("SELECT * FROM applicability_checks WHERE id=?", (cid,)))


def assessed(bid: str) -> bool:
    """Any check recorded for this business."""
    return bool(db.q1("SELECT 1 FROM applicability_checks WHERE business_id=? LIMIT 1", (bid,)))


def past_setup(b: dict) -> bool:
    from . import menus
    if b.get("stage") in ("fit", "execute", "monitor") or menus.operating(b):
        return True
    meta = b.get("meta") or {}
    if any(isinstance(s, dict) and s.get("to") == "fit" for s in meta.get("stage_history") or []):
        return True
    return bool(db.q1("SELECT 1 FROM fits WHERE business_id=? LIMIT 1", (b["id"],)))


def legacy(b: dict) -> bool:
    return not assessed(b["id"]) and past_setup(b)


def store(b: dict, check: str, doc: dict, ev: dict, *, run_id: str | None = None, now: float | None = None,
          fingerprint: str | None = None, labelling: dict | None = None, timing: dict | None = None) -> int:
    """Insert a validated, evaluated check (the newest CHECKS_KEPT per business and kind are kept)."""
    now = now or time.time()
    bid = b["id"]
    row = {"business_id": bid, '"check"': check, "at": now, "run_id": run_id, "stage": b.get("stage") or "",
           "items": db.jdump(sorted(({"n": int(it["n"]), "verdict": it["verdict"], "evidence": _text(it["evidence"]),
                                      **({"remedy": _text(it.get("remedy"))} if _text(it.get("remedy")) else {})}
                                     for it in doc["items"]), key=lambda x: x["n"])),
           "summary": db.jdump({k: _text(doc["summary"].get(k)) for k, _ in SUMMARY_FIELDS}),
           "conclusions": db.jdump({"applicable": bool(doc["conclusions"].get("applicable")),
                                    "api_acceptance": _text(doc["conclusions"].get("api_acceptance")),
                                    "profitability": _text(doc["conclusions"].get("profitability"))}),
           "facts": db.jdump(ev["facts"]), "problems": db.jdump(ev["problems"]), "warnings": db.jdump(ev["warnings"]),
           "result": ev["result"], "failing": db.jdump(ev["failing"]), "fingerprint": fingerprint,
           "labelling": labelling_basis.fp(labelling) if labelling else None,
           "labelling_basis": db.jdump(labelling) if labelling else None,
           "timing": db.jdump(timing) if timing else None,
           "line_item_at": b.get("line_item_at")}
    cols = ",".join(row)
    cid = db.x(f"INSERT INTO applicability_checks ({cols}) VALUES ({','.join('?' * len(row))})", list(row.values()))
    old = db.q('SELECT id FROM applicability_checks WHERE business_id=? AND "check"=? ORDER BY id DESC LIMIT -1 '
               "OFFSET ?", (bid, check, CHECKS_KEPT))
    if old:
        db.x(f"DELETE FROM applicability_checks WHERE id IN ({','.join('?' * len(old))})", [r["id"] for r in old])
    return cid


def _headline(check: str, result: str, failing: list[int]) -> str:
    title = CHECK_TITLES[check]
    if result == "pass":
        return f"{title} recorded: PASSES"
    return f"{title} recorded: FAILS {_item_word(failing)} {_items_words(failing)}"


def _is_assess_run(run_id: str | None) -> bool:
    return bool(run_id) and (db.q1("SELECT title FROM runs WHERE id=?", (run_id,)) or {}).get("title") == RUN_TITLE


ASK_FAIL = ("Only when the member must decide (the business description, the line item, the business type, the "
            "market): `hcb ask \"…\" --applicability --option …`")
NEVER_GAME = WORDS["never_game"]


ESTIMATES_NOTE = (" Items 1 and 11 pass on documented estimates: a figure the account has not shown yet (a fee band, "
                  "funding, settlement rounding) is estimated and its basis stated — never a FAIL, never a reason to "
                  "hold the fit for evidence only a trade can produce; execution verifies it.")


def _next(b: dict, check: str, result: str, *, assess: bool = False, carried: dict | None = None,
          failing: list[int] | None = None) -> str:
    from . import menus
    setup = not past_setup(b)
    if carried:
        failing = carried.get("failing") or []
        return (f"The member accepted check #{carried['id']}, which failed {_item_word(failing)} "
                f"{_items_words(failing, titles=False)} too — their “Go ahead anyway” stands for this one: go on "
                + ("and end the run with `hcb done --summary \"…\"`." if assess else
                   "with this stage's work and end with `hcb done --summary \"…\"`.")
                + " Never ask them the same again.")
    if result == "pass":
        if check == "design":
            if assess:
                return ("Go on: when the P34 tables are built and `hcb p34 validate` passes, the pipeline check too "
                        "(`--check pipeline`); then end the run with `hcb done --summary \"…\"`.")
            if setup:
                return ("Go on — data collection follows (Collect data). The pipeline check comes at First menu, after "
                        "`hcb p34 validate` passes and before the first P34 fit.")
            return ("Go on with this stage's work. The pipeline check (`--check pipeline`, after `hcb p34 validate` "
                    "passes) covers the built tables.")
        if assess:
            return "Go on: end the run with `hcb done --summary \"…\"` — this run assesses only (no `hcb menu ready`)."
        if setup:
            return ("Go on: `hcb menu ready …`, then `hcb done --summary \"…\"` — the senior review and the first P34 "
                    "fit follow.")
        if menus.current(b["id"]):
            return "Go on with this menu: `hcb menu ready …`, then `hcb done --summary \"…\"`."
        return "Go on, and end with `hcb done --summary \"…\"`."
    est = ESTIMATES_NOTE if any(i in (1, 11) for i in (failing or [])) else ""
    if ask_holds(b) == "nothing":
        return ("Each failing item's remedy says what would fix it" + (" — this run assesses only: change nothing "
                                                                         "here" if assess else "")
                + f". {ASK_FAIL} (it holds nothing now: go on), then end with `hcb done --summary \"…\"`. "
                + NEVER_GAME + est)
    return ("Reconsider and fix what fails — each item's remedy — then record the check again. " + ASK_FAIL
            + ", then `hcb blocked --reason need_user --explain \"…\"`. " + NEVER_GAME + est)


def _parts(b: dict) -> list[str]:
    """Fingerprints of the decision line item: [without its Price and cost, all of it]; [] when it has no such part."""
    text = str(b.get("line_item") or "")
    rest = re.sub(r"(?ms)^\*\*Price and cost:\*\*.*?(?=^\*\*|\Z)", "", text)
    return [hashlib.sha256(" ".join(t.split()).encode()).hexdigest()[:16] for t in (rest, text)] if rest != text and rest.strip() else []


COST_ITEMS = {1, 11}


def _only_cost(b: dict, prev: dict, ev: dict) -> bool:
    was = ((prev.get("facts") or {}).get("line_item") or {}).get("parts") if isinstance(prev.get("facts"), dict) else None
    now = _parts(b)
    return bool(prev.get("check") == "design" and was and now and was[0] == now[0] and was[1] != now[1] and
                not COST_ITEMS & set(ev["failing"]))


def _carry(b: dict, prev: dict | None, ev: dict) -> dict | None:
    if ev["result"] != "fail" or not prev or not prev.get("accepted_at") or prev.get("result") == "pass":
        return None
    if not set(ev["failing"]) <= set(prev.get("failing") or []):
        return None
    if not codes(ev["problems"]) <= codes(prev.get("problems")):
        return None
    if {"exit_timing_moved", "reference_unreviewed"} & codes(ev["problems"]):
        return None
    b = db.business(b["id"]) or b
    st = stale_reason(b, prev)
    return prev if not st or st["kind"] == "timing" or st["kind"] == "line_item" and _only_cost(b, prev, ev) else None


def record(b: dict, check: Any, doc: Any, *, run_id: str | None = None, now: float | None = None,
           profile_failed: str | None = None) -> dict:
    now = now or time.time()
    errs = validate(doc, check)
    chk = check if check in CHECKS else (doc.get("check") if isinstance(doc, dict) else None)
    tables = ("the pipeline check needs the built tables (historical menus in data/menus.* and the current "
              "menu): record the design check now (`--check design`), the pipeline check at First menu after "
              "`hcb p34 validate` passes")
    meas, fresh, prof = _measured(b["id"]), True, None
    if chk == "pipeline":
        if errs:
            if _fresh(b, meas) and not _tables_built(b, meas):
                errs.append(tables)
            raise Invalid(errs)
        meas, fresh = _measure_now(b)
        if not fresh:
            raise Invalid([WORDS["measuring"]])
        if not _tables_built(b, meas):
            raise Invalid([tables])
        if column_shift_mode() != "off":
            _column_ask(db.business(b["id"]) or b, timing=_timing_of(doc))
        prof = {"state": "failed", "why": str(profile_failed)[:300]} if profile_failed else _profile_wait(b)
        if prof["state"] == "pending":
            waits = waits_words(b)
            raise Pending([WORDS["profiling"].format(waits=waits)], waits=waits, measured=meas)
    if errs:
        raise Invalid(errs)
    ref = timing_ref(db.business(b["id"]) or b) if chk == "pipeline" else None
    verdicts = _verdicts(doc)
    lacking = [n for n in LATER_ITEMS if n not in verdicts and level_of(b, n) == "must"]
    if lacking:
        raise Invalid([f"items: item {n} ({ITEM[n]['title']}) is missing — this business's instrument must say how "
                       "its units are grouped into lines (research/INSTRUMENT.md, ## Line items; `hcb instrument "
                       f"lines`), so its check needs item {n}: `hcb applicability schema` shows it" for n in lacking])
    ev = evaluate(b, chk, doc, meas, fresh, prof, ref=ref)
    if doc["conclusions"].get("applicable") is True:
        lacks = sorted(set(ev["failing"]) | set(_all_pass(verdicts, b)))
        if lacks:
            one = len(lacks) == 1
            found = "; ".join(f"item {p['item']}: {p['text']}" for p in ev["problems"])
            raise Invalid([f"conclusions.applicable is true, but {_item_word(lacks)} {_items_words(lacks)} "
                           + (("fails" if one else "fail") + " this check" if ev["failing"] else
                              ("is" if one else "are") + " not verified yet")
                           + " — declare applicability only when every applicable requirement passes (an untested "
                             "later stage remains unverified: say false)"
                           + (WORDS["applicable_found"].format(found=found.rstrip(".")) if found else "")])
    prev = latest(b["id"], chk)
    carried = _carry(b, prev, ev)
    fp = _fingerprint(b, meas)
    lab = labelling_basis.basis(b) if chk == "pipeline" else None
    tm = _timing_of(doc) if chk == "pipeline" else None
    cid = store(b, chk, doc, ev, run_id=run_id, now=now, fingerprint=fp, labelling=lab, timing=tm)
    if chk == "pipeline":
        db.x("DELETE FROM applicability_kept WHERE business_id=? AND at<=?", (b["id"], now))
    if carried:
        db.x("UPDATE applicability_checks SET accepted_at=?, accepted_by=?, accepted_via=? WHERE id=?",
             (carried["accepted_at"], carried.get("accepted_by"), f"carried:{carried['id']}", cid))
        events.emit("supervisor", f"the {chk} check was recorded again failing {_item_word(ev['failing'])} "
                                  f"{_items_words(ev['failing'], titles=False)} — the member's “Go ahead anyway” on "
                                  f"check #{carried['id']} stands for it", business_id=b["id"], run_id=run_id)
    uncovered = bool(prev and prev.get("accepted_at") and prev.get("result") != "pass")
    told = False
    if _keeps_ref(tm, ref, ev["problems"], bool(carried)):
        _set_ref(b["id"], tm, cid, now)
    elif ref and not carried and not ref.get("told_at") and "exit_timing_moved" in codes(ev["problems"]):
        moved = ev["facts"].get("timing_moved") or {}
        if moved:
            db.merge_meta(b["id"], **{TIMING_REF: {**ref, "told_at": now}})
            was = set(prev.get("failing") or []) if prev and prev.get("result") == "fail" else set()
            others = [n for n in ev["failing"] if n != 12 and n not in was]
            also = (WORDS["moved_also"].format(items=f"{_item_word(others)} {_items_words(others, titles=False)}")
                    if others else "")
            db.notify(b["id"], "warn", WORDS["moved_notice"].format(name=b.get("name") or b["id"], **moved)
                      + also + (WORDS["moved_uncovered"] if uncovered else ""))
            told = True
    try:
        write_file(db.business(b["id"]) or b)
    except Exception as e:
        events.emit("error", f"research/APPLICABILITY.md could not be written: {e}", business_id=b["id"])
    name = b.get("name") or b["id"]
    if ev["result"] == "fail" and not carried and not told:
        items = f"{_item_word(ev['failing'])} {_items_words(ev['failing'], titles=False)}"
        if uncovered:
            db.notify(b["id"], "warn", f"“{name}”: the P34 applicability {chk} check was recorded again and fails "
                                       f"{items} — the “Go ahead anyway” you gave the earlier one does not cover it; "
                                       "the robot reconsiders the design; the Market tab says why.")
        elif not (prev and prev.get("result") == "fail" and sorted(prev.get("failing") or []) == ev["failing"]
                  and codes(prev.get("problems")) == codes(ev["problems"])):
            db.notify(b["id"], "warn", f"“{name}”: the P34 applicability {chk} check fails {items} — the robot "
                                       "reconsiders the design; the Market tab says why.")
    elif ev["result"] == "pass" and chk == "pipeline":
        db.notify(b["id"], "info", f"“{name}”: the P34 applicability pipeline check passes.")
    events.state(b["id"], "market")
    head = _headline(chk, ev["result"], ev["failing"])
    probs = [f"item {p['item']} ({ITEM[p['item']]['title']}): {p['text']}" for p in ev["problems"]]
    if probs:
        head += " — the app's counts: " + "; ".join(probs)
    nxt = _next(db.business(b["id"]) or b, chk, ev["result"], assess=_is_assess_run(run_id), carried=carried,
                failing=ev.get("failing"))
    if uncovered and not carried and ev["result"] == "fail":
        nxt += WORDS["uncovered"].format(id=prev["id"], why=(stale_reason(b, prev) or {}).get("text") or "this one fails something it did not")
    return {"ok": True, "stored": True, "id": cid, "check": chk, "result": ev["result"], "failing": ev["failing"],
            "accepted": bool(carried), "problems": probs,
            "warnings": [f"item {w['item']}: {w['text']}" for w in ev["warnings"]],
            "next": nxt, "note": f"{head}. {nxt}", "file": FILE}



def _stale_data(b: dict, row: dict, at: float) -> dict | None:
    for v in db.q("SELECT version, fingerprint, created_at FROM data_versions WHERE business_id=? AND created_at>? "
                  "ORDER BY version", (b["id"], at)):
        if v["fingerprint"] != row.get("fingerprint"):
            return {"kind": "data", "text": f"the tables' columns changed after it (data v{v['version']})",
                    "at": float(v["created_at"]), "chip": "Out of date — the pipeline changed",
                    "line": f"The tables' columns changed after this check (data v{v['version']})."}
    return None


def _stale_labels(b: dict, row: dict, at: float) -> dict | None:
    if not row.get("labelling"):
        return None
    now = labelling_basis.cached(b)
    if now is None or labelling_basis.fp(now) == row["labelling"]:
        return None
    old = row.get("labelling_basis")
    if not isinstance(old, dict):
        old = db.jload(old, None) if isinstance(old, str) else None
    what = labelling_basis.change_words(old, now)
    when = labelling_basis.changed_at(b, old, now)
    return {"kind": "labels",
            "text": WORDS["stale_labels_what"].format(what=what) if what else WORDS["stale_labels"],
            "at": max(at, float(when)) if when else at, "chip": WORDS_UI["chip_stale_labels"],
            "line": WORDS_UI["stale_labels_line_what"].format(what=what) if what else WORDS_UI["stale_labels_line"]}


def _stale_timing(b: dict, row: dict, at: float) -> dict | None:
    if row.get("timing") is not None:
        return None
    from . import p34, profile
    if not db.get_setting(TIMING_RECHECK, True) or not p34.table_path(b.get("folder") or "", "sales"):
        return None
    head = profile.exits_head(b["id"])
    if not head or not head["matched"]:
        return None
    return {"kind": "timing", "text": WORDS["stale_timing"], "at": max(at, head["at"]),
            "chip": WORDS_UI["chip_stale_timing"], "line": WORDS_UI["stale_timing_line"]}


_EXITS_SEEN: dict[tuple, dict | None] = {}


def _stale_exits(b: dict, row: dict, at: float) -> dict | None:
    tm = row.get("timing")
    if not isinstance(tm, dict):
        return None
    have = codes(row.get("problems"))
    if set(EXIT_CODES) <= have:
        return None
    from . import p34, profile
    if not p34.table_path(b.get("folder") or "", "sales"):
        return None
    head = profile.exits_head(b["id"])
    policy = p34.policy_of(b)
    judged = row.get("facts").get("exits") if isinstance(row.get("facts"), dict) else None
    judged = judged if isinstance(judged, dict) else {}
    flipped = bool(judged.get("measured")) and judged.get("policy") not in (None, policy)
    full_at = head["at"] if head else 0.0
    ex = profile.short_exits(b["id"], full_at)
    if ex:
        head = {"at": ex["at"], "matched": int(ex.get("matched") or 0)}
    elif flipped and float(judged.get("at") or 0) > full_at:
        head = None
    if not head or not head["matched"] or (head["at"] <= at and not flipped):
        return None
    key = (b["id"], row.get("id"), head["at"], policy)
    if key in _EXITS_SEEN:
        return _EXITS_SEEN[key]
    st = None
    ex = ex or profile.exits(b["id"])
    if ex and not ex.get("error"):
        j = _exit_judge(b, tm, ex)
        found = {p["code"] for p in _exit_found(b, tm, ex, j)[0]}
        what = [WORDS[f"stale_{code}"].format(n=_count(j[f"sent_{side}"], False, j[f"sent_{side}_hi"]),
                                             of=_n(j["judged"]), t=_t_words(tm[bound], tm.get("t_unit_hours")))
                for code, side, bound in (("exit_early", "early", "earliest_exit_T"),
                                          ("exit_late", "late", "latest_exit_T"))
                if code in found and code not in have]
        if what:
            w = _clip("; ".join(what), 300)
            if flipped:
                set_at = ((b.get("meta") or {}).get("label_policy_set") or {}).get("at")
                when = max(at, float(set_at)) if isinstance(set_at, (int, float)) else at
                st = {"kind": "exits", "text": WORDS["stale_exits_policy"].format(what=w), "at": when,
                      "chip": WORDS_UI["chip_stale_policy"], "line": WORDS_UI["stale_policy_line"].format(what=w)}
            else:
                st = {"kind": "exits", "text": WORDS["stale_exits"].format(what=w), "at": max(at, head["at"]),
                      "chip": WORDS_UI["chip_stale_exits"], "line": WORDS_UI["stale_exits_line"].format(what=w)}
    if len(_EXITS_SEEN) > 500:
        _EXITS_SEEN.clear()
    _EXITS_SEEN[key] = st
    return st


PIPELINE_STALE = (_stale_data, _stale_labels, _stale_timing, _stale_exits)
STALE_KINDS = ("rework", "line_item", "data", "labels", "timing", "exits")


def stale_reason(b: dict, row: dict | None) -> dict | None:
    """Why `row` is out of date: {kind: rework | line_item | data | labels | timing | exits (STALE_KINDS, in that order), text, at, chip, line} — None while it is current."""
    if not row:
        return None
    at = float(row["at"])
    meta = b.get("meta") or {}
    reworks = [float(s.get("at") or 0) for s in meta.get("stage_history") or []
               if isinstance(s, dict) and s.get("to") == "discover"]
    reworks.append(float(meta.get("reworked_at") or 0))
    rw = max(reworks)
    if rw > at:
        return {"kind": "rework", "text": "the business went back to Discover after it (Rework)", "at": rw,
                "chip": "Out of date — reworked",
                "line": "The business went back to Discover after this check (Rework)."}
    li = float(b.get("line_item_at") or 0)
    if li > at + 1:
        return {"kind": "line_item", "text": "the decision line item changed after it", "at": li,
                "chip": "Out of date — the line item changed",
                "line": "The decision line item changed after this check."}
    if row.get("check") == "pipeline":
        for kind in PIPELINE_STALE:
            st = kind(b, row, at)
            if st:
                return st
    return None


def current(b: dict, check: str) -> dict | None:
    """The newest check of this kind while it is not out of date — None otherwise."""
    row = latest(b["id"], check)
    return row if row and not stale_reason(b, row) else None


def state(b: dict, check: str, row: dict | None = None, *, is_legacy: bool | None = None) -> dict:
    row = row if row is not None else latest(b["id"], check)
    if not row:
        lg = legacy(b) if is_legacy is None else is_legacy
        return {"check": check, "row": None, "state": "legacy" if lg else "none", "stale": None, "ok": False}
    st = stale_reason(b, row)
    if st:
        s = "stale"
    elif row.get("result") == "pass":
        s = "pass"
    elif row.get("accepted_at"):
        s = "accepted"
    else:
        s = "fail"
    return {"check": check, "row": row, "state": s, "stale": st, "ok": s in ("pass", "accepted")}


ASK_HOW = ("— or, when only the member can decide (the business description, the line item, the business type, the "
           "market), ask (`hcb ask \"…\" --applicability --option …`) and end with `hcb blocked --reason need_user`")


def _missing(check: str, s: dict, b: dict | None = None) -> str:
    cmd = f"`hcb applicability report --check {check} --file {REPORT_FILE}`"
    if s["state"] in ("none", "legacy"):
        if check == "design":
            return (f"no design check yet ({SKILL}): before any data is collected, check the design against P34's "
                    f"{N_ITEMS} applicability requirements — `hcb applicability schema`, then {cmd}")
        which = "the next" if b is not None and past_setup(b) else "the first"
        return (f"no pipeline check yet ({SKILL}): after `hcb p34 validate` passes and before {which} P34 fit, check "
                f"the built pipeline against P34's {N_ITEMS} applicability requirements — {cmd}")
    if s["state"] == "stale":
        return f"the {check} check is out of date — {s['stale']['text']}: check again and record it ({cmd})"
    failing = s["row"].get("failing") or []
    what = "design" if check == "design" else "pipeline"
    return (f"the {check} check fails {_item_word(failing)} {_items_words(failing)}: reconsider and fix the {what}, "
            f"then record it again {ASK_HOW}")


def gate_check(b: dict) -> str:
    return "design" if b.get("stage") in ("define", "discover", "collect") else "pipeline"


def _reworked_at(b: dict) -> float:
    """When the business last went back to Discover (Rework) — 0 when it never did."""
    meta = b.get("meta") or {}
    at = [float(s.get("at") or 0) for s in meta.get("stage_history") or []
          if isinstance(s, dict) and s.get("to") == "discover" and s.get("from") not in (None, "", "define")]
    return max([*at, float(meta.get("reworked_at") or 0)])


def required(b: dict) -> str | None:
    if not past_setup(b):
        return None
    row = latest(b["id"], "pipeline")
    if not row:
        rw = _reworked_at(b)
        d = latest(b["id"], "design") if rw else None
        if not d or float(d["at"]) <= rw or db.q1("SELECT 1 FROM fits WHERE business_id=? AND submitted_at>? LIMIT 1",
                                                  (b["id"], rw)):
            return None
        return _missing("pipeline", state(b, "pipeline", is_legacy=False), b)
    s = state(b, "pipeline", row, is_legacy=False)
    return None if s["ok"] else _missing("pipeline", s, b)


def gate(b: dict, stage: str | None = None) -> tuple[bool, str]:
    """exit_check's applicability part for `stage` (default: the business's): (ok, what is missing)."""
    stage = stage or b.get("stage")
    if stage in ("discover", "collect"):
        s = state(b, "design", is_legacy=False)
        return (True, "") if s["ok"] else (False, _missing("design", s, b))
    if stage == "assemble":
        if past_setup(b):
            why = required(b)
            if why and kept(b):
                return False, KEPT_GATE
            return (why is None, why or "")
        s = state(b, "pipeline", is_legacy=False)
        if s["ok"]:
            return True, ""
        return (False, KEPT_GATE) if kept(b) else (False, _missing("pipeline", s, b))
    return True, ""


def recheck_due(b: dict) -> str | None:
    ok, missing = gate(b, "assemble")
    if ok or missing == KEPT_GATE or state(b, "pipeline", is_legacy=False)["state"] != "stale":
        return None
    return missing


def ask_holds(b: dict) -> str:
    st = b.get("stage")
    if st in ("discover", "collect", "assemble"):
        try:
            ok = gate(b, st)[0]
        except Exception:
            ok = False
        if not ok:
            return "robot"
    return "nothing"


SETUP_FIT = ("P34 fits come at First menu — after the tables are built, `hcb p34 validate` passes and the P34 "
             f"applicability pipeline check ({SKILL}) lets the fit go; finish this stage's work and end with `hcb done "
             "--summary …`")


def fit_refusal(b: dict) -> str | None:
    st = b.get("stage")
    if st in ("define", "discover", "collect"):
        return SETUP_FIT
    if st != "assemble":
        return None
    try:
        ok, missing = gate(b, "assemble")
    except Exception:
        return None
    if ok:
        return None
    return (f"the P34 applicability pipeline check must pass first — {missing}. The supervisor submits the fit once "
            "it does (`hcb menu ready …`, `hcb done`); the member's “Fit now” is theirs")


def agent_fit_refusal(b: dict) -> str | None:
    try:
        st = b.get("stage")
        if st == "assemble":
            ok = gate(b, "assemble")[0]
        elif st in ("define", "discover", "collect") and not past_setup(b):
            ok = state(b, "pipeline", is_legacy=False)["ok"]
        else:
            return None
        if ok:
            return None
        return WORDS["agent_fit"].format(missing=_line("pipeline", state(b, "pipeline", is_legacy=False), time.time()))
    except Exception:
        return None


HOLD_TITLE = "First menu · applicability"


def hold_fit(b: dict, summary: str = "") -> bool:
    try:
        b = db.business(b["id"]) or b
        if b.get("stage") != "assemble":
            return False
        ok, missing = gate(b, "assemble")
        if ok:
            return False
        if missing == KEPT_GATE:
            return _hold(b, summary, None)
        from . import orchestrator, prompts
        rid = orchestrator.queue_main(b, prompts.action_prompt(
            f"The P34 fit waits for the P34 applicability pipeline check: {missing}.\nDo that now ({SKILL}) — after "
            "`hcb p34 validate` passes again when a table changed — then end with `hcb done --summary \"…\"`: the "
            "supervisor goes on to the fit once the check lets it.", None), title=HOLD_TITLE, resume=True)
        events.emit("supervisor", f"the P34 fit waits — {missing}", business_id=b["id"], run_id=rid or None)
        return True
    except Exception as e:
        events.emit("error", f"the applicability check before the fit could not be read ({type(e).__name__}: {e}) — "
                             "the fit goes ahead", business_id=b["id"])
        return False


def stage_context(b: dict) -> dict:
    st = b.get("stage")
    if st == "collect":
        ok, missing = gate(b, "collect")
        return {} if ok else {"design_check": missing}
    if st == "assemble":
        if legacy(b):
            return {"pipeline_check": "legacy"}
        if not past_setup(b):
            return {"pipeline_check": "setup"}
        return {"pipeline_check": cycle_line(b).strip()}
    return {}


def rerecord_line(b: dict) -> str:
    try:
        if legacy(b):
            return ""
        if not latest(b["id"], "pipeline") and (past_setup(b) or b.get("stage") != "assemble"):
            return ""
    except Exception:
        return ""
    return (f"Then record the P34 applicability pipeline check ({SKILL}) after `hcb p34 validate` passes: the "
            "First-menu exit needs it to pass (or the member to accept it).")


def cycle_line(b: dict) -> str:
    """The operating cycle prompt's line, only when `required` says so."""
    try:
        why = required(b)
    except Exception:
        return ""
    if not why:
        return ""
    return (f"\nP34 APPLICABILITY: {why}. After `hcb p34 validate` passes and before `hcb menu ready`, record the "
            f"pipeline check ({SKILL}) — this menu's exit check needs it (it passes, or the member accepts it).\n")



def record_accept(b: dict, check_id: Any, by: str, via: str, now: float | None = None) -> dict:
    """The member accepts a failing check: it passes its gate until it goes out of date."""
    if not caller.is_member(by):
        raise PermissionError(WORDS["agent_accept"])
    row = get(check_id)
    if not row or row["business_id"] != b["id"]:
        raise ValueError(WORDS["unknown"])
    newest = latest(b["id"], row["check"])
    if newest and newest["id"] != row["id"]:
        raise ValueError(WORDS["not_newest"].format(check=row["check"]))
    if row.get("accepted_at"):
        raise ValueError(WORDS["already"])
    if row.get("result") == "pass":
        raise ValueError(WORDS["not_failing"])
    st = stale_reason(b, row)
    if st and st["kind"] != "timing":
        raise ValueError(WORDS["stale"].format(why=st["text"]))
    now = now or time.time()
    db.x("UPDATE applicability_checks SET accepted_at=?, accepted_by=?, accepted_via=? WHERE id=? AND accepted_at IS "
         "NULL", (now, by, via, row["id"]))
    if row["check"] == "pipeline" and _keeps_ref(row.get("timing"), timing_ref(db.business(b["id"]) or b),
                                                 row.get("problems"), True):
        _set_ref(b["id"], row["timing"], row["id"], now)
    failing = row.get("failing") or []
    events.emit("supervisor", f"the member accepted the failing P34 applicability {row['check']} check "
                              f"({_item_word(failing)} {_items_words(failing, titles=False)}) — “Go ahead anyway”: its "
                              "gate passes until it goes out of date", business_id=b["id"])
    try:
        write_file(db.business(b["id"]) or b)
    except Exception:
        pass
    events.state(b["id"], "market")
    return get(row["id"]) or row


def _resume_steer(b: dict, row: dict) -> str:
    failing = row.get("failing") or []
    st = stale_reason(db.business(b["id"]) or b, row)
    return WORDS["resume_timing" if st and st["kind"] == "timing" else "resume"].format(
        check=row["check"], items=f"{_item_word(failing)} {_items_words(failing, titles=False)}", file=REPORT_FILE)


def open_question(bid: str) -> dict | None:
    return db.q1("SELECT * FROM tasks WHERE business_id=? AND list='question' AND status='open' AND category=? "
                 "ORDER BY id DESC LIMIT 1", (bid, CATEGORY))


def accept(b: dict, check_id: Any, by: str) -> dict:
    from . import orchestrator
    bid = b["id"]
    q = open_question(bid)
    parked = b.get("status") == "needs_user"
    waited = orchestrator.waited_question(bid) if parked else None
    own = bool(waited and (waited.get("category") or "") == CATEGORY)
    sup = bool(waited and not own and (waited.get("created_by") or "") == "supervisor")
    try:
        before = orchestrator.exit_check(b)[0] if sup else None
    except Exception:
        before = None
    row = record_accept(b, check_id, by, "card")
    nb = db.business(bid) or b
    resume = own
    if sup and before is False:
        try:
            after = orchestrator.exit_check(nb)[0]
        except Exception:
            after = False
        from . import codex_runner
        if after and codex_runner.claim("UPDATE tasks SET status='answered', answer=?, answered_by=?, answer_seen=1, "
                                        "updated_at=? WHERE id=? AND status='open'",
                                        (WORDS_UI["answered_by_accept"], by, time.time(), waited["id"])):
            resume = True
            events.emit("supervisor", f"question #{waited['id']} is answered by the member's “Go ahead anyway”: the "
                                      "stage's exit check passes now", business_id=bid)
    if q:
        db.x("UPDATE tasks SET status='answered', answer=?, answered_by=?, answer_seen=?, updated_at=? WHERE id=? AND "
             "status='open'", (ACCEPT_OPTION, by, 1 if resume else 0, time.time(), q["id"]))
    if q or resume:
        events.state(bid, "tasks")
    if resume:
        orchestrator.resume(bid, _resume_steer(nb, row), who=by)
    said = WORDS_UI["accepted"] + (" " + WORDS_UI["resumes"] if resume else "")
    if not resume and waited and not own:
        still = db.q1("SELECT id, title FROM tasks WHERE id=? AND status='open'", (waited["id"],))
        if still:
            said += " " + WORDS_UI["still_waits"].format(title=_clip(still["title"], 160))
    return {"ok": True, "id": row["id"], "check": row["check"], "accepted_at": row.get("accepted_at"),
            "resumed": resume, "said": said}


def _is_accept(answer: Any) -> bool:
    """The member's answer IS the fixed option (exactly — never an answer that merely starts like it)."""
    return " ".join(str(answer or "").split()) == ACCEPT_OPTION


def _plain(text: Any) -> str:
    text = " ".join(str(text or "").split()).casefold()
    text = re.sub(r"^(?:yes|okay|ok|sure)\b[\s,.:;—–-]*", "", text)
    return re.sub(r"^(?:please|(?:do|would) you (?:want|like) to|"
                  r"(?:can|could|would|will|do|may) (?:you|we|i)|(?:should|shall) (?:we|i))\s+", "", text)


def _looks_accept(option: Any) -> bool:
    """An explicit check-approval action, never inferred consent from an answer."""
    text = _plain(option)
    if text.startswith(ACCEPT_OPTION.split(" — ")[0].casefold()):
        return True
    approval = re.match(r"^(?P<verb>accept|approve|waive|override|go ahead|proceed|run|fit|keep going)\b"
                        r"(?P<target>.*)", text)
    if not approval:
        return False
    if re.search(r"\b(?:anyway|despite|notwithstanding)\b", approval["target"]):
        return True
    if approval["verb"] in ("proceed", "run", "fit", "keep going"):
        return False
    target = re.split(r"\b(?:to|for|so|before|after|while)\b", approval["target"], maxsplit=1)[0]
    return bool(not target.strip(" ?.!:") or
                re.search(r"\b(?:failing|failed|failure|check|applicability|timing|exception|override|requirement|"
                          r"windows?|bounds?|earliest|latest|exits?|delays?)\b"
                          r"|\bitem\s*#?\d+\b", target))


_KEEP_VERB = re.compile(
    r"^(?:keep|keeping|use|using|stay|stick|retain|retaining|continue|go with|going with|adopt|adopting|leave|"
    r"confirm|allow|settle|switch|move|change|set|lock|choose|pick|select|opt|apply|applying|hold|holding|maintain|"
    r"maintaining|preserve|preserving|accept|approve|lower|shorten|extend|loosen|widen|relax|shift|declare|"
    r"update)\b\s*(?P<rest>.*)")
_KEEP_CUT = re.compile(r"\b(?:instead of|rather than|over|versus|vs|not|and|or|but|then|so that|before|after|while|"
                       r"until|unless|if|because|since|although|though)\b|[,;:(?!]|\s[—–]\s|—")
_TIMING_WORD = re.compile(r"\b(?:windows?|bounds?|earliest|latest|timing|horizon|delays?)\b|\bt\s*\+\s*\d")
_DURATION = re.compile(r"(\d+(?:\.\d+)?)\s*-?\s*(?:t|days?|weeks?|hours?|months?)\b"
                       r"|\b(?:day|week|hour|month)\s*(\d+(?:\.\d+)?)"
                       r"|(\d+(?:\.\d+)?)\s*(?:-|–|\.\.|to)\s*(\d+(?:\.\d+)?)")
_FORMER = re.compile(r"\b(?:former|formerly|previous|previously|prior|original|originally|old|older|reference|"
                     r"back|again|restore|restored|revert|reverted|return|returned)\b")
_AGREE = re.compile(r"^(?:yeah|yep|agree|agreed|fine|confirm|confirmed|sounds good|that'?s fine|"
                    r"(?:keep|use|go with|do|accept|approve|confirm|leave) (?:it|that|this|them|those|these)"
                    r"(?: as (?:it is|is|they are|observed))?)[\s.!]*$")


def _moved_timing(check: dict | None) -> dict | None:
    if not check or "exit_timing_moved" not in codes(check.get("problems")):
        return None
    facts = check.get("facts") if isinstance(check.get("facts"), dict) else {}
    ref = facts.get("timing_ref") if isinstance(facts.get("timing_ref"), dict) else {}
    now = check.get("timing") if isinstance(check.get("timing"), dict) else {}
    moved = facts.get("timing_moved") if isinstance(facts.get("timing_moved"), dict) else {}
    old: set[float] = set()
    new: set[float] = set()
    for k in ("earliest_exit_T", "latest_exit_T"):
        a, z = _number(ref.get(k)), _number(now.get(k))
        if a is not None and z is not None and a != z:
            old |= _t_readings(a, ref.get("t_unit_hours"))
            new |= _t_readings(z, now.get("t_unit_hours"))
    what = str(moved.get("what") or "") or next(
        (str(p.get("text") or "") for p in check.get("problems") or []
         if isinstance(p, dict) and code_of(p) == "exit_timing_moved"), "")
    return {"what": _clip(what, 200), "old": old, "new": new}


def _t_readings(t: float, hours: Any) -> set[float]:
    """A bound's numbers as a robot may write them: in T and, with the hours one T stands for, in hours and days."""
    out = {round(float(t), 2)}
    h = _number(hours)
    if h:
        out |= {round(float(t) * h, 2), round(float(t) * h / 24, 2)}
    return out


def _keeps_timing(text: Any, moved: dict) -> bool:
    """Whether a robot's option (or question) keeps, uses or sets the timing `moved` (_moved_timing): its object names a timing, never the former one."""
    m = _KEEP_VERB.match(_plain(text))
    if not m or re.match(r"(?:up|aside|off|out|down|away)\b", m["rest"]):
        return False
    rest = m["rest"]
    g = re.match(r"(\w+ing)\b\s*(?P<rest>.*)", rest)
    if g:
        if not _KEEP_VERB.match(g[1]):
            return False
        rest = g["rest"]
    obj = _KEEP_CUT.split(rest, maxsplit=1)[0]
    timed = {round(float(x), 2) for d in _DURATION.finditer(obj) for x in d.groups() if x}
    if not (_TIMING_WORD.search(obj) or timed & moved["new"]) or _FORMER.search(obj):
        return False
    nums = {round(float(x), 2) for x in re.findall(r"\d+(?:\.\d+)?", obj)}
    return not (nums & moved["old"] and not nums & moved["new"])


def _agrees(option: Any) -> bool:
    raw = " ".join(str(option or "").split())
    text = _plain(raw)
    return bool(raw) and (not text.strip(" .!") or bool(_AGREE.match(text)))


def _asked_about(task: dict, b: dict) -> dict | None:
    row = get(task.get("applicability_check"))
    if not row and not task.get("applicability_check"):
        g = _gate_failing(b)
        row = g if g and float(g["at"]) <= float(task.get("created_at") or 0) else None
    if not row or row["business_id"] != b["id"]:
        return None
    newest = latest(b["id"], row["check"])
    if newest and newest["id"] != row["id"]:
        st = stale_reason(b, newest)
        if newest.get("result") == "pass" or not set(newest.get("failing") or []) <= set(row.get("failing") or []) \
                or not codes(newest.get("problems")) <= codes(row.get("problems")) or (st and st["kind"] != "timing"):
            return None
        if "exit_timing_moved" in codes(newest.get("problems")) and _bounds(newest) != _bounds(row):
            return None
        row = newest
    return row


def _bounds(row: dict) -> dict:
    """A check's declared bounds (TIMING_BOUNDS of its `timing`; None each when it declares none)."""
    t = row.get("timing") if isinstance(row.get("timing"), dict) else {}
    return {k: t.get(k) for k in TIMING_BOUNDS}


def _answer_hook(task: dict, answer: str) -> bool:
    """Answers to a robot's `hcb ask --applicability` question."""
    if (task.get("category") or "") != CATEGORY or not task.get("business_id"):
        return False
    b = db.business(task["business_id"])
    if not b or not _is_accept(answer):
        return False
    who = task.get("answered_by") or caller.MEMBER
    if not caller.is_member(who):
        events.emit("supervisor", f"going ahead although an applicability check fails is the member's decision — "
                                  f"{who}'s answer is not acted on", business_id=b["id"])
        return True
    target = _asked_about(task, b)
    if not target or target.get("accepted_at") or target.get("result") == "pass":
        if task.get("applicability_check"):
            events.emit("supervisor", WORDS["asked_replaced"], business_id=b["id"])
        return False
    try:
        row = record_accept(b, target["id"], who, f"question:{task.get('id')}")
    except (ValueError, PermissionError) as e:
        events.emit("supervisor", f"the acceptance could not be recorded: {e}", business_id=b["id"])
        return False
    from . import orchestrator
    b = db.business(b["id"]) or b
    if b.get("status") == "needs_user" and (_waited_on(b["id"], task) or not orchestrator.open_main_question(b["id"])):
        orchestrator.resume(b["id"], _resume_steer(b, row), who=who)
    return True


def _waited_on(bid: str, task: dict) -> bool:
    from . import orchestrator
    last = orchestrator.last_main(bid)
    if not last or last.get("signal") != "blocked" or not task.get("run_id") or last["id"] != task["run_id"]:
        return False
    if db.q1("SELECT 1 FROM tasks WHERE business_id=? AND run_id=? AND list='question' AND status='open' AND id>?",
             (bid, last["id"], task["id"])):
        return False
    stops = orchestrator.STOPPING_QUESTIONS
    if stops and db.q1("SELECT 1 FROM tasks WHERE business_id=? AND list='question' AND status='open' AND ("
                       + " OR ".join("(COALESCE(category,'')=? AND COALESCE(ref,'') LIKE ?)" for _ in stops) + ")",
                       (bid, *(x for pair in stops for x in pair))):
        return False
    return True


def register_hooks(hooks: list | None = None) -> None:
    if hooks is None:
        from . import app as _app
        hooks = _app.ANSWER_HOOKS
    if _answer_hook not in hooks:
        hooks.append(_answer_hook)


def answer_rule_of(t: dict) -> tuple[str, str] | None:
    if (t.get("category") or "") == CATEGORY:
        return "applicability", "a decision about the business's design or risk (a failing P34 applicability check)"
    return None


def ask_category(ctx: dict, b: dict, body: dict, errs: list[str]) -> str | None:
    if not body.get("applicability"):
        return None
    if body.get("vault") or body.get("outcomes"):
        errs.append("--applicability asks the member about a failing applicability check: not with --vault or "
                    "--outcomes")
        return None
    if body.get("menu") not in (None, "") or body.get("portfolio") not in (None, ""):
        errs.append("--applicability is the business's own question (its design or risk): ask without --menu or "
                    "--portfolio")
        return None
    holds = ask_holds(b)
    if body.get("holds") not in (None, "", holds):
        errs.append("--applicability questions hold you: leave --holds off, then end with `hcb blocked --reason "
                    "need_user`" if holds == "robot" else
                    "--applicability: no gate waits on this check now — leave --holds off (the question holds nothing: "
                    "go on, and end with `hcb done`)")
        return None
    opts = body.get("options")
    if isinstance(opts, list) and any(_looks_accept(o) for o in opts):
        errs.append(WORDS["accept_option"])
        return None
    run = db.q1("SELECT kind, role FROM runs WHERE id=?", (ctx.get("run_id"),)) if ctx.get("run_id") else None
    if not run:
        errs.append("only a robot run asks the member (a script cannot)")
        return None
    if run.get("kind") != "main":
        errs.append("--applicability is the business robot's question (its main run's) — say it in your report or "
                    "your `hcb done` summary")
        return None
    check = _gate_failing(b)
    n = len(errs)
    stale = None if check else _gate_stale(b)
    if stale:
        errs.append(WORDS["ask_stale"].format(check=stale["check"], why=stale["stale"]["text"]))
    if _looks_accept(body.get("question")) and not check:
        errs.append(WORDS["accept_unbound"])
    moved = _moved_timing(check)
    if moved and isinstance(opts, list):
        keeps = _keeps_timing(body.get("question"), moved)
        for o in opts:
            word = "timing_keep" if _keeps_timing(o, moved) else "timing_keep_yes" if keeps and _agrees(o) else None
            if word:
                errs.append(WORDS[word].format(option=_clip(o, 120), what=moved["what"]))
                break
    if len(errs) > n:
        return None
    ctx["applicability_check"] = check
    register_hooks()
    return CATEGORY


def _gate_failing(b: dict) -> dict | None:
    s = state(b, gate_check(b), is_legacy=False)
    return s["row"] if s["state"] == "fail" else None


def _gate_stale(b: dict) -> dict | None:
    s = state(b, gate_check(b), is_legacy=False)
    return s if s["state"] == "stale" else None


def with_accept_option(check: dict | None, opts: list | None) -> list:
    """The question's options with the app's action only for the check captured by ask_category."""
    opts = [o for o in list(opts or []) if not _is_accept(o)]
    if check:
        opts.append(ACCEPT_OPTION)
    return opts


def tag_question(tid: Any, b: dict, check: dict | None) -> bool:
    if tid:
        href = f"#/b/{b['id']}/market"
        t = db.q1("SELECT links, options, category, applicability_check FROM tasks WHERE id=?", (tid,)) or {}
        if t.get("category") != CATEGORY:
            return False
        if check and t.get("applicability_check") != check["id"]:
            old = get(t.get("applicability_check"))
            if not old or not set(check.get("failing") or []) <= set(old.get("failing") or []) \
                    or not codes(check.get("problems")) <= codes(old.get("problems")) \
                    or ("exit_timing_moved" in codes(check.get("problems")) and _bounds(check) != _bounds(old)):
                return False
        links = [x for x in db.jload(t.get("links"), []) or [] if not (isinstance(x, dict) and x.get("url") == href)]
        if check:
            failing = check.get("failing") or []
            links.append({"title": WORDS_UI["question_about"].format(
                check=check["check"], items=f"{_item_word(failing)} {_items_words(failing)}"), "url": href})
        opts = with_accept_option(check, db.jload(t.get("options"), []))
        db.x("UPDATE tasks SET applicability_check=?, options=?, links=? WHERE id=? AND status='open'",
             (check["id"] if check else None, db.jdump(opts), db.jdump(links), tid))
        return True
    return False


ASK_NOTE = (" Only the member answers it (their agent cannot): going ahead although the check fails is theirs — "
            "“Go ahead anyway” records it and resumes you.")
ASK_NOTE_FREE = (" Only the member answers it (their agent cannot): going ahead although the check fails is theirs — "
                 "“Go ahead anyway” records it. Nothing waits on it now: go on, and end your run as planned.")


def ask_note(holds: str, *, accepting: bool = True) -> str:
    if not accepting:
        return (" Only the member answers it (their agent cannot). This question chooses what to change; its answer "
                "accepts no applicability check. Record a current failing check first if acceptance is needed.")
    return ASK_NOTE if holds == "robot" else ASK_NOTE_FREE



_STATUS_WORDS = {"budget": "the robots' budget is used up", "resources": "the machine is short of resources"}


def assess_now(b: dict, steer: str | None = None, who: str = caller.MEMBER) -> dict:
    """A main robot run that records the checks now (the member's, or their agent's on the member's behalf — the run says who)."""
    from . import flags, orchestrator, prompts
    if b.get("status") == "archived":
        return {"ok": False, "detail": WORDS["archived"]}
    if not b.get("started") or b.get("stage") == "define":
        return {"ok": False, "detail": WORDS["not_started"]}
    if not flags.data_on(b):
        return {"ok": False, "detail": WORDS["paused"]}
    if b.get("status") in ("budget", "resources"):
        return {"ok": False, "detail": WORDS["held"].format(status=_STATUS_WORDS[b["status"]])}
    if b.get("status") == "needs_user":
        w = orchestrator.waited_question(b["id"])
        if w and (w.get("category") or "") == CATEGORY:
            return {"ok": False, "detail": WORDS["waiting"]}
    if orchestrator.main_active(b["id"]):
        return {"ok": False, "detail": WORDS["busy"]}
    if b.get("stage") in flags.RUN_STAGES and not flags.run_on(b):
        return {"ok": False, "detail": WORDS["run_off"]}
    by = caller.third_person(who)
    why = ("WHY NOW: the member asked for the P34 applicability checks (“Assess now” on the Market tab)."
           if caller.is_member(who) else
           f"WHY NOW: {by} asked for the P34 applicability checks on the member's behalf (“Assess now”).")
    rid = orchestrator.queue_main(b, prompts.action_prompt(ACTION, steer, why, by=by), title=RUN_TITLE,
                                  member=caller.is_member(who))
    if not rid:
        return {"ok": False, "detail": WORDS["busy"]}
    db.merge_meta(b["id"], applicability_asked={"by": who, "at": time.time(), "run_id": rid})
    events.emit("supervisor", f"“{RUN_TITLE}” asked by {by} — the robot records the P34 applicability checks",
                business_id=b["id"], run_id=rid)
    events.state(b["id"], "market")
    return {"ok": True, "run_id": rid}


def _assess_run(bid: str) -> dict | None:
    from . import orchestrator
    r = orchestrator.main_active(bid)
    return r if r and r.get("title") == RUN_TITLE else None



def _cell(t: Any) -> str:
    return " ".join(str(t or "").split()).replace("|", "\\|")


def fact_lines(facts: dict) -> list[tuple[str, str]]:
    """The stored facts in words: [(label, value)]."""
    out: list[tuple[str, str]] = []
    f = facts or {}
    if "history_menus" in f:
        out.append(("Historical menus", _n(f.get("history_menus")) if f.get("history_menus") is not None
                    else "not measured yet"))
    md = f.get("menu_deals")
    if md and md.get("menus"):
        of = f" (of the newest {_n(md['menus'])})" if md.get("capped") else ""
        old = " — an older profile (data/menus.* changed since)" if md.get("current") is False else ""
        out.append(("Deals per historical menu", f"fewest {_n(md['min'])} · median {_n(md['median'])} · most "
                                                 f"{_n(md['max'])}{of}{old}"))
        out.append((f"Historical menus under {MIN_CHOICES} deals", f"{_n(md['under'])} of {_n(md['menus'])}"))
        if md.get("recent_median") is not None:
            out.append((f"Newest {_n(md.get('recent'))} historical menus", f"median {_n(md['recent_median'])} deals"))
    elif "history_menus" in f:
        out.append(("Deals per historical menu", "not profiled yet"))
    if "current_deals" in f:
        out.append(("Current menu", f"{_n(f['current_deals'])} deals · {_n(f.get('current_rows'))} rows"
                    if f.get("current_deals") is not None else "not measured yet"))
    if f.get("qty_options") is not None:
        out.append(("Quantity options", _n(f["qty_options"])))
    lab = f.get("labels")
    dl = (lab or {}).get("deals") if isinstance((lab or {}).get("deals"), dict) else None
    if lab and dl:
        out.append((WORDS_UI["fact_outcomes"], WORDS_UI["fact_outcomes_deals"].format(
            labelled=_n(dl.get("labelled")), deals=_n(dl.get("deals")), none=_n(dl.get("none")),
            rows=_n(lab.get("rows")), lrows=_n(lab.get("labelled")))))
    elif lab and lab.get("rows"):
        c = lab.get("counts") or {}
        out.append((WORDS_UI["fact_outcomes"], WORDS_UI["fact_outcomes_rows"].format(
            labelled=_n(lab.get("labelled")), rows=_n(lab["rows"]), none=_n(c.get("none")))))
    out += _audit_lines(f)
    v = f.get("validate")
    if v:
        out.append(("Last P34 validate", ("accepted" if v.get("ok") else f"refused — {_n(v.get('errors'))} "
                                          "errors") + (" (local structural check)" if v.get("local") else "")
                    + f", {_utc(v.get('at'))}"))
    out += _exit_lines(f)
    out += _column_lines(f)
    if "data_version" in f:
        out.append(("Data version", f"v{f['data_version']}" if f.get("data_version") else "none yet"))
    li = f.get("line_item") or {}
    if li:
        src = {"member": "by the member", "robot": "by the robot", "template": "the template"}.get(li.get("source"),
                                                                                              "not saved yet")
        out.append(("Decision line item", src + (f", {_utc(li.get('at'))}" if li.get("at") else "")))
    idn = f.get("identity")
    if isinstance(idn, dict):
        if not idn.get("recorded"):
            words = "not recorded" + (" — this business must record them" if idn.get("required") else "")
        else:
            words = str(idn.get("summary") or "recorded")
            if idn.get("rule"):
                words += f" (rule id {idn['rule']})"
            if idn.get("status") == "draft":
                words += " — a draft"
            nl = idn.get("new_lines")
            if isinstance(nl, dict) and nl.get("of"):
                words += f"; {_n(nl.get('n'))} of {_n(nl.get('of'))} lines of the current menu are new"
        out.append(("Line items", words))
    if "definition" in f:
        out.append(("Market definition", "market_definition.json" if f.get("definition") else "none"))
    if "discovery_bytes" in f:
        out.append(("research/discovery.md", f"{float(f['discovery_bytes'] or 0) / 1000:.1f} kB"
                    if f.get("discovery_bytes") else "not written"))
    return out


def _column_lines(f: dict) -> list[tuple[str, str]]:
    cs = f.get("column_shift")
    if not isinstance(cs, dict):
        return []
    label = WORDS_UI["fact_columns"]
    if not cs.get("measured"):
        return [(label, WORDS_UI["fact_columns_none"].format(why=_clip(cs.get("why") or "", 200).rstrip(".")))]
    sh = [s for s in cs.get("shifted") or [] if isinstance(s, dict)]
    head = WORDS_UI["fact_columns_value"].format(n=_n(cs.get("compared")), learned=_learned_words(cs))
    if sh:
        moved = ", ".join(f"{s.get('column')} {_psi_words(s).split(' ')[0]}" + (" (the market's)" if s.get("market")
                                                                                else "") for s in sh[:6])
        head += WORDS_UI["fact_columns_moved"].format(k=_n(len(sh)), floor=f"{float(cs.get('floor') or 0):.2f}",
                                                      moved=moved + (" …" if len(sh) > 6 else ""))
    else:
        big = cs.get("largest") or {}
        head += WORDS_UI["fact_columns_still"].format(
            floor=f"{float(cs.get('floor') or 0):.2f}",
            largest=f" (largest {float(big['psi']):.2f}, {big.get('column')})" if big.get("column") else "")
    un = cs.get("unlearned") or []
    if un:
        head += WORDS_UI["fact_columns_unlearned"].format(u=_n(len(un)))
    return [(label, head)]


def _audit_lines(f: dict) -> list[tuple[str, str]]:
    au = f.get("audit")
    if not isinstance(au, dict):
        return []
    if au.get("state") != "measured":
        return [(WORDS_UI["fact_audit"], str(au.get("why") or "—"))]
    from . import outcome_audit
    late = au.get("unsettled")
    tail = [(outcome_audit.WORDS_UI["fact_unsettled"], late)] if isinstance(late, str) and late.strip() else []
    if au.get("current") is False:
        return [(WORDS_UI["fact_audit"], WORDS_UI["fact_audit_older"].format(
            labelled=_n(au.get("labelled")), deals=_n(au.get("deals")), share=outcome_audit._pct(au.get("share")),
            unknown=_n(au.get("unknown"))))] + tail
    sp = au.get("split")
    n, k = int(au.get("findings") or 0), int(au.get("serious") or 0)
    found = (WORDS_UI["fact_audit_found"].format(n=_n(n), s="" if n == 1 else "s", k=_n(k)) if n else
             WORDS_UI["fact_audit_none"])
    value = WORDS_UI["fact_audit_value"].format(
        labelled=_n(au.get("labelled")), deals=_n(au.get("deals")), share=outcome_audit._pct(au.get("share")),
        unknown=_n(au.get("unknown")),
        split=WORDS_UI["fact_audit_split"].format(menu=sp.get("menu"), T=_tn(sp.get("T"))) if isinstance(sp, dict)
        else "", found=found)
    return [(WORDS_UI["fact_audit"], value)] + tail


def _exit_lines(f: dict) -> list[tuple[str, str]]:
    """fact_lines' part for the declared timing and the measured Sales exits (a pipeline check's facts)."""
    out: list[tuple[str, str]] = []
    tm = f.get("timing")
    if isinstance(tm, dict) and tm.get("earliest_exit_T") is not None:
        lo, hi = tm["earliest_exit_T"], tm.get("latest_exit_T")
        span = (WORDS_UI["fact_timing_one"].format(lo=_tn(lo)) if hi is None or float(hi) == float(lo) else
                WORDS_UI["fact_timing_span"].format(lo=_tn(lo), hi=_tn(hi)))
        if tm.get("t_unit_hours"):
            span += WORDS_UI["fact_timing_unit"].format(span=_span(float(tm["t_unit_hours"])))
        out.append((WORDS_UI["fact_timing"], f"{span} — {_clip(tm.get('evidence'), 200)}"))
    ex = f.get("exits")
    if isinstance(ex, dict) and ex.get("measured"):
        cls = "; ".join(WORDS_UI["fact_exits_class"].format(cls=c, lo=_tn(v["min"]), mid=_tn(v["median"]),
                                                            hi=_tn(v["max"]))
                        for c, v in (ex.get("classes") or {}).items() if v.get("min") is not None)
        line = WORDS_UI["fact_exits_value"].format(
            matched=_n(ex.get("matched")), rows=_n(ex.get("rows")), classes=cls or "—",
            early=_count(int(ex.get("early") or 0), not ex.get("approx"), ex.get("early_hi")),
            late=_count(int(ex.get("late") or 0), not ex.get("approx"), ex.get("late_hi")))
        if int(ex.get("kept_early") or 0) or int(ex.get("kept_late") or 0):
            line += WORDS_UI["fact_exits_kept"].format(
                early=_count(int(ex.get("kept_early") or 0), not ex.get("approx"), ex.get("kept_early_hi")),
                late=_count(int(ex.get("kept_late") or 0), not ex.get("approx"), ex.get("kept_late_hi")))
        if int(ex.get("keys_several_t") or 0):
            k, r = int(ex["keys_several_t"]), int(ex.get("sales_several_windows") or 0)
            line += WORDS_UI["fact_exits_several"].format(keys=f"{_n(k)} key{'' if k == 1 else 's'}",
                                                          rows=f"{_n(r)} row{'' if r == 1 else 's'}")
        out.append((WORDS_UI["fact_exits"], line))
    elif isinstance(ex, dict):
        out.append((WORDS_UI["fact_exits"], WORDS_UI["fact_exits_none"].format(why=ex.get("why") or "")))
    return out


def _md_check(b: dict, check: str) -> list[str]:
    s = state(b, check)
    row = s["row"]
    title = CHECK_TITLES[check]
    if not row:
        return [f"## {title} — not recorded yet", "",
                ("Not assessed yet: this business started before the checks existed." if s["state"] == "legacy" else
                 f"{CHECK_WHEN[check]}: `hcb applicability report --check {check} --file {REPORT_FILE}`."), ""]
    res = "PASSES" if row["result"] == "pass" else f"FAILS {_item_word(row['failing'])} {_items_words(row['failing'])}"
    out = [f"## {title} — {res}", "",
           f"Recorded {_utc(row['at'])} at {_stage_title(row.get('stage'))}" + (f" (run `{row['run_id']}`)"
                                                                               if row.get("run_id") else "") + "."]
    if s["state"] == "stale":
        out.append(f"**Out of date:** {s['stale']['text']} — the robot records it again.")
    if row.get("accepted_at"):
        via = str(row.get("accepted_via") or "")
        out.append(f"**Accepted by the member** {_utc(row['accepted_at'])} — “Go ahead anyway” "
                   + ("(the Market tab)." if via == "card" else
                      f"(on check #{via.split(':', 1)[-1]}, which failed the same items)." if via.startswith("carried:")
                      else f"(answering question #{via.split(':', 1)[-1]})."))
    out.append("")
    fl = fact_lines(row.get("facts") or {})
    if fl:
        out += ["### What the app measured", ""] + [f"- {k}: {v}" for k, v in fl] + [""]
    if row.get("problems"):
        out += ["### Problems the app found (each fails the check, whatever the verdict says)", ""]
        out += [f"- Item {p['item']} ({ITEM[p['item']]['title']}): {p['text']}" for p in row["problems"]] + [""]
    if row.get("warnings"):
        out += ["### Warnings (never failing)", ""]
        out += [f"- Item {w['item']}: {w['text']}" for w in row["warnings"]] + [""]
    out += ["### Verdicts", "", "| # | Requirement | Level | Verdict | Evidence | Remedy |", "|---|---|---|---|---|---|"]
    by_n = {int(it["n"]): it for it in row.get("items") or []}
    levels = _levels(b)
    for n, _lvl, t in ITEMS:
        it = by_n.get(n) or {}
        none = WORDS_UI["item_later"].lower() if n in LATER_ITEMS and not it else "—"
        out.append(f"| {n} | {_cell(t)} | {LEVEL_WORDS[levels[n]]} | {it.get('verdict', none)} "
                   f"| {_cell(it.get('evidence'))} | {_cell(it.get('remedy'))} |")
    out += ["", "### The robot's report", ""]
    summ = row.get("summary") or {}
    out += [f"- **{label}:** {_cell(summ.get(k))}" for k, label in SUMMARY_FIELDS]
    con = row.get("conclusions") or {}
    out += ["", "### Conclusions (kept separate)", "",
            f"- **Applicability (the robot):** {'applicable' if con.get('applicable') else 'not applicable yet'}",
            f"- **API acceptance:** {_cell(con.get('api_acceptance'))}",
            f"- **Profitability:** {_cell(con.get('profitability'))}", ""]
    return out


def _stage_title(stage: str | None) -> str:
    from . import prompts
    return prompts.STAGE_TITLES.get(stage or "", stage or "?")


def file_text(b: dict) -> str:
    out = [MARKER, f"# P34 applicability checks — {b.get('name') or b['id']}", "",
           f"The robot checks this business against P34's {N_ITEMS} applicability requirements twice ({SKILL}): the "
           "design "
           "check before data collection, the pipeline check before the first P34 fit. The app computes each "
           "result from the verdicts and its own counts; only the member accepts a failing check.", ""]
    for chk in ("pipeline", "design"):
        out += _md_check(b, chk)
    return "\n".join(out).rstrip() + "\n"


def forget_copied(b: dict) -> None:
    folder = pathlib.Path(b.get("folder") or "")
    if not b.get("folder") or not folder.is_dir():
        return
    try:
        rep = folder / REPORT_FILE
        if rep.is_symlink() or rep.is_file():
            rep.unlink()
        if (folder / FILE).exists() or (folder / FILE).is_symlink():
            write_file(b)
    except Exception as e:
        events.emit("error", f"the copied {FILE} could not be replaced: {e}", business_id=b["id"])


def write_file(b: dict) -> None:
    folder = pathlib.Path(b.get("folder") or "")
    if not b.get("folder") or not folder.is_dir():
        return
    p = folder / FILE
    p.parent.mkdir(parents=True, exist_ok=True)
    if p.is_symlink():
        p.unlink()
    tmp = p.with_name(f".{p.name}.{os.getpid()}.tmp")
    tmp.write_text(file_text(b))
    os.replace(tmp, p)



def _chip(s: dict) -> tuple[str, str]:
    st = s["state"]
    if st == "none":
        return WORDS_UI["chip_none"], "muted"
    if st == "legacy":
        return WORDS_UI["chip_legacy"], "muted"
    if st == "pass":
        return WORDS_UI["chip_pass"], "ok"
    if st == "accepted":
        return WORDS_UI["chip_accepted"], "warn"
    if st == "stale":
        return s["stale"]["chip"], "warn"
    n = len(s["row"].get("failing") or [])
    return (WORDS_UI["chip_fail_one"] if n == 1 else WORDS_UI["chip_fail"].format(n=n)), "bad"


def _share(row: dict | None) -> dict | None:
    if not row:
        return None
    counts = {v: 0 for v in VERDICTS}
    by_app = {int(p["item"]) for p in row.get("problems") or [] if _int(p.get("item")) in ITEM}
    by_app |= {n for n in (_int(x) for x in row.get("failing") or []) if n in ITEM}
    for it in row.get("items") or []:
        v = it.get("verdict")
        if v in counts:
            counts["FAIL" if _int(it.get("n")) in by_app else v] += 1
    n = sum(counts.values())
    total = n or 1
    words = [f"{counts['PASS']} pass", f"{counts['FAIL']} fail", f"{counts['UNVERIFIED']} not verified yet",
             f"{counts['N/A']} not required"]
    parts = [{"verdict": v, "id": VERDICT_PARTS[v][0], "var": VERDICT_PARTS[v][1], "label": VERDICT_WORDS[v],
              "count": counts[v], "share": round(counts[v] / total, 4), "tone": VERDICT_TONES[v],
              "text": f"{counts[v]} of {n}", "legend": w} for v, w in zip(VERDICTS, words)]
    line = [w for v, w in zip(VERDICTS, words) if counts[v] or v == "FAIL"]
    return {"parts": parts, "label": " · ".join(line), "aria": "Verdicts: " + ", ".join(words)}


def _sentence(t: str) -> str:
    return t if t.rstrip("”\"' ")[-1:] in ("?", "!", ".", "…") else t + "."


def _answered_how(tid: str) -> str:
    t = db.q1("SELECT title FROM tasks WHERE id=?", (int(tid),)) if str(tid).isdigit() else None
    return (f" (answering the robot's question “{_clip(t['title'], 160)}”)" if t and t.get("title") else
            f" (answering question #{tid})")


def _accepted_view(row: dict | None, now: float) -> dict | None:
    if not row or not row.get("accepted_at"):
        return None
    via = str(row.get("accepted_via") or "")
    how = " (on this card)" if via == "card" else (_answered_how(via.split(":", 1)[1])
                                                   if via.startswith("question:") else
                                                   f" (on check #{via.split(':', 1)[1]}, which failed the same items)"
                                                   if via.startswith("carried:") else "")
    return {"by": row.get("accepted_by"), "at": row["accepted_at"], "via": via,
            "label": f"Accepted by you {_ago(row['accepted_at'], now)}{how}"}


def _line(check: str, s: dict, now: float) -> str:
    title = CHECK_TITLES[check]
    row = s["row"]
    if s["state"] == "none":
        return f"{title}: not yet — {CHECK_WHEN[check][:1].lower()}{CHECK_WHEN[check][1:]}"
    if s["state"] == "legacy":
        return f"{title}: not assessed yet"
    ago = _ago(row["at"], now)
    if s["state"] == "pass":
        return f"{title}: passes ({ago})"
    failing = row.get("failing") or []
    if s["state"] == "accepted":
        return f"{title}: accepted by the member although {_item_word(failing)} {_items_words(failing, titles=False)} " \
               f"{'fails' if len(failing) == 1 else 'fail'} ({ago})"
    if s["state"] == "stale":
        return f"{title}: out of date — {s['stale']['text']} ({ago})"
    return f"{title}: fails {_item_word(failing)} {_items_words(failing, titles=False)} ({ago})"


def _tile(b: dict, check: str, s: dict, now: float) -> dict:
    row = s["row"]
    chip, tone = _chip(s)
    failing = (row or {}).get("failing") or []
    return {"check": check, "title": CHECK_TITLES[check], "when": CHECK_WHEN[check], "id": (row or {}).get("id"),
            "state": s["state"], "chip": chip, "tone": tone, "at": (row or {}).get("at"),
            "ago": _ago(row["at"], now) if row else None,
            "when_label": (f"Recorded {_ago(row['at'], now)} at {_stage_title(row.get('stage'))}" if row else
                           (WORDS_UI["legacy"] if s["state"] == "legacy" else f"{CHECK_WHEN[check]} — not yet")),
            "result": (row or {}).get("result"), "failing": failing,
            "failing_label": (f"Fails {_item_word(failing)} {_items_words(failing)}" if failing else None),
            "accepted": _accepted_view(row, now), "stale": (s["stale"] or {}).get("text"),
            "stale_label": ((s["stale"].get("line") or f"Out of date — {s['stale']['text']}") if s["stale"] else None),
            "share": _share(row), "line": _line(check, s, now), "ok": s["ok"]}


def _api_acceptance(b: dict, now: float) -> tuple[str, str]:
    lv = (b.get("meta") or {}).get("last_validate") or {}
    if not lv.get("at"):
        return "Not validated yet", "muted"
    n = len(lv.get("errors") or [])
    if lv.get("local"):
        if lv.get("ok"):
            return (f"Passes the local structural check (P34's /validate not reached), {_ago(lv['at'], now)}",
                    "warn")
        return (f"Refused by the local structural check — {n} error{'' if n == 1 else 's'} (P34's /validate not "
                f"reached), {_ago(lv['at'], now)}"), "bad"
    if lv.get("ok"):
        return f"Accepted by P34's /validate, {_ago(lv['at'], now)}", "ok"
    return f"Refused — {n} error{'' if n == 1 else 's'}, {_ago(lv['at'], now)}", "bad"


def _profitability(b: dict) -> tuple[str, str]:
    from . import ledger, position_accounting
    got = [float(r["realized_pnl"]) for r in position_accounting.for_business(b["id"])
           if r["business_id"] == b["id"] and r.get("realized_pnl") is not None]
    n = len(got)
    if not n:
        return "Not demonstrated yet — no settled position", "muted"
    pnl = float(sum(got))
    return (f"{n} settled position{'' if n == 1 else 's'} · {ledger.money(pnl)} realized",
            "ok" if pnl > 0 else "bad" if pnl < 0 else "muted")


def _newest(states: dict[str, dict]) -> dict | None:
    rows = [s for s in states.values() if s["row"]]
    return max(rows, key=lambda s: s["row"]["id"]) if rows else None


def _conclusions(b: dict, states: dict[str, dict], now: float) -> list[dict]:
    s = _newest(states)
    con = ((s or {}).get("row") or {}).get("conclusions") or {}
    if not s:
        app, tone = ("Not assessed yet", "muted")
    else:
        chk = CHECK_TITLES[s["check"]].lower()
        failing = s["row"].get("failing") or []
        if s["state"] == "stale":
            why = (s["stale"].get("line") or "").rstrip(".").replace("this check", f"the {chk}")
            why = f"{why[:1].lower()}{why[1:]}" if why else s["stale"]["text"]
            app, tone = f"Out of date — {why}", "warn"
        elif s["state"] == "accepted":
            app, tone = (f"Accepted by you — the {chk} fails {_item_word(failing)} "
                         f"{_items_words(failing, titles=False)}"), "warn"
        elif s["state"] == "fail":
            app, tone = f"Not applicable yet — the {chk} fails {_item_word(failing)} " \
                        f"{_items_words(failing, titles=False)}", "bad"
        elif s["check"] == "pipeline":
            app, tone = "Applicable — the pipeline check passes", "ok"
        else:
            app, tone = "So far — the design check passes; the pipeline check verifies the rest", "ok"
    api, api_tone = _api_acceptance(b, now)
    prof, prof_tone = _profitability(b)
    robot_app = None
    if s:
        robot_app = "Applicable" if con.get("applicable") else "Not applicable yet"
    return [{"key": "applicability", "label": WORDS_UI["applicability"], "value": app, "tone": tone,
             "robot": robot_app},
            {"key": "api_acceptance", "label": WORDS_UI["api_acceptance"], "value": api, "tone": api_tone,
             "robot": con.get("api_acceptance") or None},
            {"key": "profitability", "label": WORDS_UI["profitability"], "value": prof, "tone": prof_tone,
             "robot": con.get("profitability") or None}]


def _item_rows(row: dict | None, b: dict | None = None) -> list[dict]:
    levels = _levels(b)
    by_n = {int(it["n"]): it for it in (row or {}).get("items") or []}
    probs: dict[int, list[str]] = {}
    for p in (row or {}).get("problems") or []:
        probs.setdefault(int(p["item"]), []).append(p["text"])
    failing = set((row or {}).get("failing") or [])
    out = []
    for n, _lvl, t in ITEMS:
        lvl = levels[n]
        it = by_n.get(n) or {}
        v = it.get("verdict")
        label, tone, robot = (VERDICT_WORDS.get(v, "—") if v else "—"), VERDICT_TONES.get(v, "muted"), None
        if n in LATER_ITEMS and not it:
            label = WORDS_UI["item_later"]
        if probs.get(n) and v != "FAIL":
            robot = WORDS_UI["robot_verdict"].format(verdict=label)
            label, tone = WORDS_UI["verdict_by_app"], "bad"
        out.append({"n": n, "title": t, "level": lvl, "level_label": LEVEL_WORDS[lvl], "level_tip": LEVEL_TIPS[lvl],
                    "verdict": v, "verdict_label": label, "tone": tone, "robot_label": robot,
                    "evidence": it.get("evidence") or "",
                    "remedy": it.get("remedy") or None, "problem": "; ".join(probs.get(n, [])) or None,
                    "fails": n in failing})
    return out


def _notes(row: dict | None, key: str) -> list[dict]:
    return [{"item": int(p["item"]), "code": code_of(p), "label": f"Item {p['item']} · {ITEM[int(p['item'])]['title']}",
             "text": p["text"]} for p in (row or {}).get(key) or [] if _int(p.get("item")) in ITEM]


def view(b: dict, now: float | None = None) -> dict:
    now = now or time.time()
    bid = b["id"]
    lg = legacy(b)
    states = {c: state(b, c, is_legacy=lg) for c in CHECKS}
    tiles = [_tile(b, c, states[c], now) for c in CHECKS]
    shown = _newest(states)
    row = (shown or {}).get("row")
    gchk = gate_check(b)
    ok, missing = gate(b) if b.get("stage") in ("discover", "collect", "assemble") else (True, "")
    req = required(b)
    folder = pathlib.Path(b.get("folder") or ".")
    exists = (folder / FILE).is_file() and assessed(bid) if b.get("folder") else False
    run = _assess_run(bid)
    from . import orchestrator
    busy = orchestrator.main_active(bid)
    actions: list[dict] = []
    acc = states[gchk] if states[gchk]["state"] == "fail" else None
    if acc and b.get("status") != "archived":
        failing = acc["row"].get("failing") or []
        what = CHECK_TITLES[acc["check"]].lower()
        found = "; ".join(f"item {p['item']}: {_clip(p.get('text'), 300)}" for p in acc["row"].get("problems") or []
                          if isinstance(p, dict) and _int(p.get("item")) in ITEM)
        actions.append({
            "action": "accept", "label": WORDS_UI["accept"], "check": acc["check"], "member_only": True,
            "route": f"businesses/{bid}/applicability/accept", "body": {"check_id": acc["row"]["id"]},
            "tip": "Only you decide: P34 fits this business although the check fails.",
            "confirm": {"title": "Go ahead although the check fails?",
                        "text": (f"P34 fits this business although its {what} fails {_item_word(failing)} "
                                 f"{_items_words(failing)}."
                                 + (" " + WORDS_UI["accept_found"].format(found=_clip(found, 1200).rstrip("."))
                                    if found else "")
                                 + " The robot goes ahead instead of fixing it; the check stays accepted until it "
                                   "goes out of date."),
                        "ok": WORDS_UI["accept"], "cancel": WORDS_UI["cancel"]},
            "done": "Accepted — the robot goes ahead although the check fails."})
    gs = states[gchk]["state"]
    if (gs in ("legacy", "stale") or (gs == "none" and past_setup(b))) and b.get("started") \
            and b.get("status") != "archived":
        why_no = WORDS["busy"] if busy else None
        actions.append({
            "action": ACTION, "label": WORDS_UI["assess"], "route": f"businesses/{bid}/action",
            "body": {"action": ACTION}, "steer": True,
            "tip": f"A robot run now: it checks this business against P34's {N_ITEMS} applicability requirements and "
                   "records "
                   "the checks (charged like any robot run).",
            "done": f"“{RUN_TITLE}” is queued — watch it in the thinking console.",
            "disabled": bool(why_no), "why": why_no})
    if exists:
        actions.append({"action": "file", "label": WORDS_UI["open_file"], "route": f"businesses/{bid}/applicability/file",
                        "file": FILE, "tip": f"{FILE}: the app's record of both checks — every verdict with its "
                                             "evidence, what the app measured and the robot's report"})
    q = open_question(bid)
    question = None
    if q:
        holds = (q.get("holds") or "") == "robot" and b.get("status") == "needs_user"
        asked = _sentence(WORDS_UI["question"].format(id=int(q["id"]), title=_clip(q.get("title"), 160)))
        here = any(a["action"] == "accept" for a in actions)
        question = {"id": q["id"], "title": q.get("title") or "", "holds": holds,
                    "text": " ".join(x for x in (asked, WORDS_UI["question_holds"] if holds else "",
                                                 WORDS_UI["question_accept"] if here else "") if x),
                    "link": {"label": WORDS_UI["question_link"], "href": f"#/b/{bid}/tasks?q={int(q['id'])}"}}
    items = _item_rows(row, b)
    counts = (_share(row) or {}).get("label")
    summ = (row or {}).get("summary") or {}
    return {
        "title": WORDS_UI["title"], "text": WORDS_UI["text"], "words": dict(WORDS_UI),
        "checks": tiles,
        "gate": {"check": gchk, "ok": ok, "label": missing or None, "required": req},
        "conclusions": _conclusions(b, states, now),
        "shown": ({"check": shown["check"], "title": CHECK_TITLES[shown["check"]], "id": row["id"],
                   "label": WORDS_UI["shown"].format(check=CHECK_TITLES[shown["check"]].lower(),
                                                     ago=_ago(row["at"], now))} if row else None),
        "problems": _notes(row, "problems"), "warnings": _notes(row, "warnings"),
        "facts": [{"label": k, "value": v} for k, v in fact_lines((row or {}).get("facts") or {})],
        "items": items if row else [],
        "summary": [{"key": k, "label": label, "text": summ.get(k)} for k, label in SUMMARY_FIELDS] if row else [],
        "fold": {"items": f"{WORDS_UI['items']} — {counts}" if counts else WORDS_UI["items"],
                 "summary": (f"{WORDS_UI['summary']} — {len(SUMMARY_FIELDS)} parts · {_ago(row['at'], now)}"
                             if row else WORDS_UI["summary"])},
        "file": {"name": FILE, "exists": exists, "route": f"businesses/{bid}/applicability/file" if exists else None,
                 "label": FILE if exists else f"{FILE} is written with the first check"},
        "actions": actions,
        "running": ({"run_id": run["id"], "status": run["status"], "label": WORDS_UI["running"]} if run else None),
        "question": question,
        "empty": None if row else (WORDS_UI["legacy"] if lg else WORDS_UI["empty"]),
        "legacy": lg,
        "lane": lane(b, now, states=states),
    }


def lane(b: dict, now: float | None = None, *, states: dict | None = None) -> dict | None:
    if not b.get("started"):
        return None
    now = now or time.time()
    if states is None:
        lg = legacy(b)
        states = {c: state(b, c, is_legacy=lg) for c in CHECKS}
    d, p = states["design"], states["pipeline"]
    short = {"none": "not yet", "legacy": "not assessed yet", "pass": "passes", "accepted": "accepted by you",
             "stale": "out of date"}

    def word(s: dict) -> str:
        if s["state"] == "fail":
            n = len(s["row"].get("failing") or [])
            return f"fails {n} item{'' if n == 1 else 's'}"
        return short[s["state"]]

    head = WORDS_UI["title"]
    if d["state"] == "legacy" and p["state"] == "legacy":
        st, line = "todo", "not assessed yet"
    else:
        line = f"design {word(d)} · pipeline {word(p)}"
        g = states[gate_check(b)]
        watched = (d, p) if gate_check(b) == "design" else (p,)
        if any(s["state"] in ("fail", "stale") for s in watched) or required(b):
            st = "attention"
        elif d["ok"] and p["ok"]:
            st = "ok"
        elif g["ok"]:
            st = "ok" if gate_check(b) == "design" or past_setup(b) else "working"
        else:
            st = "working"
    label = f"{head}: {line}"
    return {"state": st, "label": label, "text": label, "head": head, "line": line,
            "tip": f"{_line('design', d, now)} — {_line('pipeline', p, now)}"}


def _clip(t: Any, n: int = 300) -> str:
    from . import secretscan
    s = " ".join(str(t or "").split())
    try:
        s = secretscan.mask(s)
    except Exception:
        pass
    return s if len(s) <= n else s[:n - 1] + "…"


def digest(b: dict, now: float | None = None) -> dict:
    now = now or time.time()
    lg = legacy(b)
    states = {c: state(b, c, is_legacy=lg) for c in CHECKS}
    out: dict[str, Any] = {}
    for c, s in states.items():
        row = s["row"] or {}
        out[c] = {"state": s["state"], "at": row.get("at"), "result": row.get("result"),
                  "failing": row.get("failing") or [], "accepted": bool(row.get("accepted_at")),
                  "stale": (s["stale"] or {}).get("text"), "line": _line(c, s, now)}
    ok, missing = gate(b) if b.get("stage") in ("discover", "collect", "assemble") else (True, "")
    q = open_question(b["id"])
    out.update(required=required(b), gate={"check": gate_check(b), "ok": ok, "missing": missing or None},
               line=(lane(b, now, states=states) or {}).get("label"),
               waiting={"id": q["id"], "title": _clip(q["title"], 200), "member_only": True} if q else None)
    return out


def screen(b: dict, now: float | None = None) -> dict | None:
    """reconcile.screen's `applicability`: the card's two state lines, the gate, what is required and the open question — None before the business started."""
    if not b.get("started"):
        return None
    now = now or time.time()
    lg = legacy(b)
    states = {c: state(b, c, is_legacy=lg) for c in CHECKS}
    ok, missing = gate(b) if b.get("stage") in ("discover", "collect", "assemble") else (True, "")
    q = open_question(b["id"])
    return {"design": _line("design", states["design"], now), "pipeline": _line("pipeline", states["pipeline"], now),
            "gate": None if ok else missing, "required": required(b), "legacy": lg,
            "question": q["id"] if q else None}


def dossier_lines(b: dict) -> str:
    now = time.time()
    lg = legacy(b)
    out = []
    for c in ("design", "pipeline"):
        s = state(b, c, is_legacy=lg)
        out.append(f"- {_line(c, s, now)}")
        for p in (s["row"] or {}).get("problems") or []:
            out.append(f"  - the app's count, item {p['item']}: {p['text']}")
        out += [f"  - {k}: {v}" for k, v in _exit_lines((s["row"] or {}).get("facts") or {})]
    out.append(f"- The verdicts with their evidence: `{FILE}` (the app's record); the checklist: `{SKILL}`.")
    return "\n".join(out)



def _ever_ok(bid: str, check: str) -> bool:
    return bool(db.q1('SELECT 1 FROM applicability_checks WHERE business_id=? AND "check"=? AND (result=\'pass\' OR '
                      "accepted_at IS NOT NULL) LIMIT 1", (bid, check)))


def _required_since(b: dict) -> float | None:
    row = latest(b["id"], "pipeline")
    if not row:
        r = db.q1("SELECT MIN(at) at FROM applicability_checks WHERE business_id=?", (b["id"],))
        return float(r["at"]) if r and r.get("at") else None
    st = stale_reason(b, row)
    return float(st["at"]) if st else float(row["at"])


def review(b: dict, now: float, apply: bool) -> list[dict]:
    from . import menus, orchestrator
    out: list[dict] = []
    if b.get("status") == "archived" or not b.get("started"):
        return out
    bid = b["id"]
    if not menus.operating(b):
        if legacy(b):
            return out
        st = b.get("stage")
        if st in ("assemble", "fit", "execute") and not _ever_ok(bid, "design"):
            out.append({"check": "applicability_skipped",
                        "problem": f"The business is at {_stage_title(st)} without a design check that passed",
                        "evidence": _line("design", state(b, "design", is_legacy=False), now),
                        "fix": "none — reported: the design check comes at Discover's exit; the member may “Assess "
                               "now” on the Market tab",
                        "applied": False})
        if st in ("fit", "execute") and not _ever_ok(bid, "pipeline"):
            out.append({"check": "applicability_skipped",
                        "problem": f"The business is at {_stage_title(st)} without a pipeline check that passed",
                        "evidence": _line("pipeline", state(b, "pipeline", is_legacy=False), now),
                        "fix": "none — reported: P34 fitted it without the check (the member's “Fit now”, or a stage "
                               "moved by hand); “Assess now” on the Market tab records it",
                        "applied": False})
        return out
    why = required(b)
    if not why:
        return out
    since = _required_since(b) or now
    if now - since <= REQUIRED_WAIT_S or orchestrator.main_active(bid):
        return out
    out.append({"check": "applicability_overdue",
                "problem": "The business's pipeline check is required and has waited over a day",
                "evidence": f"{why} (since {_ago(since, now)})",
                "fix": "none — reported: the next menu's robot is told to record it; “Assess now” on the Market tab "
                       "runs it sooner",
                "applied": False})
    return out



KEPT_GATE = ("the pipeline check reported at this First menu is kept until the app has counted the rebuilt history "
             "(item 5) — the app records it then, by itself")
KEPT_REASON = ("First menu is done but for its pipeline check: the app records it once it has counted the rebuilt "
               "history, then the P34 fit goes ahead")
KEPT_HOLD = "applicability_kept_hold"
KEPT_FOR_S = 3 * 3600
KEPT_TICK_S = 60
KEPT_URGE_S = 150
KEPT_RETRY_S = 300
_rec_lock = threading.Lock()
_recording: set[str] = set()


def _hm(ts: float | None) -> str:
    return time.strftime("%H:%M UTC", time.gmtime(float(ts))) if ts else ""


def waits_words(b: dict) -> str:
    from . import profile
    try:
        a = profile.ahead(b["id"])
    except Exception:
        a = None
    if not a:
        why = _profile_error(b["id"])
        return WORDS["waits_again"].format(why=_clip(why, 200)) if profile.did_not_run(why, b["id"]) \
            else WORDS["waits_none"]
    mine = a["business"] == b["id"]
    name = "" if mine else ((db.business(a["business"]) or {}).get("name") or "another business")
    return WORDS[f"waits_{'own' if mine else 'other'}_{a['state']}"].format(name=name, at=_hm(a.get("since")))


def keep(b: dict, check: str, doc: dict, *, run_id: str | None = None, waits: str = "",
         measured: dict | None = None, now: float | None = None) -> dict:
    now = now or time.time()
    bid = b["id"]
    fp = _fingerprint(b, measured)
    lab = labelling_basis.fp(labelling_basis.basis(b))
    db.x('INSERT INTO applicability_kept(business_id, "check", doc, run_id, stage, at, fingerprint, labelling, waits, '
         "tries, tried_at, error) VALUES(?,?,?,?,?,?,?,?,?,0,NULL,'') ON CONFLICT(business_id) DO UPDATE SET "
         '"check"=excluded."check", doc=excluded.doc, run_id=excluded.run_id, stage=excluded.stage, at=excluded.at, '
         "fingerprint=excluded.fingerprint, labelling=excluded.labelling, waits=excluded.waits, tries=0, "
         "tried_at=NULL, error=''",
         (bid, check, db.jdump(doc), run_id, b.get("stage") or "", now, fp, lab, waits))
    events.emit("supervisor", f"the {check} check is kept until the app has counted the rebuilt history ({waits}) — "
                              "the app records it then", business_id=bid, run_id=run_id)
    events.state(bid, "market")
    nxt = WORDS["kept_next_assess"] if _is_assess_run(run_id) else WORDS["kept_next"]
    head = WORDS["kept"].format(waits=waits)
    return {"ok": True, "stored": False, "kept": True, "check": check, "waits": waits, "next": nxt,
            "note": f"{head} {nxt}", "file": FILE}


def _kept_row(bid: str) -> dict | None:
    return db.q1("SELECT * FROM applicability_kept WHERE business_id=?", (bid,))


def _kept_stale(b: dict, k: dict, now: float | None = None) -> str | None:
    from . import prompts
    now = now or time.time()
    at = float(k["at"])
    order = list(prompts.STAGES)
    st, was = b.get("stage") or "", k.get("stage") or ""
    if st in order and was in order and order.index(st) < order.index(was):
        return WORDS["kept_left"].format(stage=_stage_title(was))
    if _reworked_at(b) > at:
        return "the business went back to Discover after it (Rework)"
    if float(b.get("line_item_at") or 0) > at + 1:
        return "the decision line item changed after it"
    moved = _stale_data(b, {"fingerprint": k.get("fingerprint")}, at)
    if moved:
        return moved["text"]
    if k.get("labelling"):
        cur = labelling_basis.cached(b)
        if cur is not None and labelling_basis.fp(cur) != k["labelling"]:
            return WORDS["stale_labels"]
    if now - at >= KEPT_FOR_S:
        return WORDS["kept_expired"].format(h=KEPT_FOR_S // 3600, waits=k.get("waits") or WORDS["waits_none"])
    return None


def kept(b: dict) -> dict | None:
    """The pipeline report kept for this business while it stands (_kept_stale) — the row — else None."""
    try:
        k = _kept_row(b["id"])
        return k if k and not _kept_stale(b, k) else None
    except Exception:
        return None


def after_profile(bid: str, failed: str | None) -> None:
    if failed is None or not db.q1("SELECT 1 FROM applicability_kept WHERE business_id=?", (bid,)):
        return
    _record_kept_soon(bid, failed or None)


def _record_kept_soon(bid: str, failed: str | None) -> None:
    with _rec_lock:
        if bid in _recording:
            return
        _recording.add(bid)
    try:
        threading.Thread(target=_record_kept, args=(bid, failed), daemon=True, name=f"kept-{bid}").start()
    except Exception:
        with _rec_lock:
            _recording.discard(bid)
        raise


def _record_kept(bid: str, failed: str | None) -> None:
    try:
        _record_kept_now(bid, failed)
    except Exception as e:
        events.emit("error", f"the kept pipeline check could not be recorded ({type(e).__name__}: {e}) — the app "
                             "tries again", business_id=bid)
    finally:
        with _rec_lock:
            _recording.discard(bid)


def _record_kept_now(bid: str, failed: str | None) -> None:
    b = db.business(bid)
    k = _kept_row(bid)
    if not b or not k:
        return
    why = _kept_stale(b, k)
    if why:
        _drop_kept(b, k, why)
        return
    at = float(k["at"])
    doc = db.jload(k.get("doc"), None)
    try:
        out = record(b, k["check"], doc, run_id=k.get("run_id"), profile_failed=failed)
    except Pending as e:
        db.x("UPDATE applicability_kept SET tries=tries+1, tried_at=?, error=?, waits=? WHERE business_id=? AND at=?",
             (time.time(), "; ".join(e.errors)[:1000], e.waits, bid, at))
        return
    except Invalid as e:
        if e.errors == [WORDS["measuring"]]:
            db.x("UPDATE applicability_kept SET tries=tries+1, tried_at=?, error=? WHERE business_id=? AND at=?",
                 (time.time(), e.errors[0][:1000], bid, at))
            return
        _drop_kept(b, k, WORDS["kept_refused"].format(errors="; ".join(e.errors[:5])[:1500]))
        return
    db.x("DELETE FROM applicability_kept WHERE business_id=? AND at=?", (bid, at))
    head = out["note"].split(". ", 1)[0]
    events.emit("supervisor", WORDS["kept_recorded"].format(at=_hm(at), head=head), business_id=bid,
                run_id=k.get("run_id"))
    _go_on(bid, out=out, at=at)


def _drop_kept(b: dict, k: dict, why: str) -> bool:
    bid = b["id"]
    db.x("DELETE FROM applicability_kept WHERE business_id=? AND at=?", (bid, k["at"]))
    events.emit("supervisor", WORDS["kept_dropped"].format(at=_hm(k["at"]), why=why), business_id=bid,
                run_id=k.get("run_id"))
    events.state(bid, "market")
    return _go_on(bid, dropped=why, at=float(k["at"]))


def hold(b: dict, run: dict) -> bool:
    return _hold(b, run.get("summary") or "", run.get("id"))


def _hold(b: dict, summary: str, run_id: str | None) -> bool:
    from . import orchestrator
    bid = b["id"]
    db.merge_meta(bid, **{KEPT_HOLD: {"at": time.time(), "run_id": run_id, "summary": (summary or "")[:2000]}})
    orchestrator.set_status(bid, "running", KEPT_REASON)
    events.emit("supervisor", WORDS["kept_hold"], business_id=bid, run_id=run_id)
    return True


def held(b: dict) -> bool:
    """First menu waits for its kept pipeline check (`hold`) — reconcile.check_running_idle leaves it to kept_tick."""
    return bool((b.get("meta") or {}).get(KEPT_HOLD))


def _clear_reason(bid: str) -> None:
    """The hold's own status line goes when the hold ends (never another one, nor another status)."""
    from . import orchestrator
    b = db.business(bid)
    if b and b["status"] == "running" and (b.get("status_reason") or "") == orchestrator.reason_words(KEPT_REASON):
        orchestrator.set_status(bid, "running")


def _go_on(bid: str, *, out: dict | None = None, dropped: str | None = None, at: float | None = None) -> bool:
    from . import orchestrator, prompts
    b = db.business(bid)
    if not b or not held(b):
        return False
    with orchestrator._deciding_lock:
        if bid in orchestrator._deciding:
            return False
        orchestrator._deciding.add(bid)
    try:
        b = db.business(bid)
        hold_ = (b or {}).get("meta", {}).get(KEPT_HOLD) if b else None
        if not b or not hold_:
            return False
        if b["status"] in (*orchestrator.PAUSES, "archived") or b["stage"] != "assemble" \
                or orchestrator.main_active(bid):
            db.merge_meta(bid, **{KEPT_HOLD: None})
            _clear_reason(bid)
            return False
        if b["status"] != "running":
            return False
        ok, missing = orchestrator.exit_check(b)
        if missing == KEPT_GATE:
            return False
        db.merge_meta(bid, **{KEPT_HOLD: None})
        _clear_reason(bid)
        b = db.business(bid) or b
        when = _hm(at or hold_.get("at"))
        if ok:
            orchestrator.advance(b, hold_.get("summary") or "")
            return True
        if dropped:
            text = WORDS["kept_run_dropped"].format(at=when, why=dropped)
        else:
            note = (out or {}).get("note") or ""
            text = WORDS["kept_run_missing"].format(at=when, note=note, missing=missing)
        orchestrator.queue_main(b, prompts.action_prompt(text, None), title=HOLD_TITLE, resume=True)
        return True
    finally:
        with orchestrator._deciding_lock:
            orchestrator._deciding.discard(bid)


def kept_tick(b: dict) -> bool:
    bid = b["id"]
    try:
        k = _kept_row(bid)
        if not k:
            return _go_on(bid) if held(b) else False
        with _rec_lock:
            if bid in _recording:
                return False
        why = _kept_stale(b, k)
        if why:
            return _drop_kept(b, k, why)
        from . import p34, profile
        folder = b.get("folder") or ""
        if not profile.enabled() or not p34.table_path(folder, "menus") \
                or _profile_current(profile.totals(bid), folder) or profile.counted(bid, folder):
            _record_kept_soon(bid, None)
            return False
        profile.awaited(bid, KEPT_URGE_S)
        if bid not in profile._active:
            r = profile._row(bid)
            if time.time() - max(float(r.get("at") or 0), float(r.get("tried_at") or 0)) >= KEPT_RETRY_S:
                profile.start_now(bid, folder)
        return False
    except Exception as e:
        events.emit("error", f"the kept pipeline check's tick failed ({type(e).__name__}: {e})", business_id=bid)
        return False



def command_refusal(cmd: str, body: Any, ctx: dict) -> str | None:
    """agent_api.agent_call: the senior reviewer never records a check (the projection and estimator robots' allow lists and the outcomes robot's deny list refuse it too) — None for every other caller."""
    if cmd != "applicability_report" or not ctx.get("run_id"):
        return None
    r = db.q1("SELECT role FROM runs WHERE id=?", (ctx["run_id"],))
    if r and (r["role"] or "").startswith("senior_review"):
        return ("the senior reviewer reviews only: `hcb applicability report` is the business robot's — say what you "
                "found in your report")
    return None


def schema() -> dict:
    return {"ok": True, "items": [{"n": n, "level": lvl, "level_label": LEVEL_WORDS[lvl], "title": t}
                                  for n, lvl, t in ITEMS],
            "levels": dict(LEVEL_TIPS), "verdicts": dict(VERDICT_WORDS), "na_items": list(NA_ITEMS),
            "later_items": list(LATER_ITEMS),
            "summary_fields": {k: label for k, label in SUMMARY_FIELDS},
            "shape": {"items": [{"n": f"1..{N_ITEMS}", "verdict": "PASS | FAIL | UNVERIFIED | N/A",
                                 "evidence": f"{EVIDENCE_MIN}-{EVIDENCE_MAX} characters",
                                 "remedy": "required for FAIL and UNVERIFIED"}],
                      "summary": {k: f"{SUMMARY_MIN}-{SUMMARY_MAX} characters" for k, _ in SUMMARY_FIELDS},
                      "conclusions": {"applicable": "true | false", "api_acceptance": "text",
                                      "profitability": "text"},
                      "timing": {"earliest_exit_T": "number ≥ 0 — T after the decision (the pipeline check's)",
                                 "latest_exit_T": "number ≥ earliest_exit_T",
                                 "evidence": f"{TIMING_EVIDENCE_MIN}-{TIMING_EVIDENCE_MAX} characters",
                                 "t_unit_hours": "number > 0 | null"}},
            "rules": schema_rules(), "example": EXAMPLE, "file": REPORT_FILE, "record": FILE, "skill": SKILL,
            "command": f"hcb applicability report --check design|pipeline --file {REPORT_FILE}"}


def _cmd_schema(ctx, body):
    return schema()


def _cmd_report(ctx, body):
    from .agent_api import Bad, _b, _emit, _end_taken_back
    b = _b(ctx)
    if not ctx.get("run_id"):
        raise Bad("only a robot run records an applicability check (a script cannot)")
    body = body or {}
    try:
        out = record(b, body.get("check"), body.get("doc"), run_id=ctx.get("run_id"))
    except Pending as e:
        try:
            out = keep(b, "pipeline", body.get("doc"), run_id=ctx.get("run_id"), waits=e.waits, measured=e.measured)
        except Exception:
            _emit(ctx, "error", "applicability check rejected:\n" + "\n".join(e.errors[:20]))
            raise Bad(e.errors) from None
        _emit(ctx, "tool", f"applicability pipeline check kept — {e.waits}: the app records it once it has counted "
                           "the rebuilt history")
        return out
    except Invalid as e:
        _emit(ctx, "error", "applicability check rejected:\n" + "\n".join(e.errors[:20]))
        _end_taken_back(ctx, {"ok": body.get("check") != "pipeline" or e.errors == [WORDS["measuring"]]})
        raise Bad(e.errors) from None
    _end_taken_back(ctx, {"ok": out["check"] != "pipeline" or out["result"] == "pass" or bool(out.get("accepted"))})
    _emit(ctx, "tool", f"applicability {out['check']} check: " + (
        "passes" if out["result"] == "pass" else f"fails {_item_word(out['failing'])} "
                                                 f"{_items_words(out['failing'], titles=False)}"))
    return out


def register_agent_commands() -> None:
    """`hcb applicability schema | report` (app.py calls it once, after every module is imported)."""
    from .agent_api import handler
    for name, fn in (("applicability_schema", _cmd_schema), ("applicability_report", _cmd_report)):
        handler(name)(fn)



def _biz(bid: str) -> dict:
    b = db.business(bid)
    if not b:
        raise HTTPException(404, "unknown business")
    return b


@router.get("/api/businesses/{bid}/applicability")
def get_applicability(bid: str, only: str = ""):
    b = _biz(bid)
    if only == "lane":
        return {"lane": lane(b)}
    return view(b)


@router.get("/api/businesses/{bid}/applicability/file")
def get_applicability_file(bid: str):
    b = _biz(bid)
    folder = pathlib.Path(b["folder"]).resolve()
    p = folder / FILE
    if p.is_symlink() or not p.is_file() or p.resolve().parent != (folder / "research").resolve() \
            or not assessed(bid):
        raise HTTPException(404, f"{FILE} is not written yet — the app writes it with the first applicability check")
    try:
        st = p.stat()
        if st.st_size > FILE_MAX:
            raise HTTPException(422, {"errors": [f"{FILE} is larger than {FILE_MAX // 1000} KB — open it in the "
                                                 "business folder"]})
        with os.fdopen(os.open(p, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0)), "rb") as fh:
            data = fh.read(FILE_MAX + 1)
    except OSError:
        raise HTTPException(404, f"{FILE} is not readable now") from None
    if len(data) > FILE_MAX or b"\x00" in data:
        raise HTTPException(422, {"errors": [f"{FILE} is not a text file of at most {FILE_MAX // 1000} KB"]})
    return {"name": FILE, "text": data.decode("utf-8", errors="replace"), "bytes": len(data), "modified": st.st_mtime}


@router.post("/api/businesses/{bid}/applicability/accept")
def post_accept(bid: str, request: Request, body: Any = Body(default={})):
    b = _biz(bid)
    from . import archive
    archive.refuse_if_archived(b)
    c = caller.of(request)
    if c["agent"]:
        raise HTTPException(403, WORDS["agent_accept"])
    cid = (body or {}).get("check_id") if isinstance(body, dict) else None
    if _int(cid) is None:
        raise HTTPException(422, WORDS["check_id"])
    try:
        out = accept(b, cid, c["label"])
    except PermissionError as e:
        raise HTTPException(403, str(e)) from None
    except ValueError as e:
        raise HTTPException(409, str(e)) from None
    return {**out, **view(db.business(bid) or b)}

