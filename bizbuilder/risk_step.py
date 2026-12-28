from __future__ import annotations

import copy
import json
import pathlib
import re
import threading
import time
from typing import Any

from fastapi import APIRouter, HTTPException, Request

from . import caller, db, events

PATHS_TITLE = "Discover · Outcome paths"
PATHS_GATE = "the outcome paths step (it runs next, in a run of its own)"
STEP_TITLE = "Collect data · Risk strategy"
FIRST_PATHS_TITLE = "First menu · Outcome paths"
FIRST_STEP_TITLE = "First menu · Risk strategy"
GATE = "the risk strategy step (it runs next, in a run of its own)"
STEP_RUNS_MAX = 3
KIND = "risk"
ENTRY = "collect"
OWED = -1
CATEGORY = "risk"
MODEL = "deepseek-flash"
SINCE_SETTING = "risk_step_since"
PATHS_FILE = "research/outcome_paths.json"
PROPOSAL_FILE = "research/risk.json"
SETUP_TITLE = "How much risk may this business take to start?"
PROPOSAL_REF = "proposal:"
NOTE_MAX = 1000
PATHS_MAX = 12
REFSETS_MAX = 6
ALTERNATIVES_MAX = 2
TRANSITIONS_MAX = 6
BUY_MAX = 2
NOTES_MAX = 10
WAIT_REASONS = ("waiting_data", "no_usable_data")
FIRST = "assemble"
BY_BACKFILL = "the app (back-fill)"
SIDE_OK_ROLES = ("refresh_status", "memory")
BLOCKED_COMMANDS = ("p34_fit", "labels_report", "costs_set")
BLOCKED_PREFIXES = ("trade_", "menu_")
COMMANDS = ("risk_schema", "risk_paths", "risk_propose", "risk_rebuilt")
WRITE_COMMANDS = ("risk_paths", "risk_propose", "risk_rebuilt")
PATH_ID = re.compile(r"^[a-z0-9][a-z0-9_.-]{0,39}$")
CONTROL_RE = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")
ERRS = ("over", "under", "both")
VERDICTS = ("build", "hold", "reject")
REF_SOURCES = ("hub_perf", "datagw", "web")
REF_VERDICTS = ("likely", "partial", "unlikely")
PATH_KEYS = ("id", "field", "source", "family", "mechanism", "errs", "errs_how", "falsify", "sample", "unreadable",
             "verdict", "why")
SAMPLE_KEYS = ("file", "rows", "median_match", "share")
SAMPLE_OLD_KEYS = ("median_strength", "share_strong")
PROPOSAL_KEYS = ("summary", "evidence", "levers", "reasons", "alternatives", "transitions", "sample", "buy",
                 "observations", "one_lot")
EVIDENCE_KEYS = ("realised", "reconstruction", "reference", "liquidity")
MEMBERS_KEYS = ("mode", "limits")
DONE_STATUSES = ("applied", "asked", "applying", "answered", "refused")
SIGNAL_WORDS = {
    "events": ("sales rank", "rank drop", "bsr", "review count", "stock count", "sold counter", "sale event"),
    "vanished": ("vanish", "disappear", "delisted", "sold out"),
    "comps": ("comparable", "comps", "similar listing"),
    "record": ("sales record", "sold record", "order history"),
    "custom": ("custom signal", "own signal"),
}
ADMIT_KEY = "risk_admit_refused"
SAID_KEY = "risk_admit_said"
REPAIR_KEY = "risk_admit_repair"
QUIET = "quiet"
SAID_EVERY_S = 86400
REPAIR_IDLE_S = 120
ADMIT_METHODS_MAX = 20
ADMIT_STATES_TOLD = ("asked", "kept", "assessed", "spent")
GENERIC_QUESTION = "The robot needs your input to continue."
STORED_EVENTS = 4000
DOUBT_WORDS = ("cannot", "can't", "never", "no way", "not possible", "impossible", "do not", "don't", "unknown",
               "no outcome", "not usable", "unusable")

db.register_schema("""
CREATE TABLE IF NOT EXISTS risk_paths (id INTEGER PRIMARY KEY AUTOINCREMENT, business_id TEXT NOT NULL, run_id TEXT,
  stage TEXT NOT NULL DEFAULT '', doc TEXT NOT NULL, checks TEXT NOT NULL DEFAULT '{}', created_at REAL NOT NULL);
CREATE INDEX IF NOT EXISTS risk_paths_business ON risk_paths(business_id, id);
""")
db.register_post_schema(f"INSERT OR IGNORE INTO settings(key, value) VALUES ('{SINCE_SETTING}', "
                        "CAST(strftime('%s','now') AS TEXT))")


def _register_table() -> None:
    from . import workflow_schema
    if "risk_paths" not in workflow_schema.BUSINESS_TABLES:
        workflow_schema.BUSINESS_TABLES = (*workflow_schema.BUSINESS_TABLES, "risk_paths")


_register_table()

WORDS = {
    "script": "only a robot run files this (a script cannot)",
    "paths_run": ("`hcb risk paths` is for the outcome paths run, the risk strategy run, or the main robot at "
                  "Collect data"),
    "paths_own_run": ("at Discover the outcome paths are searched in a run of their own (“" + PATHS_TITLE + "”), "
                      "which the app starts when Discover is done: finish Discover and end this run with `hcb done`"),
    "wait_again": ("the risk strategy was assessed and nothing of it rebuilds the outcomes: the business waits for "
                   "usable data as before — its retry time is unchanged, no new notification"),
    "count_waits": ("the robot's risk proposal is still being counted: the business stays at Collect data until the "
                    "count ends — no second run meanwhile"),
    "propose_run": ("`hcb risk propose` is for the risk strategy run only (“" + STEP_TITLE + "”): say what you would "
                    "change in your `hcb done` summary"),
    "rebuilt_run": ("`hcb risk rebuilt` is for the main robot of the business change that rebuilds the outcomes for "
                    "the risk strategy"),
    "rebuilt_stage": "`hcb risk rebuilt` is said at Collect data or First menu, after the outcomes were built again",
    "rebuilt_none": "nothing waits to be rebuilt for the risk strategy",
    "rebuilt_note": "note: 10 to 1,000 characters — what you built again and how",
    "rebuilt_late": ("this conversation began before the risk strategy changed (version {seq}): end this run with "
                     "`hcb done` — the next run reads the strategy afresh and rebuilds with it"),
    "rebuilt_labels": ("report the labels again first (`hcb labels report`): the newest report is older than the risk "
                       "strategy's version {seq}"),
    "rebuilt_ok": ("Recorded: the outcomes are rebuilt for the risk strategy (version {seq}). P34's kept context is "
                   "built again at the next fit."),
    "step_only": ("this run assesses and proposes — it builds nothing: `hcb {cmd}` is not its. Say what should be "
                  "built in your `hcb done` summary"),
    "fit_hold": ("the risk strategy changed (version {seq}): the outcomes are rebuilt with it before the next fit — "
                 "build them at Collect data, `hcb labels report`, then `hcb risk rebuilt --note \"…\"`"),
    "fit_hold_later": ("the risk strategy changed: this menu goes back to Collect data, where the outcomes are rebuilt "
                       "with it — end this run with `hcb done --summary …`"),
    "fit_hold_menu": ("the risk strategy changed: no new fit of this menu — the outcomes are rebuilt with it before "
                      "the next menu's fit. End this run with `hcb done --summary …`"),
    "step_back": "the risk strategy changed — the outcomes are rebuilt with it before the fit",
    "paths_note": "Recorded as {file}: {n} path{s}, {m} of them scored or unreadable{warn}.",
    "paths_none": ("no outcome paths document yet: search first and file it — `hcb risk schema`, then `hcb risk paths "
                   "--file " + PATHS_FILE + "` (skills/outcome-paths.md)"),
    "paths_found": ("your outcome paths document says a source of realised outcomes was found ({what}): label from it "
                    "— a `source` blocker says there is none"),
    "paths_few": ("the outcome paths document names {n} usable path{s}; a `source` blocker needs at least {need}, or "
                  "`fewer_why` saying why fewer exist"),
    "paths_unscored": ("outcome path “{id}” has no scored sample and is not marked unreadable: score a sample (`hcb "
                       "recon score --in … --sample`) and file the document again"),
    "family_missing": ("methods[{i}] (“{id}”): its rows in data/label_scores are of the signal family “{family}” — "
                       "declare `\"family\": \"{family}\"` on the method"),
    "family_other": ("methods[{i}] (“{id}”): it declares family “{said}”, its rows in data/label_scores are “{family}”"),
    "family_not_admitted": ("data/label_scores holds {rows} row{s} of the signal family “{family}”, which this "
                            "business's risk strategy does not admit: {next} — or score them only as a sample (`hcb "
                            "recon score --sample`)"),
    "family_declared": ("methods[{i}] (“{id}”): the signal family “{family}” is not admitted by this business's risk "
                        "strategy — {next}"),
    "next_waits": ("report the labels without those rows when other outcomes are left, then end this run with `hcb "
                   "done` and say which family you built: the risk strategy run proposes it"),
    "next_step_run": ("propose it in THIS run: `hcb risk propose` with the family in `levers.recon.signals`, its "
                      "reason and a scored `sample`"),
    "next_counting": ("the risk strategy's proposal is being counted: end this run with `hcb done` — the app decides "
                      "what comes next"),
    "next_asked": ("the member is asked whether to admit it (question #{tid}) and has not answered: until then it "
                   "stays out — report the labels without those rows, or `hcb blocked --reason waiting_data` when "
                   "nothing else can be labelled"),
    "next_asked_hold": ("the member is asked whether to admit it (question #{tid}) and has not answered: the "
                        "business waits for that answer — keep the outcomes you built as they are, file nothing "
                        "from this family and end this run"),
    "next_kept": ("the member kept the risk strategy as it is: this family stays out — report the labels without "
                  "those rows, or `hcb blocked --reason waiting_data` when nothing else can be labelled"),
    "next_assessed": ("the risk strategy was assessed and this family stays out — report the labels without those "
                      "rows, or `hcb blocked --reason waiting_data` when nothing else can be labelled (the member can "
                      "admit it on the Risk tab)"),
    "next_spent": ("the risk strategy's runs ended with no proposal of this family, so it stays out — report the "
                   "labels without those rows, or `hcb blocked --reason waiting_data` when nothing else can be "
                   "labelled (the member can admit it on the Risk tab, or ask there for an assessment)"),
    "next_manual": ("the member admits a signal on the Risk tab, or asks there for an assessment of the risk "
                    "strategy (`hcb risk show`): until then report the labels without those rows"),
    "next_off": "the member admits a signal on the Risk tab or through the risk strategy step (`hcb risk show`)",
    "next_off_recon": "`hcb risk propose` asks the member to admit it",
    "family_not_admitted_off": ("data/label_scores holds {rows} row{s} of the signal family “{family}”, which this "
                                "business's risk strategy does not admit: propose it in the risk strategy step, or "
                                "score them only as a sample (`hcb recon score --sample`)"),
    "family_declared_off": ("methods[{i}] (“{id}”): the signal family “{family}” is not admitted by this business's "
                            "risk strategy — the member admits it on the Risk tab or through the risk strategy step"),
    "admit_event": ("the robot built outcomes from the signal {families}, which the risk strategy does not admit: "
                    "that is the risk strategy run's to propose — it starts now (“{title}”), in a run of its own"),
    "admit_wait_event": ("the robot waits for outcomes it built from the signal {families}, which the risk strategy "
                         "does not admit: the risk strategy run proposes it first (“{title}”) — the wait is kept"),
    "kept_asked": ("NOTE (said once): the member is asked whether the risk strategy may admit the signal {families} "
                   "(question #{tid}) and has not answered. Until then it stays out: build and report no outcome from "
                   "it. Report the labels without those rows — zero labels with a plan is a valid report — or `hcb "
                   "blocked --reason waiting_data` when nothing else can be labelled. Never ask again; never wait for "
                   "the answer inside this run."),
    "kept_kept": ("NOTE (said once): the member answered the risk strategy's question and kept the strategy as it "
                  "is — the signal {families} stays out. Build and report no outcome from it. Report the labels "
                  "without those rows — zero labels with a plan is a valid report — or `hcb blocked --reason "
                  "waiting_data` when nothing else can be labelled. Do not propose it again."),
    "kept_assessed": ("NOTE (said once): the risk strategy was assessed and the signal {families} stays out "
                      "(`hcb risk show` says why). Build and report no outcome from it. Report the labels without "
                      "those rows — zero labels with a plan is a valid report — or `hcb blocked --reason "
                      "waiting_data` when nothing else can be labelled."),
    "kept_spent": ("NOTE (said once): the risk strategy's runs ended with no proposal of the signal {families}, so "
                   "it stays out. Build and report no outcome from it. Report the labels without those rows — zero "
                   "labels with a plan is a valid report — or `hcb blocked --reason waiting_data` when nothing else "
                   "can be labelled. The member can admit it on the Risk tab."),
    "judge_note": ("`hcb risk propose` belongs to the risk strategy run (“" + STEP_TITLE + "”), never to the "
                   "stage's robot; the app starts that run by itself when a signal family waits for admission or "
                   "when Collect data is otherwise done. `hcb risk rebuilt` is only for a rebuild the app asked for. "
                   "Never instruct the robot to run either, and never ask the member to admit a signal family: an "
                   "admission is proposed by the risk strategy run and answered in its one question."),
    "paths_future": ("realised_source: found is true, but outcomes_now is {said} — a source that returns no outcome "
                     "of this business's own deals NOW (the own-trade record of a new account, a feed that starts "
                     "later) is a FUTURE source, not a present one. State `outcomes_now` (above zero) with `counted` "
                     "(how you counted), or treat it as when none is found: at least {least} candidate paths, or "
                     "`fewer_why` (40 characters or more) saying why fewer exist"),
    "paths_now": ("realised_source.outcomes_now: a whole number, 0 or more — how many outcomes of this business's "
                  "own deals the source returns NOW (count them: an order export of a new account returns 0)"),
    "review_admit": ("Collect data cannot file its labels report: the robot built outcomes from a signal the risk "
                     "strategy does not admit, and the risk strategy run that proposes it never started"),
    "review_admit_fix": ("started the risk strategy run (“" + STEP_TITLE + "”): it proposes the signal, the member "
                         "answers its one question"),
    "review_admit_note": ("The app put this question away. The robot could not go on because the risk strategy "
                          "does not admit a signal. The robot now assesses the risk strategy. If it proposes the "
                          "signal, you get one question with options."),
    "repair_event": ("the business stood at Collect data because the risk strategy does not admit the signal "
                     "{families} and nothing proposed it: the risk strategy run starts now (“{title}”){question}"),
    "family_unknown": "methods[{i}].family: one of {families}",
    "method_unknown": ("data/label_scores holds rows of method “{id}”, which the report does not name"),
    "unscored_warn": ("{n} of {of} reconstructed outcomes have no score: score the reconstructed rows — `hcb recon "
                      "score` (skills/outcome-paths.md)"),
    "unscored_refuse": ("{n} of {of} reconstructed outcomes have no score while a minimum item match is in force: "
                        "score them first — `hcb recon score` (skills/outcome-paths.md)"),
    "members": "levers.{key}: this is the member's alone — a proposal never names it",
    "dropped_low": "the member chose low risk: a looser setting is never applied and never offered",
    "dropped_floor": "P34 would refuse it: {said}",
    "dropped_uncounted": "what P34 would be sent could not be counted",
    "dropped_size": ("with the sale liquidity unknown and reconstructed outcomes, the size rule is “one lot per line” "
                     "unless reasons[\"size.rule\"] says in 40 characters or more why a larger one is safe"),
    "dropped_buy": "this reference set cannot be offered to the member",
    "propose_buy": "The member is asked whether to buy the reference set {set} (question #{tid}): never wait for it. ",
    "dropped_refused": "not applied: {why}",
    "dropped_same": "it changes nothing",
    "propose_done": "Recorded. {applied}{asked}{dropped}",
    "propose_applied": "Applied now: {what}. ",
    "applied_sentence": "Applied: {what}.",
    "propose_applied_none": "Nothing was applied by itself. ",
    "propose_asked": "The member is asked (question #{tid}): go on, never wait for the answer. ",
    "propose_dropped": "Not taken: {what}.",
    "propose_checking": ("Recorded. What P34 would be sent is still being counted: the app finishes the proposal by "
                         "itself — `hcb risk show` says how it ended. End this run with `hcb done`."),
    "option_main": "Use the robot's proposal",
    "option_keep": "Keep it as it is",
    "body_summary": "The robot looked at how this business learns what its deals earned, and proposes:",
    "body_option": "• {label}: {what}. {said}.",
    "body_keep": "• {label}: {said}.",
    "body_applied": "Already applied, because it only makes the business more careful: {what}.",
    "body_hold": ("With the settings as they are, P34 would refuse the history. The business waits for your answer."),
    "body_keep_admit": ("• {label}: the outcomes the robot built from {families} are not used. The robot reports "
                        "its outcomes without them, or waits for another source of outcomes."),
    "body_hold_admit": ("The robot built this business's outcomes from {families}, which the risk strategy does not "
                        "allow yet. Collect data cannot finish until you decide. The business waits for your answer."),
    "body_fewer": "The robot found fewer ways to learn outcomes than usual: {why}",
    "body_dropped": "Not offered: {what}.",
    "hold_reason": "waiting for your answer: " + SETUP_TITLE,
    "answer_kept": "“{name}”: the risk strategy stays as it is. The robot's assessment is on the Risk tab.",
    "release": "the risk strategy is set — the business goes on",
    "applied_notice": ("“{name}”: the robot assessed the risk strategy. {what} You can change it on the Risk tab."),
    "applied_none": "Nothing changes.",
    "refused_notice": ("“{name}”: the robot proposed a risk strategy, but nothing of it could be used: {why}. The "
                       "settings stay as they are."),
    "assess_started": "The robot assesses the risk strategy now. Its proposal shows here when it is done.",
    "assess_later": "Noted. The robot assesses the risk strategy when the robot at work ends.",
    "assess_busy": "The robot is already assessing the risk strategy.",
    "assess_paths_first": ("The robot first looks for every way to learn what the deals earned. Then it assesses the "
                           "risk strategy. Its proposal shows here."),
    "assess_question": ("This business waits for your answer to “{title}”. Answer it first. The assessment starts "
                        "then."),
    "assess_change": "Business change #{seq} is on its way. The assessment follows it.",
    "assess_fit": "A fit of this menu is at P34 or about to be sent. The assessment starts when its result is in.",
    "assess_menu": "This menu is past its assembly. The assessment starts at the next one.",
    "assess_run_off": "RUN is off for this business. Switch it on and the assessment starts.",
    "assess_off_business": "This business is paused. The assessment starts when it runs again.",
    "assess_limited": "Robots wait for the budget. The assessment starts when they may work again.",
    "assess_not_started": "This business is not started. Start it and the assessment begins.",
    "nothing_found": "Assessed {day}: no other way to know the outcomes was found.",
    "nothing_spent": "Assessed {day}: the robot's runs ended with no proposal.",
    "nothing_paths": " Paths the robot scored: {paths}.",
    "nothing_no_paths": " The robot filed no outcome paths.",
    "path_scored": "{id} (match {match}, {verdict})",
    "path_unreadable": "{id} (unreadable)",
    "path_unscored": "{id} (not scored, {verdict})",
    "settle_spent": ("the assessment's runs are spent with no proposal: the business waits as before — its retry "
                     "time is unchanged"),
    "settle_failed": "the assessment failed ({err}): the business waits as before — nothing is lost",
    "settle_stopped": "the assessment could not go on here ({why}): the business stands as before",
    "settle_rebuild": ("the risk strategy now asks for the outcomes to be built: Collect data builds them, then the "
                       "business goes on to its first menu"),
    "settle_moved": "the assessment ended because the business moved on: nothing of its wait is kept",
    "change_waits": "the robot is still assessing the risk strategy",
    "asked_by_app": ("The app asked for this assessment by itself, because the business waited for outcomes."),
    "assess_off": "Risk assessment is switched off on this install.",
    "assess_member": "Only the member asks for an assessment of the risk strategy.",
    "archived": "This business is archived. Wake it before you ask for an assessment.",
    "busy_paths": "The robot looks for ways to learn what the deals earned (“" + PATHS_TITLE + "”).",
    "busy_step": "The robot assesses the risk strategy (“" + STEP_TITLE + "”).",
    "busy_paths_first": "The robot looks for ways to learn what the deals earned (“" + FIRST_PATHS_TITLE + "”).",
    "busy_step_first": "The robot assesses the risk strategy (“" + FIRST_STEP_TITLE + "”).",
    "busy_checking": "The robot's proposal is being counted.",
    "busy_rebuild": "The outcomes are being rebuilt for the new risk strategy (business change #{seq}).",
    "change_summary": ("Rebuild the outcomes for the risk strategy (version {seq}, research/RISK.md): {why}"),
    "why_family": "the signal “{family}” is admitted and no outcome is built from it yet",
    "why_ref": "the reference set “{set}” is switched on and its rows are not merged yet",
    "owed_event": ("the risk strategy changed while another change was on its way: business change #{seq} rebuilds "
                   "the outcomes with it before the next fit"),
    "released_event": ("the risk strategy no longer needs the outcomes built again (what asked for it was taken "
                       "back): no rebuild waits, fits go out as usual"),
    "undone_event": ("business change #{seq} ended without the outcomes rebuilt for the risk strategy it carried — "
                     "that rebuild is owed: the next fit waits for it"),
    "cancel_notice": ("“{name}”: business change #{seq} was cancelled by {who}. The risk strategy stays as you set it, "
                      "but the outcomes were not rebuilt for it: a newly admitted signal adds no outcome until the "
                      "robot builds them."),
    "covered": "the outcomes were already rebuilt for the risk strategy (version {seq})",
    "superseded": ("The risk strategy now admits {families}. These older notes say otherwise and no longer hold — "
                   "correct them: {where}"),
    "review_hold": "No fit goes out until the outcomes are rebuilt for the risk strategy, and no change rebuilds them",
    "moot_rework": "the business is reworked: the question was about the approach it left",
    "moot_moved": "the business went back to {stage}: the question was asked for where it stood",
    "moot_event": "the risk strategy's question (#{tids}) is withdrawn — {why}",
    "body_changes": "• {label}. {said}. It changes:",
    "body_change": "    – {what}",
    "body_expected": "What the robot expects later (the app decides each step when its time comes):",
    "body_expect": "    – {when}: {then}",
    "auto_applied": ("applied by itself, inside the limits you gave the app: {what}"),
    "said_unsettled_built": "and {rows} more outcome{s} on unsettled menus, sent and left out by P34 {until}",
    "apart_unknown": " (+ an unknown number in unsettled menus, not counted)",
}
PATHS_EXAMPLE = {
    "searched": "The venue's seller pages, its public API and three price trackers: what each publishes per listing",
    "realised_source": {"found": False, "what": "", "why_not": "No sold-items record is published; orders are private"},
    "paths": [{"id": "rank-drops", "field": "sales rank", "source": "the product page, every 6 hours",
               "family": "events", "mechanism": "each sale moves the rank up; a drop of N places within a tick is a sale",
               "errs": "under", "errs_how": "two sales inside one tick read as one", "falsify": "our own settled "
               "orders: each must show as a drop", "sample": {"file": "research/samples/rank.parquet", "rows": 240,
                                                              "median_match": 0.9},
               "unreadable": False, "verdict": "build", "why": "the only field every listing carries"}],
    "fewer_why": "",
    "reference_sets": [],
}
PATHS_RULES = [
    "unknown key = error; every error is returned at once",
    "searched: 20 to 2000 characters — what you searched and where",
    "realised_source: {found, what (≤300), why_not (≤600), outcomes_now, counted (10 to 300)}; found true needs "
    "outcomes_now — how many outcomes of THIS business's own deals the source returns NOW, a whole number you "
    "counted — and counted (how you counted them); above zero → paths may be empty",
    "found true with outcomes_now 0 or not stated is a FUTURE source, not a present one (the own-trade record of a "
    "new account, an order export with no settled sale yet, a feed that starts later): the rules of found false apply",
    "found false → at least 3 paths, or fewer with fewer_why (40 characters or more: the member is told)",
    "paths (≤12): id a-z 0-9 . _ - (≤40, distinct); family record | events | vanished | comps | custom; errs over | "
    "under | both; verdict build | hold | reject; mechanism, why ≤600; errs_how, falsify ≤300",
    "sample: {file (inside the folder, e.g. research/samples/x.parquet), rows, median_match, share} — the app scores "
    "the file again: at least 30 rows, your median match within 0.05 of its own; `share` (our units ÷ the market's "
    "units, where the evidence carries the competition columns) within 0.05 of its own when both have one",
    "a reject path may carry \"unreadable\": true and no sample when why (40 characters or more) says the field cannot "
    "be read",
    "at Discover a sample is optional (no data yet); a `source` blocker at Collect data needs every path scored or "
    "unreadable",
    "reference_sets (≤6): {id, source hub_perf | datagw | web, title, check, verdict likely | partial | unlikely, "
    "price}; web entries are candidates only; for hub_perf and datagw the verdict (and any number in check) is what "
    "`hcb risk reference check --set ID` printed — a guessed one is refused",
    "evidence and scores never go into data/menus: they go in files of their own (research/…, data/label_scores)",
]
PROPOSAL_EXAMPLE = {
    "summary": "No sold record is published. Rank drops are the one usable signal; they are weak for slow sellers.",
    "evidence": {"realised": "none found", "reconstruction": "rank drops, median match 0.9",
                 "reference": "none", "liquidity": "unknown"},
    "levers": {"recon": {"signals": ["comps", "events", "record", "vanished"]},
               "match": {"min": 0.7}, "size": {"rule": "min_lot", "n": None}},
    "reasons": {"recon.signals": "rank drops are the only signal every listing carries",
                "match.min": "a similar listing of another condition is not this deal",
                "size.rule": "nothing is known about how much sells: one lot per line"},
    "alternatives": [{"label": "Without rank drops", "levers": {"recon": {"signals": ["comps", "record", "vanished"]}},
                      "why": "fewer outcomes, none from rank drops"}],
    "transitions": [{"when": "after 20 settled lots", "then": "raise the size rule one step"}],
    "sample": {"file": "research/samples/rank.parquet", "rows": 240, "drawn": "random"},
    "buy": [],
    "observations": {"sell_liquidity": "unknown"},
    "one_lot": False,
}
PROPOSAL_RULES = [
    "unknown key = error; every error is returned at once",
    "summary: 20 to 1500 characters, for the member",
    "levers: only the levers you would change — confidence, recon.signals, match.min, refs, size; never mode, "
    "limits, recon.on, recon.withdrawn (the member's). No lever keeps or drops outcomes by what they say: there is "
    "no minimum strength (recon.min) and no strength range (recon.bands_off) any more",
    "reasons: one entry (10 to 400 characters) per lever named: confidence, recon.signals, match.min, size.rule, "
    "refs.<set>@v<N>",
    "alternatives (≤2): {label ≤60, levers, why ≤400}; transitions (≤6): {when, then ≤200}; buy (≤2)",
    "sample: {file, rows, drawn random | all} — needed when you admit a signal whose outcomes are not built yet: "
    "evidence rows with menu, key, qty of real history deals that have no outcome",
    "what makes the strategy more careful is applied when P34 would still accept the history; what loosens it is "
    "offered to the member as one question — never under low risk; an option P34 would refuse is never offered",
    "size.rule looser than one lot per line with the sale liquidity unknown needs reasons[\"size.rule\"] of 40 "
    "characters or more",
    "one_lot: true only where the evidence cannot tell quantities apart (every outcome is of ONE lot — P34 refuses "
    "such a history with more quantity options: quantity_not_identified) — and only after grouping was tried and "
    "gives no two quantities: where the instrument's line items can be grouped more widely (a coarser product ID, "
    "a wider feature limit — research/INSTRUMENT.md, `hcb instrument lines`), that comes first, because one lot per "
    "line gives up order sizes for good; say in reasons[\"size.rule\"] which grouping was tried. The member is "
    "asked; once it is in force "
    "the history and every current menu carry one lot per line, P34 chooses the lines and the size rule the units. "
    "Otherwise leave it out or false",
    "Never propose a step that failed the same way (`hcb risk show` → failed)",
]
_lock = threading.RLock()
_workers: dict[str, threading.Thread] = {}


class Invalid(ValueError):
    def __init__(self, errors: list[str] | str):
        self.errors = [errors] if isinstance(errors, str) else list(errors)
        super().__init__("; ".join(self.errors))


def _risk():
    from . import risk
    return risk


def _on() -> bool:
    try:
        return bool(_risk().enabled())
    except Exception:
        return False


def _since() -> float:
    try:
        return float(db.get_setting(SINCE_SETTING, None))
    except (TypeError, ValueError):
        return time.time()


def _operating(b: dict) -> bool:
    try:
        from . import applicability
        return applicability.past_setup(b)
    except Exception:
        return b.get("stage") in ("fit", "execute", "monitor")


def _stage_i(stage: str | None) -> int:
    from . import prompts
    return prompts.STAGES.index(stage) if stage in prompts.STAGES else 0


def _clip(t: Any, n: int) -> str:
    s = " ".join(str(t or "").split())
    return s if len(s) <= n else s[:n - 1] + "…"


def _plural(n: Any) -> str:
    return "" if n == 1 else "s"


def _meta(b: dict) -> dict:
    m = (b or {}).get("meta")
    return m if isinstance(m, dict) else {}


def _run(run_id: str | None) -> dict:
    if not run_id:
        return {}
    r = db.q1("SELECT id, kind, role, title, stage, meta, created_at, started_at, thread_id FROM runs WHERE id=?",
              (run_id,)) or {}
    if r:
        r["meta"] = db.jload(r.get("meta"), {}) or {}
    return r



def _entered(b: dict, stage: str) -> float:
    """When the business last entered `stage` — a Rework counts as an entry into Discover."""
    meta = _meta(b)
    at = [float(s.get("at") or 0) for s in meta.get("stage_history") or []
          if isinstance(s, dict) and s.get("to") == stage]
    out = max(at) if at else float(b.get("created_at") or 0)
    if stage == "discover":
        out = max(out, float(meta.get("risk_rework_at") or 0))
    return out


def _fresh_entry(b: dict, stage: str) -> bool:
    """The business entered `stage` since the feature started here, and is still being set up (the cost step's rule: an older or operating business is never held — the member's Rework is a new start)."""
    meta = _meta(b)
    hist = [s for s in meta.get("stage_history") or [] if isinstance(s, dict) and s.get("to") == stage]
    last = max(hist, key=lambda s: float(s.get("at") or 0)) if hist else None
    at = float(last.get("at") or 0) if last else float(b.get("created_at") or 0)
    rw = float(meta.get("risk_rework_at") or 0)
    if stage == "discover" and rw >= _since() and rw >= at - 5:
        return True
    if at < _since():
        return False
    if last and str(last.get("why") or "").strip().lower() == "rework":
        return True
    return not _operating(b)


def on_rework(bid: str) -> None:
    try:
        put_away(db.business(bid) or {"id": bid}, "discover", WORDS["moot_rework"], setup=True, ladder=True)
        if not _on():
            return
        meta = _meta(db.business(bid) or {})
        gone = {k: None for k in ("risk_paths_step", "risk_step", "risk_step_blocked", "risk_step_waits",
                                  ADMIT_KEY, REPAIR_KEY)
                if meta.get(k) is not None}
        db.merge_meta(bid, risk_rework_at=time.time(), **gone)
    except Exception:
        pass


def on_moved_back(b: dict, to: str, why: str = "") -> None:
    try:
        if not (b or {}).get("risk_brief"):
            return
        from . import prompts
        before_collect = to in prompts.STAGES and _stage_i(to) < _stage_i("collect") and b.get("stage") != to
        put_away(b, to, why or WORDS["moot_moved"].format(stage=to), setup=before_collect, first=True)
    except Exception:
        pass


def put_away(b: dict, to: str, why: str, *, setup: bool = False, ladder: bool = False, first: bool = False) -> list:
    out: list = []
    try:
        risk = _risk()
        bid = (b or {}).get("id")
        cur = db.business(bid) if bid else None
        if not cur or not risk.brief(cur).get("q"):
            return out
        if setup:
            now = time.time()
            with _lock:
                rows = db.q("SELECT p.id, p.task_id FROM risk_proposals p JOIN tasks t ON t.id=p.task_id WHERE "
                            "p.business_id=? AND p.kind='setup' AND p.status='asked' AND t.status='open'", (bid,))
                for r in rows:
                    db.x("UPDATE tasks SET status='dismissed', updated_at=? WHERE id=? AND status='open'",
                         (db.now(), r["task_id"]))
                    db.x("UPDATE risk_proposals SET status='superseded', answer=?, decided_at=? WHERE id=? AND "
                         "status='asked'", (str(why)[:400], now, r["id"]))
                    out.append(int(r["task_id"]))
            if rows:
                risk._q_sync(bid)
                events.emit("supervisor", WORDS["moot_event"].format(
                    tids=", #".join(str(r["task_id"]) for r in rows), why=why), business_id=bid)
                events.state(bid, "tasks")
                events.state(bid, "risk")
        if ladder or first:
            part = risk._part("risk_ladder")
            if part is not None and hasattr(part, "put_away"):
                out += part.put_away(db.business(bid) or cur, why, first_only=not ladder)
    except Exception as e:
        try:
            events.emit("error", f"a risk question could not be put away: {type(e).__name__}: {e}"[:300],
                        business_id=(b or {}).get("id"))
        except Exception:
            pass
    return out


def _spent(b: dict, key: str, entered: float) -> bool:
    st = _meta(b).get(key)
    return isinstance(st, dict) and float(st.get("entered") or 0) == entered and int(st.get("n") or 0) >= STEP_RUNS_MAX


def _change_gate_ok(b: dict) -> bool:
    try:
        from . import business_change
        return bool(business_change.gate(b)[0])
    except Exception:
        return True



def paths_required(b: dict) -> bool:
    """Discover's exit needs the outcome paths step: the feature on, a business that entered Discover since it started here and is not operating."""
    try:
        return _on() and _fresh_entry(b, "discover")
    except Exception:
        return False


def paths(bid: str) -> dict | None:
    """The newest accepted outcome paths document: {id, business_id, run_id, stage, doc, checks, created_at}."""
    r = db.q1("SELECT * FROM risk_paths WHERE business_id=? ORDER BY id DESC LIMIT 1", (str(bid),))
    if not r:
        return None
    doc, checks = db.jload(r.get("doc"), {}), db.jload(r.get("checks"), {})
    return {**r, "doc": doc if isinstance(doc, dict) else {}, "checks": checks if isinstance(checks, dict) else {}}


def paths_done(b: dict) -> bool:
    """A paths document was filed since the business last entered Discover — or the step's runs are spent (the judge then decides as for any stage)."""
    entered = _entered(b, "discover")
    row = paths(b["id"])
    return bool(row and float(row.get("created_at") or 0) >= entered) or _spent(b, "risk_paths_step", entered)


def paths_gate(b: dict) -> tuple[bool, str]:
    """orchestrator.exit_check at Discover, after the cost structure's gate: passes when not required or done, and while a business change's own Discover part is missing (its gate speaks)."""
    try:
        if not paths_required(b) or paths_done(b) or not _change_gate_ok(b):
            return True, ""
    except Exception:
        return True, ""
    return False, PATHS_GATE


def paths_pending(b: dict) -> bool:
    """Discover's prompt: the paths step still comes in a run of its own."""
    try:
        return b.get("stage") == "discover" and paths_required(b) and not paths_done(b)
    except Exception:
        return False


def paths_due(b: dict) -> bool:
    """Discover's exit lacks only the paths step: the supervisor queues its run."""
    try:
        if b.get("stage") != "discover" or not paths_required(b) or paths_done(b) or not _change_gate_ok(b):
            return False
        from . import orchestrator
        return orchestrator.exit_check(b) == (False, PATHS_GATE)
    except Exception:
        return False


def _count_run(b: dict, key: str, entered: float) -> None:
    runs = _meta(b).get(key) if isinstance(_meta(b).get(key), dict) else {}
    n = int(runs.get("n") or 0) + 1 if float(runs.get("entered") or 0) == entered else 1
    db.merge_meta(b["id"], **{key: {"entered": entered, "n": n, "at": time.time()}})


def queue_paths(b: dict) -> str | None:
    """Queue Discover's outcome paths run: a fresh conversation on the pinned model."""
    from . import orchestrator, prompts
    act = orchestrator.main_active(b["id"])
    if act:
        return act["id"]
    _count_run(b, "risk_paths_step", _entered(b, "discover"))
    b = db.business(b["id"]) or b
    rid = orchestrator.queue_main(b, prompts.paths_step_prompt(b, orchestrator.stage_context(b)), title=PATHS_TITLE,
                                  meta={"model_pin": MODEL, "risk_step": "paths"}, runtime="hyperc")
    if rid:
        events.emit("supervisor", "Discover is done but for its outcome paths: the robot looks for every way to learn "
                                  f"what the deals earned, in a run of its own (“{PATHS_TITLE}”)",
                    business_id=b["id"], run_id=rid)
    return rid or None


def _run_meta(run: dict | None) -> dict:
    m = (run or {}).get("meta")
    if isinstance(m, str):
        m = db.jload(m, {})
    return m if isinstance(m, dict) else {}


def _base_title(run: dict | None) -> str:
    title = str((run or {}).get("title") or "")
    try:
        from . import orchestrator
        return orchestrator._RETRY_SUFFIX.sub("", title).strip()
    except Exception:
        return title


def _is_side_run(run: dict | None, which: str, title: str) -> bool:
    """The supervisor's own run of a side step — or its retry / resume after an error or an app restart: the mark in the run's meta (`risk_step`, carried onto each retry: `retry_kw`), or its title."""
    if not run or run.get("kind") != "main":
        return False
    mark = _run_meta(run).get("risk_step")
    return mark == which if mark else _base_title(run) in (title, _FIRST_TITLES.get(title))


_FIRST_TITLES = {PATHS_TITLE: FIRST_PATHS_TITLE, STEP_TITLE: FIRST_STEP_TITLE}


def is_paths_run(run: dict | None) -> bool:
    return _is_side_run(run, "paths", PATHS_TITLE)


def retry_kw(run: dict | None, b: dict | None = None) -> dict:
    which = "paths" if is_paths_run(run) else "strategy" if is_step_run(run) else ""
    if not which and b and in_assess(run, b):
        which = "paths" if _assess(b).get("phase") == "paths" else "strategy"
    if not which or dead_side(run, b):
        fix = _run_meta(run).get("portfolio_fix")
        same = not b or not (run or {}).get("stage") or (run or {}).get("stage") == b.get("stage")
        return {"meta": {"portfolio_fix": fix}} if fix and same else {}
    meta = {"model_pin": MODEL, "risk_step": which}
    cap = _run_meta(run).get("cap_credits")
    if cap:
        meta["cap_credits"] = cap
    return {"meta": meta, "runtime": "hyperc"}


def dead_side(run: dict | None, b: dict | None) -> bool:
    """`run` is a side step's run of a business that stands at stage First menu with no assessment at work there: the assessment it worked ended (failed, stopped, spent — its wait is back)."""
    try:
        return bool(run and b and b.get("stage") == FIRST and (is_paths_run(run) or is_step_run(run))
                    and not assessing(b))
    except Exception:
        return False


def _in_run(run: dict | None, b: dict | None, key: str, stage: str, entered: float) -> bool:
    if not run or not b or run.get("kind") != "main" or b.get("stage") != stage:
        return False
    st = _meta(b).get(key)
    if not isinstance(st, dict) or float(st.get("entered") or 0) != entered:
        return False
    try:
        return float(run.get("created_at") or 0) >= float(st.get("at") or 0) - 1
    except (TypeError, ValueError):
        return False


def in_paths(run: dict | None, b: dict | None) -> bool:
    return is_paths_run(run) or (bool(b) and not paths_done(b)
                                 and _in_run(run, b, "risk_paths_step", "discover", _entered(b, "discover")))



def _assess(b: dict) -> dict:
    a = _meta(b).get("risk_assess")
    return a if isinstance(a, dict) else {}


def _entered_collect(b: dict) -> float:
    meta = _meta(b)
    hist = [s for s in meta.get("stage_history") or [] if isinstance(s, dict) and s.get("to") == "collect"]
    if not hist:
        return float(b.get("created_at") or 0)
    risk_seqs: set | None = None
    out = 0.0
    for h in hist:
        why = str(h.get("why") or "")
        if why == WORDS["step_back"]:
            continue
        try:
            from . import business_change
            if why.startswith(business_change.WHY_PREFIX):
                if risk_seqs is None:
                    risk_seqs = {int(r["seq"]) for r in db.q(
                        "SELECT seq FROM business_changes WHERE business_id=? AND kind=?", (b["id"], KIND))}
                seq = why[len(business_change.WHY_PREFIX):].split(":", 1)[0].strip()
                if seq.isdigit() and int(seq) in risk_seqs:
                    continue
        except Exception:
            pass
        out = max(out, float(h.get("at") or 0))
    return out or float(b.get("created_at") or 0)


def _step_since(b: dict) -> float:
    at = float(_assess(b).get("at") or 0)
    return max(_entered_collect(b), at) if not at or _fresh_entry(b, "collect") else at


def required(b: dict) -> bool:
    try:
        if not _on():
            return False
        a = _assess(b)
        return (bool(a) and not a.get("done")) or _fresh_entry(b, "collect")
    except Exception:
        return False


def _proposals(bid: str, since: float) -> list[dict]:
    return db.q("SELECT id, status, task_id, ref, created_at FROM risk_proposals WHERE business_id=? AND kind='setup' "
                "AND created_at>=? ORDER BY id DESC", (str(bid), float(since)))


def _decided(b: dict, since: float) -> bool:
    return any(p["status"] in DONE_STATUSES for p in _proposals(b["id"], since))


def step_done(b: dict) -> bool:
    since = _step_since(b)
    return _spent(b, "risk_step", since) or (_decided(b, since) and not (_fresh_entry(b, "collect") and unjudged(b)))


def holding(b: dict) -> bool:
    try:
        if not _risk().brief(b).get("hold"):
            return False
        return bool(db.q1("SELECT 1 FROM tasks WHERE business_id=? AND list='question' AND category=? AND "
                          "status='open' AND COALESCE(ref,'')='' LIMIT 1", (b["id"], CATEGORY)))
    except Exception:
        return False


def gate(b: dict) -> tuple[bool, str]:
    """orchestrator.exit_check at Collect data — LAST of its gates."""
    try:
        if not _on():
            return True, ""
        if holding(b):
            return False, GATE
        if not required(b) or step_done(b) or not _change_gate_ok(b):
            return True, ""
    except Exception:
        return True, ""
    return False, GATE


def counting(b: dict) -> bool:
    """A setup proposal of this entry is still being counted: its worker lives, or — the app restarted meanwhile — it is younger than a count may take."""
    try:
        since = _step_since(b)
        rows = [p for p in _proposals(b["id"], since) if p["status"] == "checking"]
        if not rows:
            return False
        w = _workers.get(b["id"])
        if w is not None and w.is_alive():
            return True
        limit = float(_risk().CALIBRATION["check_timeout_s"]) + 120
        return any(time.time() - float(p.get("created_at") or 0) < limit for p in rows)
    except Exception:
        return False


def _step_open(b: dict) -> bool:
    return (b.get("stage") == "collect" and required(b) and not step_done(b) and not holding(b)
            and not counting(b))


def step_pending(b: dict) -> bool:
    """Collect's prompt: the risk step still comes in a run of its own."""
    try:
        return _step_open(b)
    except Exception:
        return False


def step_due(b: dict) -> bool:
    """Collect's exit lacks only the risk step: the supervisor queues its run."""
    try:
        if not _step_open(b):
            return False
        if not _change_gate_ok(b) and not admission_waits(b):
            return False
        from . import orchestrator
        return orchestrator.exit_check(b) == (False, GATE)
    except Exception:
        return False


def takes_blocked(b: dict, reason: str) -> bool:
    try:
        if str(reason or "").split(":", 1)[0].strip() not in WAIT_REASONS or not _step_open(b):
            return False
        from . import labels
        return labels.blocker(labels.latest(b["id"])) == "source" or bool(admission_waits(b))
    except Exception:
        return False


def queue_step(b: dict) -> str | None:
    """Queue the risk strategy run: a fresh conversation on the pinned model."""
    from . import orchestrator, prompts
    act = orchestrator.main_active(b["id"])
    if act:
        return act["id"]
    b = db.business(b["id"]) or b
    prompt = prompts.risk_step_prompt(b, orchestrator.stage_context(b))
    _count_run(b, "risk_step", _step_since(b))
    b = db.business(b["id"]) or b
    title = FIRST_STEP_TITLE if _first_menu(b) else STEP_TITLE
    rid = orchestrator.queue_main(b, prompt, title=title, meta=_side_meta(b, "strategy"), runtime="hyperc")
    if rid:
        events.emit("supervisor", "the robot assesses the risk strategy in a run of its own "
                                  f"(“{title}”): how much the business may rest on reconstructed outcomes",
                    business_id=b["id"], run_id=rid)
        events.state(b["id"], "risk")
    return rid or None


def is_step_run(run: dict | None) -> bool:
    return _is_side_run(run, "strategy", STEP_TITLE)


def in_step(run: dict | None, b: dict | None) -> bool:
    if is_step_run(run):
        return True
    if b and in_assess(run, b) and _assess(b).get("phase") != "paths":
        return True
    if not b or b.get("stage") != "collect":
        return False
    since, last = _step_since(b), float((_meta(b).get("risk_step") or {}).get("at") or 0)
    if _spent(b, "risk_step", since) or _decided(b, max(since, last)):
        return False
    return _in_run(run, b, "risk_step", "collect", since)


WAIT_KEYS = ("waiting_since", "waiting_key", "waiting_first", "waiting_retry_at", "waiting_reason",
             "waiting_repeats", "waiting_retry_due", "waiting_retry_how")


def _kept_wait(b: dict) -> dict | None:
    """The wait the step runs instead of (`take_blocked`) — of THIS stay at the stage; an older one is forgotten."""
    kept = _meta(b).get("risk_step_blocked")
    if not isinstance(kept, dict):
        return None
    if kept.get("stage", "collect") != b.get("stage") or (
            kept.get("entered") is not None and float(kept["entered"]) != _entered(b, b.get("stage") or "")):
        db.merge_meta(b["id"], risk_step_blocked=None)
        return None
    return kept


def _back_to_wait(b: dict, kept: dict) -> None:
    from . import orchestrator
    bid = b["id"]
    was = kept.get("was")
    if isinstance(was, dict):
        orchestrator.set_status(bid, "waiting_data", str(kept.get("explain") or ""))
        db.merge_meta(bid, **{k: was.get(k) for k in WAIT_KEYS})
        events.emit("supervisor", WORDS["wait_again"], business_id=bid)
        return
    retry = kept.get("retry")
    try:
        retry = (float(retry[0]), str(retry[1])) if retry and float(retry[0]) > time.time() + 60 else None
    except (TypeError, ValueError, IndexError):
        retry = None
    orchestrator.enter_waiting_data(db.business(bid) or b, str(kept.get("explain") or ""),
                                    reason=kept.get("reason") or "waiting_data", retry=retry)


def _after(b: dict) -> bool:
    from . import business_change, labels, orchestrator
    bid = b["id"]
    if b.get("stage") == "collect" and holding(b):
        orchestrator.set_status(bid, "needs_user", WORDS["hold_reason"])
        return True
    kept = _kept_wait(b)
    if not kept:
        return False
    db.merge_meta(bid, risk_step_blocked=None)
    act = business_change.active(bid)
    if act and act["status"] == "running":
        orchestrator.set_status(bid, "running")
        orchestrator.start_stage(db.business(bid) or b)
        return True
    if act:
        return False
    if not isinstance(kept.get("was"), dict) and labels.blocker(labels.latest(bid)) != "source" \
            and not kept.get("admit"):
        return False
    _back_to_wait(db.business(bid) or b, kept)
    try:
        cur = db.business(bid) or b
        a = _assess(cur)
        out = _outcome(_proposals(bid, _step_since(cur)), "none")
        said = _note_nothing(cur, out) if out in NOTED else ""
        if a.get("queued_at") and not a.get("done") and a.get("by") == BY_BACKFILL:
            _mark_done(cur, a, out, said=said)
    except Exception:
        pass
    return True


def after_step(b: dict, run: dict) -> bool:
    try:
        bid = b["id"]
        b = db.business(bid) or b
        if b.get("stage") not in ("collect", "monitor") or not _on():
            return False
        if b["stage"] == "monitor":
            return bool(_kept_wait(b)) and _after(b)
        if holding(b):
            return _after(b)
        with _lock:
            if counting(db.business(bid) or b):
                db.merge_meta(bid, risk_step_waits={"at": time.time(), "run_id": run.get("id"),
                                                    "summary": str(run.get("summary") or "")[:300]})
                events.emit("supervisor", WORDS["count_waits"], business_id=bid, run_id=run.get("id"))
                return True
        if not (is_step_run(run) or _in_run(run, b, "risk_step", "collect", _step_since(b))):
            return False
        return _after(b) or _step_over(db.business(bid) or b, run)
    except Exception as e:
        events.emit("error", f"after the risk step: {type(e).__name__}: {e}"[:300], business_id=b.get("id"))
        return False


def _step_over(b: dict, run: dict) -> bool:
    from . import orchestrator
    bid = b["id"]
    if not is_step_run(run) or b.get("stage") != "collect" or not _meta(b).get(ADMIT_KEY) or not step_done(b) \
            or not refusal(b):
        return False
    if orchestrator.exit_check(b)[0] or orchestrator.main_active(bid):
        return False
    orchestrator.start_stage(b)
    return bool(orchestrator.main_active(bid)) or (db.business(bid) or b).get("status") != "running"


def _resume(bid: str, *, force: bool = False) -> None:
    """A proposal's count ended after the robot's run had (`after_step` kept the business at Collect data for it): decide now what that run's end would have."""
    try:
        from . import orchestrator
        with _lock:
            b = db.business(bid)
            if not b or not _meta(b).get("risk_step_waits"):
                return
            if counting(b) and not force:
                return
            mark = _meta(b)["risk_step_waits"]
            db.merge_meta(bid, risk_step_waits=None)
        if assessing(b):
            if b.get("started") and (b.get("status") == "running" or b.get("status") == "needs_user" and holding(b)) \
                    and not orchestrator.main_active(bid) and not orchestrator.deciding(bid):
                _settle(b)
            return
        if b.get("stage") != "collect" or not b.get("started") or b.get("status") != "running" \
                or orchestrator.main_active(bid) or orchestrator.deciding(bid):
            return
        if _after(b):
            return
        b = db.business(bid) or b
        ok, missing = orchestrator.exit_check(b)
        if ok:
            orchestrator.advance(b, str((mark or {}).get("summary") or ""))
        elif missing == GATE and step_due(b):
            queue_step(b)
        else:
            orchestrator.start_stage(b)
    except Exception as e:
        events.emit("error", f"after the risk proposal's count: {type(e).__name__}: {e}"[:300], business_id=bid)


def take_blocked(b: dict, explain: str, reason: str, *, retry: Any = None, waiting: bool = False) -> str | None:
    meta = _meta(b)
    kept: dict[str, Any] = {"explain": str(explain or "")[:2000], "at": time.time(), "stage": b.get("stage"),
                            "entered": _entered(b, b.get("stage") or ""),
                            "reason": str(reason or "").split(":", 1)[0].strip() or "waiting_data"}
    try:
        if retry:
            kept["retry"] = [float(retry[0]), str(retry[1])]
    except (TypeError, ValueError, IndexError):
        pass
    if waiting:
        kept["was"] = {k: meta.get(k) for k in WAIT_KEYS}
    if admission_waits(b):
        kept["admit"] = True
    db.merge_meta(b["id"], risk_step_blocked=kept)
    rid = queue_step(db.business(b["id"]) or b)
    if not rid:
        db.merge_meta(b["id"], risk_step_blocked=None)
    return rid



_OLD_SCORE = re.compile(r"family `([a-z_]+)` is not admitted for this business")
_OLD_REPORT = re.compile(r"family: “([a-z_]+)” is not admitted by this business's risk strategy")
_OLD_DECLARED = re.compile(r"\(“([^”]{1,80})”\): the signal family “([a-z_]+)” is not admitted by this business's "
                           r"risk strategy")
_OLD_ROWS = re.compile(r"of the signal family “([a-z_]+)”, which this business's risk strategy does not admit")
_OLD_ALL = re.compile(r"… in all: (\d+) rows? with errors, (\d+) of a family not admitted, (\d+) duplicates?")
_OLD_HEADS = ("reconstruction scores rejected:", "labels report rejected:")


def _is_script(ctx: dict | None) -> bool:
    """The caller is a scheduler's or monitor's script: its own header, or the scheduler's run."""
    try:
        if not ctx:
            return False
        if ctx.get("script"):
            return True
        return bool(ctx.get("run_id")) and _run(ctx["run_id"]).get("kind") == "scheduler"
    except Exception:
        return False


def _fam_words(fams: Any) -> str:
    names = [f"“{_clip(f, 40)}”" for f in fams or []]
    return " and ".join(names) if len(names) < 3 else ", ".join(names[:-1]) + " and " + names[-1]


def _stay_since(b: dict) -> float | None:
    """Since when a refusal counts for where the business stands: its entry into Collect data (the rebuild's own step back is none: `_entered_collect`) or into its first menu — None at any other place."""
    st = (b or {}).get("stage")
    if st == "collect":
        return _entered_collect(b)
    if st == FIRST and _first_menu(b):
        return _entered(b, FIRST)
    return None


def refusal(b: dict) -> dict | None:
    """The refusal on record for THIS stay (`_stay_since`) with the families that are still not admitted — None without one, for another stage or an earlier stay, and once every family it names is admitted."""
    try:
        rec = _meta(b).get(ADMIT_KEY)
        if not isinstance(rec, dict) or rec.get("stage") != b.get("stage"):
            return None
        since = _stay_since(b)
        if since is None or float(rec.get("at") or 0) < since:
            return None
        fams = [str(f) for f in rec.get("families") or [] if not admitted(b, str(f))]
        return {**rec, "families": fams} if fams else None
    except Exception:
        return None


def _seen(b: dict) -> dict[str, float]:
    """{family: when it was first refused} of the business's record."""
    rec = _meta(b).get(ADMIT_KEY)
    rec = rec if isinstance(rec, dict) else {}
    first = float(rec.get("first") or rec.get("at") or 0)
    if rec.get("families") and "seen" not in rec:
        first = min([first, *(told for filed, told, _named, _offered in _decisions(b["id"]) if filed >= first)])
    return {**{str(f): first for f in rec.get("families") or []}, **(rec.get("seen") or {})}


def _signals(options: Any) -> set[str]:
    """The signal families these options of a proposal would have in force."""
    return {str(f) for o in options or [] for f in ((o.get("levers") or {}).get("recon") or {}).get("signals") or []}


_TOLD = ("COALESCE((SELECT MAX(s.created_at) FROM runs s WHERE s.business_id=r.business_id AND s.title IN (?,?) AND "
         "s.created_at<=r.created_at), r.created_at)")


def _told_until(run: dict) -> float:
    """…of one run that works the step: a refusal of its own tells it of the family as its prompt would have."""
    r = db.q1(f"SELECT {_TOLD} AS told FROM runs r WHERE r.id=?", (STEP_TITLE, FIRST_STEP_TITLE, run["id"]))
    return float(r["told"])


def _decisions(bid: str) -> list[tuple[float, float, set[str], set[str]]]:
    out = []
    for p in db.q(f"SELECT p.doc, p.created_at, COALESCE({_TOLD}, p.created_at) AS told FROM risk_proposals p LEFT "
                  "JOIN runs r ON r.id=p.run_id WHERE p.business_id=? AND p.kind='setup' AND p.status IN "
                  f"({','.join('?' * len(DONE_STATUSES))}) ORDER BY p.id",
                  (STEP_TITLE, FIRST_STEP_TITLE, bid, *DONE_STATUSES)):
        doc = db.jload(p["doc"], {})
        filed = doc.get("filed") or {}
        out.append((float(p["created_at"]), float(p["told"]),
                    _signals([filed, *(filed.get("alternatives") or [])]), _signals(doc.get("options"))))
    return out


def _own_run(ctx: dict | None, b: dict) -> dict:
    """The caller's run when it works the risk step itself, else {}: a refusal tells it to propose the family."""
    run = _run((ctx or {}).get("run_id"))
    return run if run and (is_step_run(run) or in_step(run, b) or in_assess(run, b)) else {}


def _refused_now(b: dict, families: Any, own: dict | None = None) -> dict[str, float]:
    seen = _seen(b)
    if own:
        at = _told_until(own) if in_step(own, b) else float(own["created_at"])
        return {**seen, **{f: min(at, seen.get(f, at)) for f in families}}
    dropped: dict[str, float] = {}
    for filed, _told, named, offered in _decisions(b["id"]) if seen else []:
        dropped.update({f: 0.0 if f in offered else filed for f in named | offered})
    return {**seen, **{f: time.time() for f in families if f not in seen or dropped.get(f, 0.0) > seen[f]}}


def unjudged(b: dict) -> list[str]:
    try:
        seen = _seen(b) if _on() else {}
        if not seen:
            return []
        for filed, told, named, offered in _decisions(b["id"]):
            seen = {f: at for f, at in seen.items() if f not in offered and at > (filed if f in named else told)}
        lv = _risk().levers(b)
        return sorted(set(seen) - {*lv["recon"]["signals"], *lv["recon"]["withdrawn"]}) \
            if lv["mode"] != "low" and lv["recon"]["on"] else []
    except Exception:
        return []


def note_refused(b: dict, ctx: dict | None, *, families: Any, methods: Any = (), by: str = "",
                 only: bool = True) -> str:
    """`hcb recon score` or `hcb labels report` refused rows, or a method, of a signal family the risk strategy does not admit."""
    try:
        if not _on() or not (b or {}).get("id"):
            return ""
        now_refused = fams = sorted({str(f) for f in families or [] if str(f).strip()})
        if not fams:
            return ""
        bid, now = b["id"], time.time()
        cur = db.business(bid) or b
        meta = _meta(cur)
        out = ""
        if only and _is_script(ctx):
            try:
                last = float(meta.get(SAID_KEY) or 0)
            except (TypeError, ValueError):
                last = 0.0
            if now - last < SAID_EVERY_S:
                out = QUIET
            else:
                db.merge_meta(bid, **{SAID_KEY: now})
        since = _stay_since(cur)
        if since is None:
            return out
        old = meta.get(ADMIT_KEY)
        same = isinstance(old, dict) and old.get("stage") == cur.get("stage") and float(old.get("at") or 0) >= since
        mids = [_clip(m, 80) for m in dict.fromkeys(str(x).strip() for x in methods or []) if m]
        if same:
            fams = sorted({*fams, *(str(f) for f in old.get("families") or [])})
            mids = list(dict.fromkeys([*(str(m) for m in old.get("methods") or []), *mids]))
            if out == QUIET and fams == sorted(old.get("families") or []) and mids == list(old.get("methods") or []):
                return out
        rec: dict[str, Any] = {"at": now, "first": float(old.get("first") or old.get("at") or now) if same else now,
                               "families": fams, "methods": mids[:ADMIT_METHODS_MAX], "by": str(by or "")[:40],
                               "run_id": (ctx or {}).get("run_id") or None, "stage": cur.get("stage"),
                               "seen": _refused_now(cur, now_refused, _own_run(ctx, cur))}
        if same and old.get("told"):
            rec["told"] = old["told"]
        if not _is_script(ctx) and (ctx or {}).get("run_id") or same and old.get("robot"):
            rec["robot"] = True
        db.merge_meta(bid, **{ADMIT_KEY: rec})
        return out
    except Exception:
        return ""


def _admit_state(b: dict) -> tuple[str, dict]:
    st = b.get("stage")
    if st == "collect":
        if _step_open(b):
            return "waits", {}
        if counting(b):
            return "counting", {}
        since = _step_since(b)
    elif st == FIRST and _first_menu(b):
        if assessing(b):
            return "assessing", {}
        if counting(b):
            return "counting", {}
        a = _assess(b)
        since = float(a.get("at") or 0) if a.get("place") == FIRST and a.get("at") else _entered(b, FIRST)
    else:
        return "manual", {}
    for p in [] if unjudged(b) else _proposals(b["id"], since):
        if p["status"] == "asked":
            return "asked", {"tid": p.get("task_id"), "hold": st == "collect" and holding(b)}
        if p["status"] in ("answered", "applying"):
            return "kept", {}
        if p["status"] in ("applied", "refused"):
            return "assessed", {}
    if st == "collect" and required(b) and _spent(b, "risk_step", since):
        return "spent", {}
    return "manual", {}


def admit_next(b: dict, ctx: dict | None = None, by: str = "", family: str = "") -> str | None:
    try:
        if not (b or {}).get("id"):
            return None
        if not _on():
            return WORDS["next_off_recon" if by == "recon" else "next_off"]
        if _is_script(ctx):
            return WORDS["next_manual"]
        cur = db.business(b["id"]) or b
        if _own_run(ctx, cur):
            return WORDS["next_step_run"]
        if family:
            first = _refused_now(cur, [family])[family]
            cur = {**cur, "meta": {**_meta(cur), ADMIT_KEY: {"families": [family], "seen": {family: first}}}}
        state, f = _admit_state(cur)
        if state == "waits":
            return None
        if state in ("counting", "assessing"):
            return WORDS["next_counting"]
        if state == "asked":
            return WORDS["next_asked_hold" if f.get("hold") else "next_asked"].format(tid=f.get("tid") or "?")
        if state == "kept":
            return WORDS["next_kept"]
        if state in ("assessed", "spent"):
            return WORDS["next_" + state]
        return WORDS["next_manual"]
    except Exception:
        return None


def admission_waits(b: dict) -> dict | None:
    try:
        if not _on() or (b or {}).get("stage") != "collect" or not _meta(b).get(ADMIT_KEY):
            return None
        rec = refusal(b)
        if not rec or not _step_open(b):
            return None
        from . import labels
        rep = labels.latest(b["id"])
        if rep and float(rep.get("at") or 0) > float(rec.get("at") or 0):
            return None
        return rec
    except Exception:
        return None


def admission_gate(b: dict) -> bool:
    try:
        return bool(admission_waits(b)) or bool(refusal(b) and holding(b))
    except Exception:
        return False


def _only_admission(lines: list[str]) -> tuple[list[str], list[str]] | None:
    """The error lines of one refused command (an event's text after its head) → (families, method ids) when EVERY line is about a family that is not admitted; None when any other error stands beside them."""
    fams: list[str] = []
    mids: list[str] = []
    for ln in lines:
        ln = ln.strip()
        if not ln:
            continue
        m = _OLD_ALL.search(ln)
        if m:
            if int(m.group(1)) or int(m.group(3)):
                return None
            continue
        d = _OLD_DECLARED.search(ln)
        if d:
            mids.append(d.group(1))
            fams.append(d.group(2))
            continue
        got = _OLD_SCORE.search(ln) or _OLD_REPORT.search(ln) or _OLD_ROWS.search(ln)
        if not got:
            return None
        fams.append(got.group(1))
    return (sorted(set(fams)), list(dict.fromkeys(mids))) if fams else None


def _stored_refusal(b: dict, since: float, *, robot: bool = False) -> dict | None:
    from . import recon
    bid = b["id"]
    for r in db.q("SELECT text, ts, run_id FROM (SELECT id, kind, text, ts, run_id FROM events WHERE business_id=? "
                  "ORDER BY id DESC LIMIT ?) WHERE kind='error' AND ts>=? AND (text LIKE ? OR text LIKE ?) "
                  "ORDER BY id DESC LIMIT ?", (bid, STORED_EVENTS, float(since), _OLD_HEADS[0] + "%",
                                               _OLD_HEADS[1] + "%", 400 if robot else 20)):
        got = _only_admission(str(r.get("text") or "").split("\n")[1:])
        if got and all(f in recon.FAMILIES for f in got[0]):
            own = bool(r.get("run_id")) and _run(r["run_id"]).get("kind") not in (None, "scheduler")
            if robot and not own:
                continue
            return {"at": float(r.get("ts") or since), "families": got[0], "methods": got[1],
                    "run_id": r.get("run_id"), "source": "the event log", "robot": own}
    try:
        from . import labels
        st = labels.state(bid)
        text = str(st.get("last_error") or "")
        if text.startswith(_OLD_HEADS[1]) and float(st.get("updated_at") or 0) >= since:
            got = _only_admission(text.split("\n")[1:])
            if got and all(f in recon.FAMILIES for f in got[0]):
                return {"at": float(st.get("updated_at") or since), "families": got[0], "methods": got[1],
                        "run_id": None, "source": "the last refused labels report", "robot": True}
    except Exception:
        pass
    return None


def _evidence(b: dict) -> dict | None:
    if not _on() or (b or {}).get("stage") != "collect":
        return None
    if _meta(b).get(ADMIT_KEY):
        return admission_waits(b)
    if not _step_open(b):
        return None
    since = _entered_collect(b)
    from . import labels
    rep = labels.latest(b["id"])
    if rep and float(rep.get("at") or 0) >= since and labels.blocker(rep) != "method":
        return None
    got = _stored_refusal(b, since)
    if not got:
        return None
    fams = [f for f in got["families"] if not admitted(b, f)]
    if not fams or (rep and float(rep.get("at") or 0) > got["at"]):
        return None
    return {"at": got["at"], "first": got["at"], "families": fams, "methods": got["methods"][:ADMIT_METHODS_MAX],
            "by": "stored", "run_id": got.get("run_id"), "stage": "collect", "source": got["source"],
            **({"robot": True} if got.get("robot") else {})}


def discover(b: dict) -> dict | None:
    """`_evidence`, put on record when it came from stored state (a business the release before this one refused): from then on it is the recorded refusal like any other."""
    try:
        rec = _evidence(b)
        if rec and not _meta(b).get(ADMIT_KEY):
            db.merge_meta(b["id"], **{ADMIT_KEY: {k: v for k, v in rec.items() if k != "source"}})
        return rec
    except Exception:
        return None


def admission_takes(b: dict, run: dict) -> bool:
    """orchestrator.decide_after_main, BEFORE a main run's end at Collect data is judged — whatever it ended as (done, blocked for any reason, no word at all): True = decided here."""
    try:
        if not _on() or not (b or {}).get("id"):
            return False
        bid = b["id"]
        cur = db.business(bid) or b
        if cur.get("stage") != "collect" or not cur.get("started"):
            return False
        if not _meta(cur).get(ADMIT_KEY):
            if not discover(cur):
                return False
            cur = db.business(bid) or cur
        rec = admission_waits(cur)
        if not rec:
            return False
        if _kept_wait(cur) and (is_step_run(run) or _in_run(run, cur, "risk_step", "collect", _step_since(cur))):
            return False
        from . import orchestrator
        if (run or {}).get("signal") == "blocked" and orchestrator.run_question(bid, (run or {}).get("id")):
            return False
        kind = str((run or {}).get("signal_reason") or "").split(":", 1)[0].strip()
        waits = (run or {}).get("signal") == "blocked" and kind in WAIT_REASONS
        if waits:
            rid = take_blocked(cur, (run or {}).get("summary") or (run or {}).get("signal_reason") or "", kind,
                               retry=orchestrator.waiting_retry_at(cur, run))
        else:
            rid = queue_step(cur)
        if not rid:
            return False
        if (db.business(bid) or cur).get("status") != "running":
            orchestrator.set_status(bid, "running")
        events.emit("supervisor", WORDS["admit_wait_event" if waits else "admit_event"].format(
            families=_fam_words(rec["families"]), title=STEP_TITLE), business_id=bid, run_id=rid)
        return True
    except Exception as e:
        try:
            events.emit("error", f"a signal that waits for admission: {type(e).__name__}: {e}"[:300],
                        business_id=(b or {}).get("id"))
        except Exception:
            pass
        return False


def judge_note(b: dict) -> str | None:
    try:
        if _on() and (b or {}).get("stage") == "collect" and required(b):
            return WORDS["judge_note"]
    except Exception:
        pass
    return None


def _kept_out(b: dict) -> tuple[str, str] | None:
    if b.get("stage") != "collect":
        return None
    rec = refusal(b)
    if not rec:
        return None
    state, f = _admit_state(b)
    if state not in ADMIT_STATES_TOLD or rec.get("told") == state or f.get("hold"):
        return None
    return state, WORDS["kept_" + state].format(families=_fam_words(unjudged(b) or rec["families"]),
                                                tid=f.get("tid") or "?")


def kept_told(b: dict) -> None:
    try:
        cur = db.business(b["id"]) or b
        rec = _meta(cur).get(ADMIT_KEY)
        got = _kept_out(cur)
        if isinstance(rec, dict) and got:
            db.merge_meta(cur["id"], **{ADMIT_KEY: {**rec, "told": got[0]}})
    except Exception:
        pass


def _admit_context(b: dict) -> dict | None:
    left = unjudged(b)
    rec = {**_meta(b)[ADMIT_KEY], "families": left} if left else refusal(b)
    if not rec or not (_admit_state(b)[0] in ("waits", "assessing") or b.get("stage") == "monitor" and required(b)):
        return None
    from . import prompts
    out: dict[str, Any] = {"families": _fam_words(rec["families"]),
                           "methods": ", ".join(f"“{_clip(m, 60)}”" for m in (rec.get("methods") or [])[:8])}
    if not out["methods"]:
        out["where"] = "research/LABELS.md"
    q = db.q1("SELECT task_id FROM risk_proposals WHERE business_id=? AND kind='setup' AND status='asked' "
              "ORDER BY id DESC LIMIT 1", (b["id"],))
    if q and q["task_id"]:
        out["open"] = q["task_id"]
    row = paths(b["id"])
    if row:
        per = row["checks"].get("paths") if isinstance(row["checks"].get("paths"), dict) else {}
        lines, samples = [], []
        for p in (row["doc"].get("paths") or [])[:PATHS_MAX]:
            if not isinstance(p, dict):
                continue
            e = per.get(str(p.get("id"))) or {}
            bits = [f"family {_clip(p.get('family'), 20)}", f"verdict {_clip(p.get('verdict'), 20)}"]
            if e.get("scored"):
                bits.append(f"sample `{_clip(e.get('file'), 120)}`: {int(e.get('rows') or 0):,} rows, median "
                            f"match {e.get('median_match')}"
                            + (f", our share {e.get('share')}" if e.get("share") is not None else ""))
                if p.get("family") in rec["families"]:
                    samples.append(_clip(e.get("file"), 120))
            else:
                bits.append("unreadable" if e.get("unreadable") else "no scored sample")
            lines.append(("* " if p.get("family") in rec["families"] else "") + f"{_clip(p.get('id'), 40)} "
                         f"({_clip(p.get('field'), 60)}) — " + ", ".join(bits))
        out["paths"] = {"file": PATHS_FILE, "stage": prompts.STAGE_TITLES.get(row.get("stage"), row.get("stage") or ""),
                        "day": _risk().day_words(row.get("created_at")), "lines": lines}
        if samples:
            out["samples"] = list(dict.fromkeys(samples))
    return out


def _admit_tidy(bid: str) -> None:
    """A proposal was decided or the member answered: a record whose every family is admitted now is done with (the rebuild takes over)."""
    try:
        b = db.business(bid)
        rec = _meta(b or {}).get(ADMIT_KEY)
        if b and isinstance(rec, dict) and all(admitted(b, f) for f in _seen(b)):
            db.merge_meta(bid, **{ADMIT_KEY: None})
    except Exception:
        pass


def _admit_words(text: Any, fams: Any) -> bool:
    """A robot's blocked words about admitting a signal family (what the generic question repeated)."""
    low = " ".join(str(text or "").lower().split())
    if "risk" not in low:
        return False
    names = "|".join(re.escape(str(f).lower()) for f in fams or [] if str(f).strip())
    what = r"(?:signal|famil" + (f"|{names}" if names else "") + ")"
    return bool(re.search(r"\badmit\w*\b[^.;:!?]{0,40}\b" + what, low)
                or re.search(what + r"\w*\b[^.;:!?]{0,40}\b(?:not|never|un)\s*admit", low))


def _admit_question(q: dict | None, fams: Any) -> bool:
    """The supervisor's own question with NO options that only repeats such words — never any other question."""
    if not q or (q.get("created_by") or "") != "supervisor" or (q.get("ref") or "") or (q.get("category") or ""):
        return False
    if db.jload(q.get("options"), []) or str(q.get("title") or "").strip() != GENERIC_QUESTION:
        return False
    return _admit_words(q.get("body"), fams)


def _review_admission(b: dict, now: float, apply: bool) -> list[dict]:
    if not _on() or b.get("stage") != "collect" or not b.get("started"):
        return []
    st = b.get("status")
    if st not in ("needs_user", "running"):
        return []
    meta = _meta(b)
    since = _entered_collect(b)
    done = meta.get(REPAIR_KEY)
    if isinstance(done, dict) and float(done.get("entered") or 0) == since:
        return []
    from . import orchestrator
    bid = b["id"]
    if orchestrator.main_active(bid) or orchestrator.deciding(bid):
        return []
    rec = _evidence(b)
    if not rec:
        return []
    q = None
    if st == "needs_user":
        q = orchestrator.waited_question(bid) or orchestrator.open_main_question(bid)
        if q and not _admit_question(q, rec["families"]):
            return []
        if q and not rec.get("robot") and not _stored_refusal(b, since, robot=True):
            return []
        if not q and not _admit_words(orchestrator.status_reason_full(b) or b.get("status_reason"), rec["families"]):
            return []
    else:
        if meta.get("decision_pending") or float(meta.get("upstream_retry_at") or 0) > now \
                or orchestrator.active_runs(bid, ("main",)) or now - orchestrator.last_activity(b) < REPAIR_IDLE_S:
            return []
    rid = None
    if apply:
        if not meta.get(ADMIT_KEY):
            db.merge_meta(bid, **{ADMIT_KEY: {k: v for k, v in rec.items() if k != "source"}})
        rid = queue_step(db.business(bid) or b)
        if rid:
            if q:
                db.x("UPDATE tasks SET status='dismissed', answer=?, updated_at=? WHERE id=? AND status='open'",
                     (WORDS["review_admit_note"], db.now(), q["id"]))
                events.state(bid, "tasks")
            if st != "running":
                orchestrator.set_status(bid, "running")
            db.merge_meta(bid, **{REPAIR_KEY: {"entered": since, "at": now, "run_id": rid,
                                               "task": (q or {}).get("id")}})
            events.emit("supervisor", WORDS["repair_event"].format(
                families=_fam_words(rec["families"]), title=STEP_TITLE,
                question=f"; question #{q['id']} is put away" if q else ""), business_id=bid, run_id=rid)
    return [{"check": "risk_admission_waits", "problem": WORDS["review_admit"],
             "evidence": _clip(f"refused: {_fam_words(rec['families'])} ({rec.get('source') or 'on record'})"
                               + (f"; question #{q['id']} has no options" if q
                                  else f"; status “{st}”, no robot"), 300),
             "fix": WORDS["review_admit_fix"], "applied": bool(apply and rid)}]



NOTED = ("none", "spent", "applied")
VERDICT_WORDS = {"build": "usable", "hold": "kept for later", "reject": "rejected"}
OFF_WORDS = "the app's own assessments are switched off"
PAUSE_WORDS = "the business was paused"
REASON_WORDS = {"robot": "assess_later", "count": "busy_checking", "later": "assess_later",
                "question": "assess_question", "change": "assess_change", "fit": "assess_fit", "menu": "assess_menu",
                "run_off": "assess_run_off", "off": "assess_off_business", "limited": "assess_limited",
                "not_started": "assess_not_started", "archived": "archived"}


def _first_menu(b: dict | None) -> bool:
    """The business stands at its FIRST menu: stage First menu, never operated."""
    try:
        if not b or b.get("stage") != FIRST:
            return False
        from . import menus
        return not menus.operating(b)
    except Exception:
        return False


def assessing(b: dict | None) -> bool:
    a = _assess(b or {})
    return bool(a.get("queued_at")) and not a.get("done") and a.get("place") == FIRST and _first_menu(b)


def in_assess(run: dict | None, b: dict | None) -> bool:
    try:
        if not run or not b or run.get("kind") != "main" or not assessing(b):
            return False
        if _run_meta(run).get("member"):
            return False
        return float(run.get("created_at") or 0) >= float(_assess(b).get("queued_at") or 0) - 1
    except Exception:
        return False


def _side_meta(b: dict, which: str) -> dict:
    meta: dict[str, Any] = {"model_pin": MODEL, "risk_step": which}
    try:
        if _assess(b).get("by") == BY_BACKFILL:
            cap = float(_risk().CALIBRATION["backfill_run_credits"])
            if cap > 0:
                meta["cap_credits"] = cap
    except Exception:
        pass
    return meta


def _backfill_on() -> bool:
    try:
        part = _risk()._part("risk_backfill")
        return bool(part is not None and part.switched_on())
    except Exception:
        return False


def _budget_left(b: dict, a: dict) -> bool:
    if a.get("by") != BY_BACKFILL:
        return True
    try:
        n = (db.q1("SELECT COUNT(*) n FROM runs WHERE business_id=? AND kind='main' AND created_at>=? AND meta LIKE "
                   "'%\"risk_step\"%' AND meta NOT LIKE '%\"upstream_error\"%'",
                   (b["id"], float(a.get("at") or 0) - 1)) or {}).get("n") or 0
        return int(n) < int(_risk().CALIBRATION["backfill_runs_max"])
    except Exception:
        return False


def _app_off(a: dict) -> bool:
    """The request is the app's own and its switch is off (or the feature is): nothing more of it is queued."""
    return a.get("by") == BY_BACKFILL and not _backfill_on()


def _other_flight(bid: str) -> bool:
    try:
        for r in db.q("SELECT b.meta FROM runs r JOIN businesses b ON b.id=r.business_id WHERE r.kind='main' AND "
                      "r.status IN ('queued','running') AND r.business_id<>? AND r.meta LIKE '%\"risk_step\"%'",
                      (str(bid),)):
            a = (db.jload(r.get("meta"), {}) or {}).get("risk_assess") if isinstance(r.get("meta"), str) \
                else (r.get("meta") or {}).get("risk_assess")
            if isinstance(a, dict) and a.get("by") == BY_BACKFILL and a.get("queued_at") and not a.get("done"):
                return True
    except Exception:
        pass
    return False


def _go_on(b: dict, a: dict) -> None:
    if _app_off(a):
        _settle(b, "stopped", err=OFF_WORDS)
    elif not _queue_phase(b, a):
        _settle(b, "spent")


def outcomes_state(b: dict) -> dict:
    """What the newest STORED labels report says about the outcomes (never a table read): {report: bool, blocker, labelled: int | None (None: no count that can be read), floor, below: bool}."""
    from . import fit_window, labels
    rep = labels.latest(b["id"])
    lab = labels._labelled(((rep or {}).get("doc") or {}).get("counts")) if rep else None
    floor = int(fit_window.LABELLED_ONE_QTY_MIN)
    un = ((rep or {}).get("doc") or {}).get("unlabeled")
    bl = (un if isinstance(un, dict) else {}).get("blocker")
    below = lab is not None and lab < floor
    return {"report": bool(rep), "blocker": bl if bl in labels.BLOCKERS and below else None, "labelled": lab,
            "floor": floor, "below": below}


def _needs_paths(b: dict) -> bool:
    """A first menu with no accepted outcome-paths document and no usable outcomes: the paths are searched first."""
    try:
        if not _first_menu(b) or paths(b["id"]) is not None:
            return False
        st = outcomes_state(b)
        return not st["report"] or st["labelled"] is None or st["below"]
    except Exception:
        return True


def _robot_beside(b: dict) -> bool:
    from . import orchestrator
    bid = b["id"]
    if any((r.get("role") or "") not in SIDE_OK_ROLES for r in orchestrator.active_runs(bid, ("subtask", "publish"))):
        return True
    try:
        from . import p34_context
        if p34_context.model_wait(b):
            return True
    except Exception:
        pass
    if (_meta(b).get("senior_prefit") or {}).get("state") in ("reviewing", "feedback"):
        return True
    try:
        from . import investigation
        inv = investigation.open_one(bid)
        if inv and inv.get("status") == "running" and inv.get("first_menu"):
            return True
    except Exception:
        pass
    return False


def _place_reason(b: dict) -> tuple[str, dict]:
    from . import orchestrator
    bid = b["id"]
    if not b.get("started"):
        return "not_started", {}
    st = b.get("status")
    if st == "archived":
        return "archived", {}
    if st in ("paused", "budget", "resources"):
        return "off", {}
    if st == "limited":
        return "limited", {}
    if st in ("needs_user", "escalated"):
        q = orchestrator.open_main_question(bid) or {}
        return "question", {"title": _clip(q.get("title") or b.get("status_reason") or "its question", 120)}
    if st not in ("running", "idle", "waiting_data"):
        return "later", {}
    if orchestrator.main_active(bid) or orchestrator.deciding(bid):
        return "robot", {}
    if counting(b):
        return "count", {}
    if b.get("stage") in ("collect", "monitor"):
        return "", {}
    if not _first_menu(b):
        return "later", {}
    from . import business_change, flags, menus
    c = business_change.active(bid)
    if c:
        return "change", {"seq": c.get("seq")}
    if not flags.run_on(b):
        return "run_off", {}
    if orchestrator._fit_lock(bid).locked() or orchestrator._pending_fit(b, with_result=False) \
            or orchestrator.holds_business(orchestrator.latest_fit(bid, with_result=False)):
        return "fit", {}
    m = menus.current(bid)
    if m and m.get("status") != "assembling":
        return "menu", {}
    if _robot_beside(b):
        return "robot", {}
    return "", {}


def reason_words(key: str, fields: dict | None = None) -> str:
    try:
        return WORDS[REASON_WORDS.get(key, "assess_later")].format(**(fields or {}))
    except (KeyError, IndexError):
        return WORDS["assess_later"]


def queue_assess_paths(b: dict) -> str | None:
    from . import orchestrator, prompts
    bid = b["id"]
    act = orchestrator.main_active(bid)
    if act:
        return act["id"]
    a = _assess(db.business(bid) or b)
    n = int(a.get("paths_n") or 0)
    if not a or n >= STEP_RUNS_MAX:
        return None
    db.merge_meta(bid, risk_assess={**a, "paths_n": n + 1})
    b = db.business(bid) or b
    rid = orchestrator.queue_main(b, prompts.paths_step_prompt(b, orchestrator.stage_context(b), assess=True,
                                                               again=n > 0),
                                  title=FIRST_PATHS_TITLE, meta=_side_meta(b, "paths"), runtime="hyperc")
    if not rid:
        db.merge_meta(bid, risk_assess={**_assess(db.business(bid) or b), "paths_n": n})
        return None
    events.emit("supervisor", "the business waits for outcomes: the robot looks for every way to learn what the deals "
                              f"earned, in a run of its own (“{FIRST_PATHS_TITLE}”), before it assesses the risk strategy",
                business_id=bid, run_id=rid)
    events.state(bid, "risk")
    return rid


def _queue_phase(b: dict, a: dict) -> str | None:
    """The next run of an assessment at a first menu: the paths search while no document is accepted, else the step run."""
    bid = b["id"]
    if not _budget_left(b, a):
        return None
    phase = "paths" if a.get("phase") == "paths" and paths(bid) is None else "strategy"
    if phase == "paths":
        rid = queue_assess_paths(b)
    else:
        if _spent(b, "risk_step", _step_since(b)):
            return None
        rid = queue_step(b)
    if rid:
        cur = _assess(db.business(bid) or b)
        db.merge_meta(bid, risk_assess={**cur, "run_id": rid, "phase": phase})
    return rid


def _restore(b: dict, kept: dict) -> bool:
    from . import orchestrator
    bid = b["id"]
    was = kept.get("was")
    upd: dict[str, Any] = {}
    if isinstance(was, dict):
        orchestrator.set_status(bid, "waiting_data", str(kept.get("explain") or ""))
        upd = {k: was.get(k) for k in WAIT_KEYS}
    elif kept.get("status") == "idle":
        orchestrator.set_status(bid, "idle", str(kept.get("explain") or ""))
    elif kept.get("status") == "running":
        orchestrator.set_status(bid, "running", str(kept.get("explain") or ""))
    else:
        return False
    if kept.get("status_at") is not None:
        upd["status_at"] = kept["status_at"]
    if upd:
        db.merge_meta(bid, **upd)
    return True


def _outcome(props: list[dict], how: str = "") -> str:
    done = [p for p in props or [] if p.get("status") in DONE_STATUSES]
    if not done:
        return how or "none"
    st = done[0]["status"]
    if st == "asked":
        return "asked"
    if st in ("answered", "applying"):
        return "answered"
    if st == "applied":
        row = _proposal_row(done[0]["id"]) or {}
        return "applied" if ((row.get("checks") or {}).get("result") or {}).get("applied") else "none"
    return "none"


def _scored_paths(bid: str) -> list[dict]:
    """The paths of the newest accepted document as the app scored them: [{id, verdict, match | None, unreadable}] (at most PATHS_MAX)."""
    row = paths(bid)
    if not row:
        return []
    per = row["checks"].get("paths") if isinstance(row["checks"].get("paths"), dict) else {}
    out = []
    for p in (row["doc"].get("paths") or [])[:PATHS_MAX]:
        if not isinstance(p, dict):
            continue
        e = per.get(str(p.get("id"))) or {}
        out.append({"id": str(p.get("id"))[:40], "name": _clip(p.get("field") or p.get("id"), 60),
                    "verdict": p.get("verdict") if p.get("verdict") in VERDICTS else "",
                    "match": e.get("median_match") if e.get("scored") else None,
                    "unreadable": bool(e.get("unreadable"))})
    names = [o["name"] for o in out]
    for o in out:
        if names.count(o["name"]) > 1:
            o["name"] = f"{o['name']} · {o['id']}"
    return out


def _note_nothing(b: dict, outcome: str = "none") -> str:
    try:
        risk = _risk()
        bid = b["id"]
        now = time.time()
        ps = _scored_paths(bid)
        words = []
        for p in ps:
            name, verdict = p.get("name") or p["id"], VERDICT_WORDS.get(p["verdict"], "not judged")
            if p["unreadable"]:
                words.append(WORDS["path_unreadable"].format(id=name))
            elif p["match"] is not None:
                words.append(WORDS["path_scored"].format(id=name, match=f"{float(p['match']):g}", verdict=verdict))
            else:
                words.append(WORDS["path_unscored"].format(id=name, verdict=verdict))
        said = WORDS["nothing_spent" if outcome == "spent" else "nothing_found"].format(day=risk.day_words(now)) + (
            WORDS["nothing_paths"].format(paths=", ".join(words)) if words else WORDS["nothing_no_paths"])
        if _assess(b).get("by") == BY_BACKFILL:
            said += " " + WORDS["asked_by_app"]
        from . import risk_journal
        risk_journal.add(b, version_id=None, prev_version_id=None, who_kind="robot", who="the risk strategy step",
                         lever="assessment", frm=None, to=None, direction="other", cause="assess",
                         evidence=said, verdict="did_not_help")
        db.merge_meta(bid, risk_noted={"at": now, "said": said, "outcome": outcome})
        return said
    except Exception as e:
        try:
            events.emit("error", f"the assessment's note could not be kept: {type(e).__name__}: {e}"[:300],
                        business_id=(b or {}).get("id"))
        except Exception:
            pass
        return ""


def note_line(b: dict) -> str:
    n = _meta(b).get("risk_noted")
    said = str(n.get("said") or "") if isinstance(n, dict) else ""
    a = _assess(b)
    if a.get("by") == BY_BACKFILL and (a.get("queued_at") or a.get("done")) and WORDS["asked_by_app"] not in said:
        said = (said + " " + WORDS["asked_by_app"]).strip()
    return said


def _mark_done(b: dict, a: dict, outcome: str, props: list[dict] | None = None, *, hold: bool = False,
               err: str = "", said: str = "") -> None:
    """Close the request: `done` = {at, outcome, run_id, proposal_id, paths, …}; `queued_at` and `phase` go."""
    bid = b["id"]
    done: dict[str, Any] = {"at": time.time(), "outcome": outcome, "run_id": a.get("run_id"),
                            "proposal_id": next((p["id"] for p in props or [] if p.get("status") in DONE_STATUSES),
                                                None),
                            "paths": _scored_paths(bid)}
    if hold:
        done["hold"] = True
    if err:
        done["error"] = _clip(err, 200)
    if said:
        done["said"] = said
    new = {k: v for k, v in a.items() if k not in ("queued_at", "phase", "done")}
    upd: dict[str, Any] = {"risk_assess": {**new, "done": done}}
    if done["proposal_id"] is None:
        try:
            upd["risk_step"] = {"entered": _step_since(b), "n": STEP_RUNS_MAX, "at": time.time()}
        except Exception:
            pass
    db.merge_meta(bid, **upd)


def _side_hold_gone(meta: dict) -> dict:
    """A side run that waited for RUN (flags.hold) is not replayed once its assessment ended."""
    hold = meta.get("run_hold")
    run = hold.get("run") if isinstance(hold, dict) else None
    if isinstance(run, dict) and _base_title({"title": run.get("title")}) in (PATHS_TITLE, STEP_TITLE,
                                                                                 FIRST_PATHS_TITLE, FIRST_STEP_TITLE):
        return {"run_hold": None}
    return {}


def _settle(b: dict, how: str = "", *, err: str = "", released: bool = False) -> str:
    """THE end of an assessment at a first menu → its outcome."""
    from . import business_change, orchestrator
    bid = b["id"]
    with _lock:
        b = db.business(bid) or b
        a, meta = _assess(b), _meta(b)
        kept = meta.get("risk_step_blocked")
        kept = kept if isinstance(kept, dict) and kept.get("stage") == FIRST and b.get("stage") == FIRST else None
        mine = bool(a.get("queued_at") or a.get("done"))
        props = _proposals(bid, float(a.get("at") or 0)) if mine else []
        if not released and holding(b):
            orchestrator.set_status(bid, "needs_user", WORDS["hold_reason"])
            if mine:
                _mark_done(b, a, "asked", props, hold=True)
            events.state(bid, "risk")
            return "asked"
        c = change_of(bid)
        owed = None
        try:
            owed = unbuilt(b) if b.get("risk_brief") else None
        except Exception:
            owed = None
        outcome = "rebuild" if (c or owed) else _outcome(props, how)
        if kept:
            _restore(b, kept)
        db.merge_meta(bid, risk_step_blocked=None, risk_step_waits=None, **_side_hold_gone(meta),
                      **(dict(orchestrator.OUTAGE_OVER) if meta.get("upstream_retry_at") else {}))
        said = ""
        if outcome in NOTED and b.get("status") != "archived":
            said = _note_nothing(db.business(bid) or b, outcome)
        elif meta.get("risk_noted"):
            db.merge_meta(bid, risk_noted=None)
        if mine:
            _mark_done(db.business(bid) or b, a, outcome, props, err=err, said=said)
    try:
        if outcome == "rebuild":
            events.emit("supervisor", WORDS["settle_rebuild"], business_id=bid)
            if c and c.get("status") == "waiting":
                business_change._ticked.pop(bid, None)
                if not orchestrator.deciding(bid):
                    business_change.try_start(business_change.get(c["id"]))
        elif outcome == "spent":
            events.emit("supervisor", WORDS["settle_spent"], business_id=bid)
        elif outcome == "failed":
            events.emit("supervisor", WORDS["settle_failed"].format(err=_clip(err, 200) or "its runs ended in errors"),
                        business_id=bid)
        elif outcome == "stopped":
            events.emit("supervisor", WORDS["settle_stopped"].format(why=_clip(err, 200) or "nothing may run there"),
                        business_id=bid)
        elif kept and isinstance(kept.get("was"), dict):
            events.emit("supervisor", WORDS["wait_again"], business_id=bid)
    except Exception as e:
        events.emit("error", f"after the assessment: {type(e).__name__}: {e}"[:300], business_id=bid)
    events.state(bid, "risk")
    return outcome


def _close(b: dict, how: str = "moved", *, err: str = "") -> str:
    bid = b["id"]
    with _lock:
        b = db.business(bid) or b
        a, meta = _assess(b), _meta(b)
        if not a or a.get("done"):
            return ""
        props = _proposals(bid, float(a.get("at") or 0))
        c = change_of(bid)
        outcome = "rebuild" if c and c.get("status") == "running" else _outcome(props, how)
        db.merge_meta(bid, risk_step_blocked=None, risk_step_waits=None, **_side_hold_gone(meta))
        _mark_done(db.business(bid) or b, a, outcome, props, err=err)
    if outcome == "moved":
        events.emit("supervisor", WORDS["settle_moved"], business_id=bid)
    events.state(bid, "risk")
    return outcome


def on_replaced(bid: str) -> None:
    try:
        b = db.business(bid)
        if b and _assess(b).get("queued_at") and assessing(b):
            _close(b, "moved")
    except Exception:
        pass


def after_assess(b: dict, run: dict, *, failed: bool = False, retrying: bool = False) -> bool:
    ours = False
    try:
        bid = b["id"]
        b = db.business(bid) or b
        a = _assess(b)
        if a.get("queued_at") and not a.get("done") and a.get("by") == BY_BACKFILL and a.get("place") == "collect" \
                and b.get("stage") == "collect" and (failed or retrying):
            return _after_app_collect(b, a, run, failed=failed)
        if not a.get("queued_at") or a.get("done") or a.get("place") != FIRST or not _first_menu(b):
            return False
        if (run or {}).get("kind") != "main" or \
                float(run.get("created_at") or 0) < float(a.get("queued_at") or 0) - 1:
            return False
        if _run_meta(run).get("member"):
            _close(b, "moved")
            return False
        ours = True
        if retrying:
            if _app_off(a):
                _settle(b, "stopped", err=OFF_WORDS)
                return True
            if _budget_left(b, a):
                return False
            _settle(b, "spent")
            return True
        if failed:
            _settle(b, "failed", err=str(run.get("error") or "its last run was interrupted")[:200])
            return True
        if a.get("phase") == "paths" and paths(bid) is None:
            _go_on(b, a)
            return True
        if a.get("phase") == "paths":
            a = {**a, "phase": "strategy"}
            db.merge_meta(bid, risk_assess=a)
            b = db.business(bid) or b
        with _lock:
            if counting(b):
                db.merge_meta(bid, risk_step_waits={"at": time.time(), "run_id": run.get("id"),
                                                    "summary": str(run.get("summary") or "")[:300]})
                events.emit("supervisor", WORDS["count_waits"].replace("at Collect data", "where it is"),
                            business_id=bid, run_id=run.get("id"))
                return True
        if any(p["status"] in DONE_STATUSES for p in _proposals(bid, float(a.get("at") or 0))) or holding(b):
            _settle(b)
            return True
        _go_on(b, a)
        return True
    except Exception as e:
        events.emit("error", f"after the assessment's run: {type(e).__name__}: {e}"[:300], business_id=b.get("id"))
        return ours


def _end_app_collect(b: dict, a: dict, outcome: str, err: str = "", *, restore: bool = True) -> bool:
    from . import orchestrator
    bid = b["id"]
    with _lock:
        b = db.business(bid) or b
        kept = _kept_wait(b)
        db.merge_meta(bid, risk_step_blocked=None, risk_step_waits=None,
                      **(dict(orchestrator.OUTAGE_OVER) if _meta(b).get("upstream_retry_at") else {}))
        back = bool(kept) and restore
        if back:
            _back_to_wait(db.business(bid) or b, kept)
        _mark_done(db.business(bid) or b, a, outcome, err=err)
    key = {"failed": "settle_failed", "spent": "settle_spent"}.get(outcome, "settle_stopped")
    events.emit("supervisor", WORDS[key].format(err=_clip(err, 200) or "its runs ended in errors",
                                                why=_clip(err, 200) or "nothing may run there"), business_id=bid)
    events.state(bid, "risk")
    return back


def _after_app_collect(b: dict, a: dict, run: dict, *, failed: bool) -> bool:
    if not (is_step_run(run) or _in_run(run, b, "risk_step", "collect", _step_since(b))):
        return False
    if _run_meta(run).get("member"):
        return False
    if failed:
        return _end_app_collect(b, a, "failed", str(run.get("error") or "its last run was interrupted")[:200])
    if _app_off(a):
        return _end_app_collect(b, a, "stopped", OFF_WORDS)
    if _budget_left(b, a):
        return False
    return _end_app_collect(b, a, "spent")


def _tick_first(cur: dict, a: dict) -> None:
    from . import orchestrator
    bid = cur["id"]
    if not _first_menu(cur):
        _close(cur, "moved")
        return
    act = orchestrator.main_active(bid)
    if act:
        if _run_meta(act).get("member"):
            _close(cur, "moved")
        return
    if orchestrator.deciding(bid) or counting(cur) or _meta(cur).get("risk_step_waits"):
        return
    st = cur.get("status")
    if st == "paused" and a.get("by") == BY_BACKFILL:
        _close(cur, "stopped", err=PAUSE_WORDS)
        return
    if st in ("paused", "archived", "budget", "resources", "limited", "escalated") or not cur.get("started"):
        return
    if st == "needs_user":
        if holding(cur):
            _settle(cur)
        return
    if st == "running" and _meta(cur).get("upstream_retry_at"):
        return
    if st == "waiting_data":
        _close(cur, "moved")
        return
    if any(p["status"] in DONE_STATUSES for p in _proposals(bid, float(a.get("at") or 0))) or holding(cur):
        _settle(cur)
        return
    key, _f = _place_reason(cur)
    if key in ("robot", "count"):
        return
    if key == "change":
        _settle(cur)
        return
    if key:
        _settle(cur, "stopped", err=reason_words(key, _f))
        return
    if a.get("by") == BY_BACKFILL and not _app_off(a) and _other_flight(bid):
        return
    _go_on(cur, a)


def continue_words(b: dict) -> str | None:
    try:
        cur = db.business(b["id"]) or b
        if not assessing(cur):
            return None
        _tick_first(cur, _assess(cur))
        return "the assessment of the risk strategy goes on — its end puts the business back where it stood"
    except Exception:
        return None


def _tick_app(cur: dict, a: dict) -> None:
    from . import orchestrator
    bid = cur["id"]
    if _side_active(bid) or counting(cur) or orchestrator.main_active(bid) and a.get("place") == cur.get("stage"):
        return
    if orchestrator.deciding(bid):
        return
    props = _proposals(bid, float(a.get("at") or 0))
    st = cur.get("status")
    if any(p["status"] in DONE_STATUSES for p in props):
        _mark_done(cur, a, _outcome(props))
    elif a.get("place") and a.get("place") != cur.get("stage"):
        _mark_done(cur, a, "moved")
    elif st == "paused":
        _end_app_collect(cur, a, "stopped", PAUSE_WORDS, restore=False)
    elif st not in ("running", "idle", "waiting_data") or props or orchestrator.main_active(bid) \
            or _meta(cur).get("upstream_retry_at"):
        return
    elif _app_off(a):
        _end_app_collect(cur, a, "stopped", OFF_WORDS)
    else:
        _end_app_collect(cur, a, "spent" if _spent(cur, "risk_step", _step_since(cur)) else "stopped",
                         "" if _spent(cur, "risk_step", _step_since(cur)) else "its run ended with no proposal")


def rollback_prep(b: dict, apply: bool) -> dict | None:
    from . import codex_runner, orchestrator
    bid = b["id"]
    a, meta = _assess(b), _meta(b)
    kept = meta.get("risk_step_blocked")
    first = bool(a.get("queued_at")) and not a.get("done") and a.get("place") == FIRST
    stray = isinstance(kept, dict) and kept.get("stage") == FIRST
    if stray and not first and (a.get("done") or {}).get("hold") and holding(b):
        stray = False
    never = a.get("by") == BY_BACKFILL and not a.get("queued_at") and not a.get("done")
    if not (first or stray or never):
        return None
    out = {"assessment": "ended" if first or stray else "removed"}
    if not apply:
        return out
    if first or stray:
        for r in orchestrator.active_runs(bid, ("main",)):
            if is_paths_run(r) or is_step_run(r) or in_assess(r, b):
                codex_runner.stop(r["id"], "an older release takes over: the assessment ends")
        cur = db.business(bid) or b
        own = cur.get("status") == "needs_user" and orchestrator.waited_question(bid)
        if cur.get("stage") == FIRST and not own \
                and cur.get("status") in ("running", "idle", "needs_user", "waiting_data"):
            _settle(cur, "stopped", err="an older release takes over", released=True)
        else:
            _close(cur, "stopped")
    if never:
        db.merge_meta(bid, risk_assess=None)
    return out



def _text(errs: list[str], v: Any, name: str, lo: int, hi: int, *, required_: bool = True) -> str:
    if v is None or v == "":
        if required_ and lo > 0:
            errs.append(f"{name}: {lo} to {hi} characters")
        return ""
    if not isinstance(v, str) or CONTROL_RE.search(v):
        errs.append(f"{name}: plain text")
        return ""
    s = v.strip()
    if not lo <= len(s) <= hi:
        errs.append(f"{name}: {lo} to {hi} characters ({len(s)})")
    return s


def _unknown(errs: list[str], d: dict, allowed: tuple, name: str) -> None:
    for k in sorted(set(d) - set(allowed)):
        errs.append(f"{name}{k}: unknown key (allowed: {', '.join(allowed)})")


def _num01(v: Any) -> float | None:
    if isinstance(v, bool) or not isinstance(v, (int, float)) or not 0 <= float(v) <= 1:
        return None
    return float(v)


def _rescore(folder: Any, rel: str) -> tuple[dict | None, str]:
    from . import recon
    why = recon.path_refusal(folder, rel, None, sample=True)
    if why:
        return None, why
    res = recon.score_file(folder, rel, None, sample=True, admitted=tuple(recon.FAMILIES))
    if res.get("errors"):
        return None, "; ".join(str(e) for e in res["errors"][:3])
    mt = res.get("match") or {}
    comp = res.get("competition") if isinstance(res.get("competition"), dict) else {}
    total = comp.get("total") if isinstance(comp.get("total"), dict) else {}
    share = total.get("share")
    share = float(share) if isinstance(share, (int, float)) and not isinstance(share, bool) and share == share \
        else None
    return {"rows": int(res.get("rows") or 0), "median_match": mt.get("p50"), "share": share,
            "by_family": res.get("by_family") or {}}, ""


def validate_paths(doc: Any, *, folder: Any, stage: str, b: dict | None = None) -> tuple[list[str], list[str]]:
    """(errors, warnings) of an outcome paths document — every error at once."""
    errs, warns, _checks = _validate_paths(doc, folder=folder, stage=stage, b=b)
    return errs, warns


def _validate_paths(doc: Any, *, folder: Any, stage: str, b: dict | None = None) -> tuple[list[str], list[str], dict]:
    from . import recon
    risk = _risk()
    errs: list[str] = []
    warns: list[str] = []
    checks: dict[str, Any] = {"paths": {}, "n": 0, "counted": 0, "found": False}
    if not isinstance(doc, dict):
        return ["the document must be a JSON object (`hcb risk schema` prints the format)"], [], checks
    _unknown(errs, doc, ("searched", "realised_source", "paths", "fewer_why", "reference_sets"), "")
    _text(errs, doc.get("searched"), "searched", 20, 2000)
    rs = doc.get("realised_source")
    found = False
    now_n: int | None = None
    if not isinstance(rs, dict) or not isinstance(rs.get("found"), bool):
        errs.append("realised_source: {found: true | false, what, why_not, outcomes_now, counted}")
    else:
        _unknown(errs, rs, ("found", "what", "why_not", "outcomes_now", "counted"), "realised_source.")
        found = rs["found"]
        _text(errs, rs.get("what"), "realised_source.what", 3 if found else 0, 300, required_=found)
        _text(errs, rs.get("why_not"), "realised_source.why_not", 0 if found else 10, 600, required_=not found)
        if rs.get("outcomes_now") is not None:
            if isinstance(rs["outcomes_now"], bool) or not isinstance(rs["outcomes_now"], int) \
                    or rs["outcomes_now"] < 0:
                errs.append(WORDS["paths_now"])
            else:
                now_n = int(rs["outcomes_now"])
        _text(errs, rs.get("counted"), "realised_source.counted", 10 if found and now_n else 0, 300,
              required_=bool(found and now_n))
    present = bool(found and now_n)
    checks["found"] = found
    if found:
        checks["present"] = present
    ps = doc.get("paths", [])
    if not isinstance(ps, list):
        errs.append("paths: a list")
        ps = []
    elif len(ps) > PATHS_MAX:
        errs.append(f"paths: at most {PATHS_MAX}")
    need = int(risk.CALIBRATION["paths_sample_rows_min"])
    seen: set[str] = set()
    for i, p in enumerate(ps[:PATHS_MAX]):
        name = f"paths[{i}]"
        if not isinstance(p, dict):
            errs.append(f"{name}: an object")
            continue
        _unknown(errs, p, PATH_KEYS, name + ".")
        pid = p.get("id")
        if not isinstance(pid, str) or not PATH_ID.match(pid):
            errs.append(f"{name}.id: 1-40 characters a-z 0-9 . _ - starting with a letter or digit")
            pid = f"#{i}"
        elif pid in seen:
            errs.append(f"{name}.id: “{pid}” is named twice")
        seen.add(pid)
        _text(errs, p.get("field"), f"{name}.field", 2, 200)
        _text(errs, p.get("source"), f"{name}.source", 2, 300)
        if p.get("family") not in recon.FAMILIES:
            errs.append(f"{name}.family: one of {', '.join(recon.FAMILIES)}")
        _text(errs, p.get("mechanism"), f"{name}.mechanism", 10, 600)
        if p.get("errs") not in ERRS:
            errs.append(f"{name}.errs: {' | '.join(ERRS)}")
        _text(errs, p.get("errs_how"), f"{name}.errs_how", 0, 300, required_=False)
        _text(errs, p.get("falsify"), f"{name}.falsify", 0, 300, required_=False)
        if p.get("verdict") not in VERDICTS:
            errs.append(f"{name}.verdict: {' | '.join(VERDICTS)}")
        why = _text(errs, p.get("why"), f"{name}.why", 3, 600)
        if "unreadable" in p and not isinstance(p["unreadable"], bool):
            errs.append(f"{name}.unreadable: true or false")
        unreadable = p.get("unreadable") is True
        if unreadable and (p.get("verdict") != "reject" or len(why) < 40):
            errs.append(f"{name}.unreadable: only a `reject` path, with `why` of 40 characters or more saying why "
                        "the field cannot be read")
            unreadable = False
        entry: dict[str, Any] = {"scored": False, "unreadable": unreadable}
        smp = p.get("sample")
        if smp is not None:
            if not isinstance(smp, dict) or not isinstance(smp.get("file"), str) or not smp["file"].strip():
                errs.append(f"{name}.sample: {{file, rows, median_match, share}}")
            else:
                _unknown(errs, {k: v for k, v in smp.items() if k not in SAMPLE_OLD_KEYS}, SAMPLE_KEYS,
                         f"{name}.sample.")
                got, why_not = _rescore(folder, smp["file"].strip()) if folder else (None, "no business folder")
                if got is None:
                    errs.append(f"{name}.sample.file: {why_not}")
                elif got["rows"] < need:
                    errs.append(f"{name}.sample: {got['rows']} scored row{_plural(got['rows'])} — at least {need}")
                else:
                    bad = False
                    keys = ["median_match"] + (["share"] if smp.get("share") is not None
                                               and got.get("share") is not None else [])
                    for k in keys:
                        said, mine = _num01(smp.get(k)), got.get(k)
                        if said is None or mine is None or abs(said - float(mine)) > 0.05 + 1e-9:
                            errs.append(f"{name}.sample.{k}: you filed {smp.get(k)!r}, the app scores the file at "
                                        f"{mine!r} — file the app's number (`hcb recon score --in "
                                        f"{smp['file'].strip()} --sample`)")
                            bad = True
                    entry.update(scored=not bad, **{k: got[k] for k in ("rows", "median_match", "share")},
                                 file=smp["file"].strip())
        elif not unreadable and stage == "discover" and p.get("verdict") != "reject":
            warns.append(f"{name} (“{pid}”) has no scored sample yet — score one at Collect data (`hcb recon score "
                         "--sample`) and file the document again")
        checks["paths"][pid] = entry
    checks["n"] = len(checks["paths"])
    checks["counted"] = sum(1 for e in checks["paths"].values() if e["scored"] or e["unreadable"])
    fw = doc.get("fewer_why")
    fewer = _text(errs, fw, "fewer_why", 40, 600, required_=False) if fw not in (None, "") else ""
    if not present and isinstance(doc.get("paths", []), list):
        least = int(risk.CALIBRATION["paths_min"])
        if len(ps) < least and len(fewer) < 40:
            if found:
                errs.append(WORDS["paths_future"].format(said="0" if now_n == 0 else "not stated", least=least))
            else:
                errs.append(f"paths: no source of realised outcomes was found, so at least {least} candidate fields "
                            "— or `fewer_why` (40 characters or more) saying why fewer exist")
    checks["fewer_why"] = fewer
    sets = doc.get("reference_sets", [])
    if not isinstance(sets, list) or len(sets) > REFSETS_MAX:
        errs.append(f"reference_sets: a list of at most {REFSETS_MAX}")
        sets = []
    for i, s in enumerate(sets):
        name = f"reference_sets[{i}]"
        if not isinstance(s, dict):
            errs.append(f"{name}: an object")
            continue
        _unknown(errs, s, ("id", "source", "title", "check", "verdict", "price"), name + ".")
        if not isinstance(s.get("id"), str) or not 1 <= len(s["id"].strip()) <= 80:
            errs.append(f"{name}.id: 1 to 80 characters")
        if s.get("source") not in REF_SOURCES:
            errs.append(f"{name}.source: {' | '.join(REF_SOURCES)}")
        if s.get("verdict") not in REF_VERDICTS:
            errs.append(f"{name}.verdict: {' | '.join(REF_VERDICTS)}")
        if "check" in s and not isinstance(s["check"], dict):
            errs.append(f"{name}.check: an object")
        for k in ("title", "price"):
            if s.get(k) is not None and (not isinstance(s[k], str) or len(s[k]) > 300):
                errs.append(f"{name}.{k}: text of at most 300 characters")
    ref_part = risk._part("risk_reference")
    if b is not None and not errs and ref_part is not None and hasattr(ref_part, "verify_filed"):
        own: list = []
        for i, s in enumerate(sets):
            if s.get("source") == "web":
                own.append(None)
                continue
            try:
                e2, w2, chk = ref_part.verify_filed(b, i, s)
            except Exception as e:
                e2, w2, chk = [], [f"reference_sets[{i}]: not checked ({type(e).__name__})"], None
            errs += e2
            warns += w2
            own.append(chk)
        if any(own):
            checks["reference_sets"] = own
    return errs, warns, checks


def file_paths(b: dict, doc: Any, *, run_id: str | None) -> dict:
    """`hcb risk paths`: validate, write research/outcome_paths.json as accepted, record it (table `risk_paths`)."""
    stage = b.get("stage") or ""
    errs, warns, checks = _validate_paths(doc, folder=b.get("folder"), stage=stage, b=b)
    if errs:
        raise Invalid(errs)
    now = time.time()
    rid = db.insert("risk_paths", {"business_id": b["id"], "run_id": run_id, "stage": stage,
                                   "doc": json.dumps(doc, sort_keys=True), "checks": json.dumps(checks, sort_keys=True),
                                   "created_at": now})
    try:
        f = pathlib.Path(b["folder"]) / PATHS_FILE
        f.parent.mkdir(parents=True, exist_ok=True)
        tmp = f.with_name(f.name + ".tmp")
        tmp.write_text(json.dumps(doc, indent=2, ensure_ascii=False) + "\n")
        tmp.replace(f)
    except OSError as e:
        warns.append(f"{PATHS_FILE} could not be written ({type(e).__name__}): the record is kept all the same")
    db.merge_meta(b["id"], risk_checked={"at": now, "run_id": run_id, "step": "paths"})
    n, m = int(checks.get("n") or 0), int(checks.get("counted") or 0)
    events.emit("system", f"outcome paths recorded: {n} path{_plural(n)}, {m} scored or unreadable"
                          + (", a source of realised outcomes found" if checks.get("found") and checks.get("present")
                             else ", a source of realised outcomes for later (it returns none now)"
                             if checks.get("found") else ""),
                business_id=b["id"], run_id=run_id)
    events.state(b["id"], "risk")
    return {"ok": True, "id": rid, "checks": checks, "warnings": warns,
            "note": WORDS["paths_note"].format(file=PATHS_FILE, n=n, s=_plural(n), m=m,
                                               warn=f" — {len(warns)} warning{_plural(len(warns))}" if warns else "")}


def paths_ok_for_source(b: dict, ctx: dict | None = None) -> tuple[bool, str, str]:
    try:
        if not _on():
            return True, "", ""
        row = paths(b["id"])
        if not row:
            return False, WORDS["paths_none"], ""
        doc, checks = row["doc"], row["checks"]
        rs = doc.get("realised_source") if isinstance(doc.get("realised_source"), dict) else {}
        if rs.get("found") is True and checks.get("present") is not False:
            return False, WORDS["paths_found"].format(what=_clip(rs.get("what"), 200) or "see the document"), ""
        per = checks.get("paths") if isinstance(checks.get("paths"), dict) else {}
        ps = [p for p in doc.get("paths") or [] if isinstance(p, dict)]
        for p in ps:
            e = per.get(str(p.get("id"))) or {}
            if not (e.get("scored") or e.get("unreadable")):
                return False, WORDS["paths_unscored"].format(id=p.get("id")), ""
        need = int(_risk().CALIBRATION["paths_min"])
        fewer = str(doc.get("fewer_why") or "").strip()
        if len(ps) < need and len(fewer) < 40:
            return False, WORDS["paths_few"].format(n=len(ps), s=_plural(len(ps)), need=need), ""
        return True, "", (WORDS["body_fewer"].format(why=_clip(fewer, 300)) if len(ps) < need else "")
    except Exception as e:
        return True, "", f"the outcome paths could not be checked ({type(e).__name__})"



def admitted(b: dict, family: str) -> bool:
    """Whether this business's risk strategy admits the signal family (the standard ones always count as admitted with the feature off)."""
    try:
        if not _on():
            return True
        return str(family) in _risk().admitted_families(b)
    except Exception:
        return True


def strict(b: dict, ctx: dict | None) -> bool:
    try:
        if not _on() or not ctx or ctx.get("script") or not ctx.get("run_id"):
            return False
        run = _run(ctx["run_id"])
        from . import labels
        if run.get("kind") != "main" or (run.get("role") or "") == labels.ROLE:
            return False
        return required(b)
    except Exception:
        return False


def _robot_call(ctx: dict | None) -> bool:
    """A robot's own command (a run behind it) — not a script's (a scheduler, a monitor) and not a call with no run."""
    try:
        return bool(_on() and ctx and ctx.get("run_id") and not ctx.get("script"))
    except Exception:
        return False


_UNSAID: Any = object()


def report_check(b: dict, doc: Any, ctx: dict | None = None, *, seen: dict | None = None,
                 next_words: Any = _UNSAID) -> tuple[list[str], list[str]]:
    errs: list[str] = []
    warns: list[str] = []
    try:
        from . import recon
        risk = _risk()
        hard = strict(b, ctx)
        on = _on()

        def nxt(family: str) -> str:
            got = admit_next(b, ctx, family=family) if next_words is _UNSAID else \
                next_words(family) if callable(next_words) else next_words
            return str(got or WORDS["next_waits"])
        out_rows: list[tuple[str, str]] = []
        found: list[str] = []
        methods = [m for m in (doc.get("methods") if isinstance(doc, dict) else None) or [] if isinstance(m, dict)]
        fam = recon.families_of(b["folder"]) if b.get("folder") else None
        if fam:
            ids = {str(m.get("id")): (i, m) for i, m in enumerate(methods)}
            for mid, family in sorted((fam.get("methods") or {}).items()):
                if not mid:
                    continue
                if mid not in ids:
                    warns.append(WORDS["method_unknown"].format(id=mid))
                    continue
                i, m = ids[mid]
                said = m.get("family")
                if said is None:
                    found.append(WORDS["family_missing"].format(i=i, id=mid, family=family))
                elif said != family:
                    found.append(WORDS["family_other"].format(i=i, id=mid, said=said, family=family))
            for family, rows in sorted((fam.get("by_family") or {}).items()):
                if rows and not admitted(b, family):
                    found.append(WORDS["family_not_admitted" if on else "family_not_admitted_off"].format(
                        rows=f"{int(rows):,}", s=_plural(rows), family=family, next=nxt(family) if on else ""))
                    if hard:
                        out_rows.append((str(family), ""))
        declared: list[str] = []
        for i, m in enumerate(methods):
            f = m.get("family")
            if not hard and f in ("events", "custom") and not admitted(b, f):
                declared.append(WORDS["family_declared" if on else "family_declared_off"].format(
                    i=i, id=m.get("id"), family=f, next=nxt(f) if on else ""))
                if _robot_call(ctx):
                    out_rows.append((str(f), str(m.get("id") or "")))
        if seen is not None and out_rows:
            seen["families"] = [*(seen.get("families") or []), *(f for f, _m in out_rows)]
            seen["methods"] = [*(seen.get("methods") or []), *(m for _f, m in out_rows if m)]
            seen["errors"] = int(seen.get("errors") or 0) + len(out_rows)
        (errs if hard else warns).extend(found)
        (errs if _robot_call(ctx) else warns).extend(declared)
        g = risk.grid(b)
        if isinstance(g, dict) and g.get("sig") and g.get("sig") == recon.scores_sig(b["folder"]):
            n, of = int(g.get("no_score") or 0), int(g.get("spec_labelled") or 0)
            share = n / of if of else 0.0
            part = risk._norm_part(b.get("label_risk"))
            if share > float(risk.CALIBRATION["no_score_refuse"]) and part.get("match_min"):
                (errs if hard else warns).append(WORDS["unscored_refuse"].format(n=f"{n:,}", of=f"{of:,}"))
            elif share > float(risk.CALIBRATION["no_score_warn"]):
                warns.append(WORDS["unscored_warn"].format(n=f"{n:,}", of=f"{of:,}"))
        un = doc.get("unlabeled") if isinstance(doc, dict) and isinstance(doc.get("unlabeled"), dict) else {}
        if un.get("blocker") == "source":
            ok, why, warn = paths_ok_for_source(b, ctx)
            if not ok:
                (errs if hard and b.get("stage") in ("discover", "collect") else warns).append(why)
            if warn:
                warns.append(warn)
    except Exception as e:
        warns.append(f"the reconstruction's families and scores could not be checked ({type(e).__name__})")
    return errs, warns



def _named_levers(lv: Any) -> list[str]:
    """The lever ids a partial record names (what `reasons` must cover)."""
    out: list[str] = []
    if not isinstance(lv, dict):
        return out
    if "confidence" in lv:
        out.append("confidence")
    rc = lv.get("recon") if isinstance(lv.get("recon"), dict) else {}
    out += ["recon.signals"] if "signals" in rc else []
    if isinstance(lv.get("match"), dict) and "min" in lv["match"]:
        out.append("match.min")
    if isinstance(lv.get("refs"), dict):
        out += [f"refs.{k}" for k in sorted(lv["refs"])]
    if isinstance(lv.get("size"), dict) and lv["size"]:
        out.append("size.rule")
    return out


def _members_keys(lv: Any, name: str, errs: list[str]) -> None:
    if not isinstance(lv, dict):
        errs.append(f"{name}: an object (a partial lever record)")
        return
    for k in MEMBERS_KEYS:
        if k in lv:
            errs.append(WORDS["members"].format(key=k))
    rc = lv.get("recon")
    if isinstance(rc, dict):
        for k in ("on", "withdrawn", "blank"):
            if k in rc:
                errs.append(WORDS["members"].format(key=f"recon.{k}"))
    for k in ("v", "set"):
        if k in lv:
            errs.append(f"{name}.{k}: not a lever")


def _liquidity(b: dict, doc: dict) -> str:
    obs = doc.get("observations") if isinstance(doc.get("observations"), dict) else {}
    if obs.get("sell_liquidity"):
        return str(obs["sell_liquidity"])
    try:
        from . import instrument
        cur = instrument.current(b["id"]) or {}
        return str((cur.get("observations") or {}).get("sell_liquidity") or "unknown")
    except Exception:
        return "unknown"


def validate_proposal(doc: Any, *, b: dict) -> tuple[list[str], list[str]]:
    """(errors, warnings) of a proposal — every error at once."""
    risk = _risk()
    errs: list[str] = []
    warns: list[str] = []
    if not isinstance(doc, dict):
        return ["the proposal must be a JSON object (`hcb risk schema` prints the format)"], []
    _unknown(errs, doc, PROPOSAL_KEYS, "")
    _text(errs, doc.get("summary"), "summary", 20, 1500)
    ev = doc.get("evidence", {})
    if not isinstance(ev, dict):
        errs.append("evidence: an object {realised, reconstruction, reference, liquidity}")
    else:
        _unknown(errs, ev, EVIDENCE_KEYS, "evidence.")
        for k in EVIDENCE_KEYS:
            _text(errs, ev.get(k), f"evidence.{k}", 0, 600, required_=False)
    lv = doc.get("levers", {})
    _members_keys(lv, "levers", errs)
    old = risk.levers(b)
    if isinstance(lv, dict):
        _new, bad = risk.norm_levers({k: v for k, v in lv.items() if k not in MEMBERS_KEYS}, base=old)
        errs += [f"levers: {e}" for e in bad]
    reasons = doc.get("reasons", {})
    if not isinstance(reasons, dict):
        errs.append("reasons: an object {lever id: why}")
        reasons = {}
    for lever in _named_levers(lv):
        r = reasons.get(lever)
        if not isinstance(r, str) or not 10 <= len(r.strip()) <= 400:
            errs.append(f"reasons[\"{lever}\"]: 10 to 400 characters — why this lever is set so")
    alts = doc.get("alternatives", [])
    if not isinstance(alts, list) or len(alts) > ALTERNATIVES_MAX:
        errs.append(f"alternatives: a list of at most {ALTERNATIVES_MAX}")
        alts = []
    labels_seen: set[str] = set()
    for i, a in enumerate(alts):
        name = f"alternatives[{i}]"
        if not isinstance(a, dict):
            errs.append(f"{name}: an object {{label, levers, why}}")
            continue
        _unknown(errs, a, ("label", "levers", "why"), name + ".")
        label = _text(errs, a.get("label"), f"{name}.label", 3, 60)
        if label.casefold() in labels_seen or label.casefold() in (WORDS["option_main"].casefold(),
                                                                   WORDS["option_keep"].casefold()):
            errs.append(f"{name}.label: another label (each option is told apart by it)")
        labels_seen.add(label.casefold())
        _text(errs, a.get("why"), f"{name}.why", 3, 400)
        _members_keys(a.get("levers"), f"{name}.levers", errs)
        if isinstance(a.get("levers"), dict):
            _n, bad = risk.norm_levers({k: v for k, v in a["levers"].items() if k not in MEMBERS_KEYS}, base=old)
            errs += [f"{name}.levers: {e}" for e in bad]
    tr = doc.get("transitions", [])
    if not isinstance(tr, list) or len(tr) > TRANSITIONS_MAX:
        errs.append(f"transitions: a list of at most {TRANSITIONS_MAX}")
        tr = []
    for i, t in enumerate(tr):
        if not isinstance(t, dict) or set(t) - {"when", "then"}:
            errs.append(f"transitions[{i}]: {{when, then}}")
            continue
        _text(errs, t.get("when"), f"transitions[{i}].when", 3, 200)
        _text(errs, t.get("then"), f"transitions[{i}].then", 3, 200)
    smp = doc.get("sample")
    if smp is not None:
        if not isinstance(smp, dict) or not isinstance(smp.get("file"), str) or not smp["file"].strip() \
                or smp.get("drawn") not in (None, "random", "all") or set(smp) - {"file", "rows", "drawn"}:
            errs.append("sample: {file (a path inside the business folder), rows, drawn: random | all}")
        else:
            from . import recon
            why = recon.path_refusal(b.get("folder"), smp["file"].strip(), None, sample=True)
            if why:
                errs.append(f"sample.file: {why}")
    buy = doc.get("buy", [])
    if not isinstance(buy, list) or len(buy) > BUY_MAX or not all(isinstance(x, str) and risk.REF_ID.match(x)
                                                                 for x in buy):
        errs.append(f"buy: a list of at most {BUY_MAX} reference sets, each “<set>@v<N>”")
    obs = doc.get("observations")
    if obs is not None:
        try:
            from . import instrument
            instrument.clean_obs(instrument.grammar(), obs, errs)
        except Exception as e:
            warns.append(f"observations could not be checked ({type(e).__name__}): left out")
    if "one_lot" in doc and not isinstance(doc["one_lot"], bool):
        errs.append("one_lot: true or false")
    return errs, warns


def _size_drop(b: dict, doc: dict, part: dict) -> str:
    risk = _risk()
    sz = part.get("size") if isinstance(part.get("size"), dict) else None
    if not sz or (sz.get("rule") or "p34") == "min_lot":
        return ""
    old = risk.levers(b)
    if _liquidity(b, doc) != "unknown" or not old["recon"]["on"]:
        return ""
    reason = (doc.get("reasons") or {}).get("size.rule") if isinstance(doc.get("reasons"), dict) else ""
    cur = risk._size_rank(old.get("size"))
    new = risk._size_rank({**risk.DEFAULT["size"], **sz})
    if new > cur and len(str(reason or "").strip()) < 40:
        return WORDS["dropped_size"]
    return ""


def _split(b: dict, part: dict) -> tuple[dict, dict, list[str], list[str]]:
    """A partial record against the record in force → (the part that only makes it more careful, the whole part, the looser levers, the tighter levers)."""
    risk = _risk()
    old = risk.levers(b)
    new, errs = risk.norm_levers(part, base=old)
    if errs:
        raise Invalid(errs)
    cmp = risk.compare(old, new)
    tight: dict[str, Any] = {}
    for lever in cmp["tighter"]:
        if lever == "recon.blank":
            continue
        for k, v in risk._change_of(lever, risk._lever_value(new, lever)).items():
            if isinstance(v, dict):
                tight.setdefault(k, {}).update(v)
            else:
                tight[k] = v
    return tight, new, list(cmp["looser"]), list(cmp["tighter"])


def _merged(b: dict, part: dict) -> dict:
    risk = _risk()
    new, errs = risk.norm_levers(part, base=risk.levers(b))
    if errs:
        raise Invalid(errs)
    return new


def _built_only(pv: dict) -> dict:
    """A projected preview read WITHOUT its projection: the counts of the outcomes that are built (`projection.built`), judged against the floors again."""
    risk = _risk()
    built = (pv.get("projection") or {}).get("built") or {}
    sent = {k: v for k, v in (pv.get("sent") or {}).items() if k != "projected"}
    sent.update({k: built[k] for k in ("rows", "best_qty_rows", "menus_with_outcomes") if k in built})
    part = _built_part(sent.get("unsettled"))
    if "unsettled" in sent:
        sent["unsettled"] = part
    fl = _unknown_apart(risk.floors(sent), part)
    ok = all(f["ok"] is True for f in fl if f["hard"])
    rows, mwo = int(sent.get("rows") or 0), int(sent.get("menus_with_outcomes") or 0)
    said = risk.WORDS["said"].format(rows=f"{rows:,}", s=_plural(rows), menus=f"{mwo:,}", ms=_plural(mwo))
    try:
        if _part_open(part) and part.get("menus_with_outcomes") is None and _num(part.get("rows")):
            n = _num(part["rows"])
            said += " — " + WORDS["said_unsettled_built"].format(
                rows=f"{n:,}", s=_plural(n), until=part.get("until") or risk.WORDS["unsettled_until"])
        else:
            said += risk._said_part(part)
    except Exception:
        pass
    return {**{k: v for k, v in pv.items() if k != "projection"}, "source": "exact", "sent": sent, "floors": fl,
            "ok": ok, "said": said,
            "warning": "" if ok else risk.WORDS["would_refuse"].format(n=f"{rows:,}", s=_plural(rows))}


def _built_part(part: Any) -> Any:
    """A projected preview's unsettled part (`sent.unsettled`) as BUILT, for `_built_only`."""
    if not isinstance(part, dict) or part.get("projected") is None or part.get("counted"):
        return part
    more = max(0, _num(part.get("projected")) or 0)
    kept = part.get("built") if isinstance(part.get("built"), dict) else {}
    out = {k: v for k, v in part.items() if k not in ("projected", "built")}
    if _num(out.get("rows")) is not None:
        out["rows"] = max(0, _num(out["rows"]) - more)
    for k in ("rows", "best_qty_rows", "menus_with_outcomes"):
        if _num(kept.get(k)) is not None:
            out[k] = _num(kept[k])
        elif k != "rows":
            out[k] = 0 if _num(out.get("rows")) == 0 else None
    return out


def _num(v: Any) -> int | None:
    return int(v) if isinstance(v, (int, float)) and not isinstance(v, bool) else None


def _part_open(part: Any) -> bool:
    return isinstance(part, dict) and not part.get("counted")


def _unknown_apart(fl: list[dict], part: Any) -> list[dict]:
    try:
        if not _part_open(part) or _num(part.get("rows")) == 0:
            return fl
        risk = _risk()
        out = []
        for f in fl:
            key = {"rows_one_qty": "best_qty_rows", "menus_with_outcomes": "menus_with_outcomes"}.get(f.get("id"))
            h = f.get("have")
            if key and isinstance(h, int) and part.get(key) is None:
                f = {**f, "words": risk.WORDS[f"floor.{f['id']}"].format(
                    have=f"{h:,}", need=f"{int(f['need']):,}", s=_plural(h), apart=WORDS["apart_unknown"])}
            out.append(f)
        return out
    except Exception:
        return fl


def _money_first(changes: list[tuple]) -> list[tuple]:
    """[(lever, direction, from, to)] with what moves money or admits outside data first: the order size, reference sets, model confidence — then the rest in their own order."""
    def rank(c: tuple) -> int:
        lever = str(c[0])
        return 0 if lever == "size.rule" else 1 if lever.startswith("refs.") else 2 if lever == "confidence" else 3
    return sorted(changes, key=rank)


def expected(b: dict) -> list[dict]:
    try:
        if not (b or {}).get("risk_brief"):
            return []
        r = _risk()._proposal(db.q1(
            "SELECT * FROM risk_proposals WHERE business_id=? AND kind='setup' AND status IN ('applied','asked',"
            "'applying','answered') ORDER BY id DESC LIMIT 1", (b["id"],)))
        tr = ((r or {}).get("doc") or {}).get("filed", {}).get("transitions") if r else None
        return [{"when": _clip(t.get("when"), 200), "then": _clip(t.get("then"), 200)}
                for t in tr or [] if isinstance(t, dict) and t.get("when") and t.get("then")][:TRANSITIONS_MAX]
    except Exception:
        return []


def _proposal_row(pid: int) -> dict | None:
    return _risk()._proposal(db.q1("SELECT * FROM risk_proposals WHERE id=?", (int(pid),)))


def _set_proposal(pid: int, **kv: Any) -> None:
    sets = ", ".join(f"{k}=?" for k in kv)
    db.x(f"UPDATE risk_proposals SET {sets} WHERE id=?", (*kv.values(), int(pid)))


def propose(b: dict, doc: Any, *, run_id: str | None) -> dict:
    risk = _risk()
    errs, warns = validate_proposal(doc, b=b)
    if errs:
        raise Invalid(errs)
    bid = b["id"]
    now = time.time()
    try:
        f = pathlib.Path(b["folder"]) / PROPOSAL_FILE
        f.parent.mkdir(parents=True, exist_ok=True)
        tmp = f.with_name(f.name + ".tmp")
        tmp.write_text(json.dumps(doc, indent=2, ensure_ascii=False) + "\n")
        tmp.replace(f)
    except OSError as e:
        warns.append(f"{PROPOSAL_FILE} could not be written ({type(e).__name__})")
    with _lock:
        for old in db.q("SELECT id, task_id FROM risk_proposals WHERE business_id=? AND kind='setup' AND "
                        "status='asked'", (bid,)):
            if old.get("task_id"):
                db.x("UPDATE tasks SET status='dismissed', updated_at=? WHERE id=? AND status='open'",
                     (db.now(), old["task_id"]))
        db.x("UPDATE risk_proposals SET status='superseded', decided_at=? WHERE business_id=? AND kind='setup' AND "
             "status IN ('filed','checking','asked')", (now, bid))
    try:
        risk._q_sync(bid)
    except Exception:
        pass
    with _lock:
        pid = db.insert("risk_proposals", {
            "business_id": bid, "run_id": run_id, "kind": "setup", "ref": "",
            "doc": json.dumps({"why": _clip(doc.get("summary"), 1500), "filed": doc, "options": []}, sort_keys=True),
            "checks": "{}", "status": "checking", "task_id": None, "answer": "", "created_at": now,
            "decided_at": None})
    db.merge_meta(bid, risk_checked={"at": now, "run_id": run_id, "step": "strategy"})
    events.state(bid, "risk")
    t = threading.Thread(target=_finish, args=(bid, pid), daemon=True, name=f"risk-propose-{bid}")
    _workers[bid] = t
    t.start()
    t.join(max(0.0, float(risk.CALIBRATION["propose_wait_s"])))
    row = _proposal_row(pid) or {}
    if t.is_alive() or row.get("status") == "checking":
        return {"ok": True, "status": "checking", "applied": [], "asked": None, "dropped": [], "warnings": warns,
                "note": WORDS["propose_checking"]}
    res = (row.get("checks") or {}).get("result") or {}
    applied, dropped, asked = res.get("applied") or [], res.get("dropped") or [], row.get("task_id")
    note = WORDS["propose_done"].format(
        applied=(WORDS["propose_applied"].format(what=res.get("applied_words") or ", ".join(applied))
                 if applied else WORDS["propose_applied_none"]),
        asked=(WORDS["propose_asked"].format(tid=asked) if asked else "") + "".join(
            WORDS["propose_buy"].format(set=x.get("set"), tid=x.get("task_id")) for x in res.get("buy") or []),
        dropped=WORDS["propose_dropped"].format(what="; ".join(f"{d['lever']} — {d['why']}" for d in dropped))
        if dropped else "")
    return {"ok": True, "status": "done", "applied": applied, "asked": asked, "dropped": dropped,
            **({"buy": res["buy"]} if res.get("buy") else {}), "warnings": warns, "note": note.strip()}


def _finish(bid: str, pid: int) -> None:
    """The worker of one proposal."""
    try:
        _finish_once(bid, pid)
    except Exception as e:
        why = "; ".join(e.errors) if isinstance(e, Invalid) else f"{type(e).__name__}: {e}"
        try:
            _set_proposal(pid, status="refused", answer=_clip(why, 400), decided_at=time.time())
            events.emit("error", f"risk proposal {pid} could not be finished: {why}"[:500], business_id=bid)
            events.state(bid, "risk")
        except Exception:
            pass
    finally:
        _admit_tidy(bid)
        _resume(bid)


def _still(pid: int) -> bool:
    """The proposal is still the one being counted — not superseded by a newer one, not given up by the review."""
    r = db.q1("SELECT status FROM risk_proposals WHERE id=?", (int(pid),))
    return bool(r) and r["status"] == "checking"


AFTER = "\x00after"


def _finish_once(bid: str, pid: int) -> None:
    risk = _risk()
    b = db.business(bid)
    row = _proposal_row(pid)
    if not b or not row or row["status"] != "checking":
        return
    doc = row["doc"].get("filed") or {}
    run_id = row.get("run_id")
    mode = risk.levers(b)["mode"]
    before = list(risk.levers(b)["recon"]["signals"])
    dropped: list[dict] = []
    name = b.get("name") or bid

    def cleaned(part: Any, label: str) -> dict:
        part = copy.deepcopy(part) if isinstance(part, dict) else {}
        why = _size_drop(b, doc, part)
        if why:
            part.pop("size", None)
            dropped.append({"lever": "size.rule", "why": why, "option": label})
        return part

    main_part = cleaned(doc.get("levers"), WORDS["option_main"])
    if doc.get("one_lot") is True:
        main_part.setdefault("size", {})["one_lot"] = True
    bought: list[dict] = []
    ref_part = risk._part("risk_reference")
    for x in doc.get("buy") or []:
        set_id, _, ver = str(x).partition("@v")
        q, why = None, WORDS["dropped_buy"]
        if ref_part is not None and hasattr(ref_part, "ask_buy_why") and ver.isdigit():
            try:
                q, why = ref_part.ask_buy_why(b, set_id, int(ver), by="proposal")
            except Exception as e:
                q, why = None, f"{type(e).__name__}"
        if q:
            bought.append({"set": x, "task_id": int(q)})
        else:
            dropped.append({"lever": f"refs.{x}", "why": why, "option": WORDS["option_main"]})
    raw = [(WORDS["option_main"], main_part, "")]
    raw += [(str(a.get("label")).strip(), cleaned(a.get("levers"), str(a.get("label")).strip()),
             str(a.get("why") or "")) for a in doc.get("alternatives") or [] if isinstance(a, dict)]
    tight, main_new, looser, tighter = _split(b, main_part)
    cands: list[tuple[str, dict | None]] = [("now", None)]
    tight_new = _merged(b, tight) if tight else None
    if tight:
        cands.append(("tight", tight_new))
    opts = []
    for label, part, why in raw:
        new = _merged(b, part)
        opts.append({"label": label, "part": part, "why": why})
        cands.append((label, new))
        if tight:
            after, errs = risk.norm_levers(part, base=tight_new)
            if errs:
                raise Invalid(errs)
            cands.append((label + AFTER, after))
    sample = doc.get("sample") if isinstance(doc.get("sample"), dict) else None
    job = risk.check_start(b, [{"levers": new} for _n, new in cands], purpose="proposal",
                           sample={"file": sample["file"].strip(), "drawn": sample.get("drawn") or "random"}
                           if sample else None)
    got = risk.check_wait(bid, job["id"], float(risk.CALIBRATION["check_timeout_s"]) + 60)
    if not _still(pid):
        return
    pvs = got.get("previews") or []
    by: dict[str, dict | None] = {n: (pvs[i] if i < len(pvs) else None) for i, (n, _c) in enumerate(cands)}
    have = set(before)
    for n, c in cands:
        if by.get(n) and by[n].get("projection") and not (c and set(c["recon"]["signals"]) - have):
            by[n] = _built_only(by[n])

    def ok(label: str) -> bool:
        return bool(by.get(label)) and by[label].get("ok") is True

    def said(label: str) -> str:
        pv = by.get(label) or {}
        return pv.get("warning") or pv.get("said") or WORDS["dropped_uncounted"]

    def moves_evidence(cmp: dict) -> bool:
        return any(risk._is_evidence(x) for way in ("looser", "tighter") for x in cmp[way])

    applied: list[str] = []
    applied_words = ""
    b = db.business(bid) or b
    was = risk.levers(b)
    if tight:
        ev = any(risk._is_evidence(x) for x in tighter)
        if ev and not ok("tight"):
            for lever in tighter:
                dropped.append({"lever": lever, "option": WORDS["option_main"],
                                "why": WORDS["dropped_floor"].format(said=said("tight")) if by.get("tight")
                                and by["tight"].get("ok") is False else WORDS["dropped_uncounted"]})
            tight = {}
    if not _still(pid):
        return
    out = risk.store(b, tight, source="robot", by="the robot's proposal", why=_clip(doc.get("summary"), 900),
                     cause="setup", run_id=run_id, check=job["id"], force_version=True, proposal_id=pid,
                     evidence=_clip(doc.get("summary"), 400))
    if out.get("status") == "ok":
        applied = [x for x in tighter if tight]
        if tight:
            now_ = risk.levers(db.business(bid) or b)
            applied_words = _clip(risk.change_words(risk._changes(was, now_, risk.compare(was, now_))), 400)
    elif tight:
        for lever in tighter:
            dropped.append({"lever": lever, "option": WORDS["option_main"],
                            "why": WORDS["dropped_refused"].format(why=_clip(out.get("why") or out.get("said"), 300))})
        risk.store(db.business(bid) or b, {}, source="robot", by="the robot's proposal", cause="setup",
                   run_id=run_id, force_version=True, proposal_id=pid)
    b = db.business(bid) or b
    in_force_ok = by.get("tight" if applied else "now")
    hold = bool(in_force_ok) and in_force_ok.get("ok") is False
    old = risk.levers(b)
    counted = dict(cands)
    offer: list[dict] = []
    for o in opts:
        label = o["label"]
        new = _merged(b, o["part"])
        cmp = risk.compare(old, new)
        want = label + AFTER if applied else label
        key = next((n for n in (want, label, label + AFTER)
                    if counted.get(n) is not None and (counted[n] == new or risk.compare(counted[n], new)["same"])),
                   None)
        o = {**o, "new": new, "key": key}
        if cmp["same"]:
            if label != WORDS["option_main"] or not applied:
                dropped.append({"lever": "", "option": label, "why": WORDS["dropped_same"]})
            continue
        if mode == "low" and cmp["looser"]:
            for lever in cmp["looser"]:
                dropped.append({"lever": lever, "option": label, "why": WORDS["dropped_low"]})
            continue
        if moves_evidence(cmp) and not (key and ok(key)):
            for lever in [*cmp["looser"], *cmp["tighter"]]:
                dropped.append({"lever": lever, "option": label,
                                "why": WORDS["dropped_floor"].format(said=said(key)) if key and by.get(key)
                                and by[key].get("ok") is False else WORDS["dropped_uncounted"]})
            continue
        if not cmp["looser"] and label != WORDS["option_main"] and not hold:
            dropped.append({"lever": "", "option": label, "why": "an alternative the member can set on the Risk tab"})
            continue
        if not cmp["looser"] and label == WORDS["option_main"]:
            continue
        offer.append({**o, "cmp": cmp})
    if old["mode"] == "auto" and offer and offer[0]["label"] == WORDS["option_main"] and offer[0]["cmp"]["looser"] \
            and (not hold or moves_evidence(offer[0]["cmp"])) and _still(pid):
        o = offer[0]
        moved = [*o["cmp"]["looser"], *o["cmp"]["tighter"]]
        try:
            got2 = risk.store(db.business(bid) or b, o["part"], source="robot", by="the robot's proposal",
                              why=_clip(doc.get("summary"), 900), cause="setup", run_id=run_id, check=job["id"],
                              proposal_id=pid, evidence=_clip(doc.get("summary"), 400))
        except Exception as e:
            got2 = {"status": "error", "why": f"{type(e).__name__}"}
        if got2.get("status") == "ok":
            applied += [x for x in moved if x not in applied]
            words = risk.change_words(_money_first(risk._changes(old, o["new"], o["cmp"])))
            applied_words = "; ".join(x for x in (applied_words, WORDS["auto_applied"].format(what=words)) if x)
            dropped += [{"lever": "", "option": x["label"], "why": "an alternative the member can set on the Risk tab"}
                        for x in offer[1:]]
            offer, hold = [], False
            b = db.business(bid) or b
        elif got2.get("status") == "refused" and (got2.get("floor") or got2.get("journal") or got2.get("retry")):
            dropped += [{"lever": lever, "option": o["label"], "why": WORDS["dropped_refused"].format(
                why=_clip(got2.get("why") or got2.get("said"), 300))} for lever in moved]
            offer = offer[1:]
    adm_fams: list[str] = []
    try:
        cur_b = db.business(bid) or b
        rec_out = refusal(cur_b) if offer and cur_b.get("stage") == "collect" else None
        if rec_out:
            have_now = set(old["recon"]["signals"])
            adm_fams = [f for f in rec_out["families"]
                        if any(f in set(o["new"]["recon"]["signals"]) - have_now for o in offer)]
            from . import labels
            st, rep = outcomes_state(cur_b), labels.latest(bid) or {}
            hold = hold or bool(adm_fams) and (st["labelled"] is None or st["below"]
                                               or float(rep.get("at") or 0) < float(_stay_since(cur_b) or 0))
    except Exception:
        adm_fams = []
    adm_names = ""
    if adm_fams:
        names = [str(risk.WORDS_UI.get(f"family.{f}", f)) for f in adm_fams]
        adm_names = " and ".join(names) if len(names) < 3 else ", ".join(names[:-1]) + " and " + names[-1]
    checks = {"job": job["id"], "options": {n.replace(AFTER, " (after the careful part)"): {
        "ok": (by.get(n) or {}).get("ok"), "source": (by.get(n) or {}).get("source"),
        "sent": (by.get(n) or {}).get("sent"), "projection": (by.get(n) or {}).get("projection")}
        for n, _c in cands},
              "result": {"applied": applied, "applied_words": applied_words, "dropped": dropped, "hold": hold,
                         "mode": mode, "signals_before": before, **({"buy": bought} if bought else {})}}
    tid = None
    if offer:
        lines = [WORDS["body_summary"], _clip(doc.get("summary"), 1500), ""]
        options = []
        for o in offer:
            pv = by.get(o["key"]) if o.get("key") else None
            label = o["label"] + (risk.RECOMMENDED if o["label"] == WORDS["option_main"] else "")
            changes = _money_first(risk._changes(old, o["new"], o["cmp"]))
            what = risk.change_words(changes)
            said_ = (pv or {}).get("said") or risk.WORDS["none_setting"]
            if adm_fams and (pv or {}).get("projection") and not int(((pv or {}).get("sent") or {}).get("projected")
                                                                     or 0):
                said_ = _built_only(pv)["said"]
            if len(what) <= 300:
                lines.append(WORDS["body_option"].format(label=o["label"], what=what or "no lever changes",
                                                         said=said_))
            else:
                lines.append(WORDS["body_changes"].format(label=o["label"], said=said_))
                lines += [WORDS["body_change"].format(what=risk.change_words([c])) for c in changes]
            options.append({"label": label, "action": "apply", "levers": o["part"], "cause": "setup",
                            "compare": o["cmp"], "preview": pv, "why": o["why"]})
        keep_pv = in_force_ok or {}
        if adm_fams:
            lines.append(WORDS["body_keep_admit"].format(label=WORDS["option_keep"], families=adm_names))
        else:
            lines.append(WORDS["body_keep"].format(label=WORDS["option_keep"],
                                                   said=keep_pv.get("warning") or keep_pv.get("said")
                                                   or risk.WORDS["none_yet"]))
        options.append({"label": WORDS["option_keep"], "action": "keep", "preview": in_force_ok})
        if applied_words:
            lines += ["", WORDS["body_applied"].format(what=applied_words)]
        if hold:
            lines += ["", WORDS["body_hold_admit"].format(families=adm_names) if adm_fams else WORDS["body_hold"]]
        tr = [t for t in doc.get("transitions") or [] if isinstance(t, dict) and t.get("when") and t.get("then")]
        if tr:
            lines += ["", WORDS["body_expected"], *[WORDS["body_expect"].format(
                when=_clip(t["when"], 200), then=_clip(t["then"], 200)) for t in tr]]
        pr = paths(bid)
        if pr and str((pr["doc"] or {}).get("fewer_why") or "").strip():
            lines += ["", WORDS["body_fewer"].format(why=_clip(pr["doc"]["fewer_why"], 400))]
        if _assess(db.business(bid) or b).get("by") == BY_BACKFILL:
            lines += ["", WORDS["asked_by_app"]]
        with _lock:
            if not _still(pid):
                return
            _set_proposal(pid, checks=json.dumps(checks, sort_keys=True, default=str))
            tid = risk.offer(b, kind="setup", ref="" if hold else f"{PROPOSAL_REF}{pid}", title=SETUP_TITLE,
                             body="\n".join(lines), options=options, run_id=run_id, proposal_id=pid,
                             doc={"why": _clip(doc.get("summary"), 1500), "filed": doc})
        if hold:
            try:
                from . import orchestrator
                if not orchestrator.main_active(bid):
                    orchestrator.set_status(bid, "needs_user", WORDS["hold_reason"])
            except Exception:
                pass
    else:
        with _lock:
            if not _still(pid):
                return
            _set_proposal(pid, checks=json.dumps(checks, sort_keys=True, default=str),
                          status="applied" if applied or not dropped else "refused", decided_at=time.time(),
                          answer="" if applied or not dropped else _clip("; ".join(d["why"] for d in dropped), 400))
        try:
            if applied or not dropped:
                db.notify(bid, "info", WORDS["applied_notice"].format(
                    name=name, what=WORDS["applied_sentence"].format(what=applied_words) if applied_words
                    else WORDS["applied_none"]))
            else:
                db.notify(bid, "warn", WORDS["refused_notice"].format(
                    name=name, why=_clip("; ".join(sorted({d["why"] for d in dropped})), 400)))
        except Exception:
            pass
    try:
        obs = doc.get("observations")
        if isinstance(obs, dict) and obs:
            from . import instrument
            instrument.app_observe(db.business(bid) or b, obs, by="the risk strategy step")
    except Exception as e:
        events.emit("error", f"the proposal's observations were not recorded: {type(e).__name__}: {e}"[:300],
                    business_id=bid)
    one_lot_terms(db.business(bid) or b)
    events.emit("supervisor", "the robot's risk proposal: "
                + (f"applied {', '.join(applied)}; " if applied else "")
                + (f"the member is asked (question #{tid}); " if tid else "")
                + (f"{len(dropped)} part{_plural(len(dropped))} not taken" if dropped else "nothing dropped"),
                business_id=bid, run_id=run_id)
    events.state(bid, "risk")



ONE_LOT_OBS = {"divisibility": "whole_lot"}


def one_lot_terms(b: dict) -> dict | None:
    try:
        if not ((_risk().levers(b).get("size") or {}).get("one_lot")):
            return None
        from . import instrument
        return instrument.app_observe(db.business(b["id"]) or b, dict(ONE_LOT_OBS),
                                      by="the risk strategy (one lot per line)")
    except Exception as e:
        return {"ok": False, "why": f"{type(e).__name__}: {e}"[:300]}


def _assessed_version(b: dict, prop: dict, who: str) -> None:
    risk = _risk()
    if db.q1("SELECT 1 FROM risk_versions WHERE business_id=? AND proposal_id=? AND cause='setup' AND source='member' "
             "LIMIT 1", (b["id"], prop["id"])):
        return
    risk.store(b, {}, source="member", by=who, cause="setup", force_version=True, proposal_id=prop["id"],
               run_id=prop.get("run_id"), validate=False)


def _release(b: dict, task: dict) -> None:
    """A holding setup question was decided: the business goes on."""
    from . import orchestrator
    bid = b["id"]
    if str((task or {}).get("ref") or ""):
        return
    try:
        _risk()._q_sync(bid, skip=(task or {}).get("id"))
    except Exception:
        pass
    b = db.business(bid) or b
    if b.get("status") != "needs_user" or orchestrator.open_main_question(bid) or orchestrator.main_active(bid):
        return
    if _first_menu(b) and _kept_wait(b):
        _settle(b, "answered", released=True)
        return
    orchestrator.set_status(bid, "running")
    b = db.business(bid) or b
    events.emit("supervisor", WORDS["release"], business_id=bid)
    ok, _missing = orchestrator.exit_check(b)
    if ok and b.get("stage") == "collect":
        orchestrator.advance(b, WORDS["release"])
    else:
        orchestrator.start_stage(b)


def on_answer(b: dict, proposal: dict, option: dict, task: dict) -> bool:
    """Kind `setup`: any answer writes a version with cause `setup` (assessed); a holding question releases the business."""
    who = (task or {}).get("answered_by") or caller.MEMBER
    _assessed_version(db.business(b["id"]) or b, proposal, who)
    _note_admitted(db.business(b["id"]) or b, proposal)
    one_lot_terms(db.business(b["id"]) or b)
    _admit_tidy(b["id"])
    _release(db.business(b["id"]) or b, task)
    return True


def on_answer_failed(b: dict, proposal: dict, option: dict, task: dict) -> None:
    if (proposal or {}).get("kind") != "setup":
        return
    who = (task or {}).get("answered_by") or caller.MEMBER
    _assessed_version(db.business(b["id"]) or b, proposal, who)
    _release(db.business(b["id"]) or b, task)


def task_closed(b: dict, proposal: dict, op: str, task: dict) -> None:
    if (proposal or {}).get("kind") != "setup" or op not in ("done", "dismiss"):
        return
    if (proposal or {}).get("status") != "asked":
        return
    _assessed_version(db.business(b["id"]) or b, proposal, caller.MEMBER)
    _release(db.business(b["id"]) or b, task)


def _note_admitted(b: dict, proposal: dict) -> None:
    try:
        was = ((proposal.get("checks") or {}).get("result") or {}).get("signals_before")
        if not isinstance(was, list):
            return
        fams = sorted(set(_risk().levers(b)["recon"]["signals"]) - set(was))
        if fams:
            _note_superseded(b, fams)
    except Exception:
        pass



def superseded_notes(b: dict, families: list[str]) -> list[dict]:
    out: list[dict] = []
    try:
        root = pathlib.Path(b["folder"])
        words = [w for f in families for w in SIGNAL_WORDS.get(f, ())]
        if not words:
            return out
        files = sorted([*root.glob("memory/*.md"), *root.glob("research/*.md")])
        for f in files[:60]:
            if f.name in ("RISK.md",) or not f.is_file() or f.stat().st_size > 400_000:
                continue
            for n, line in enumerate(f.read_text(errors="replace").splitlines(), 1):
                low = line.lower()
                if any(w in low for w in words) and any(d in low for d in DOUBT_WORDS):
                    out.append({"file": f.relative_to(root).as_posix(), "line": n, "text": _clip(line, 160)})
                    if len(out) >= NOTES_MAX:
                        return out
    except Exception:
        pass
    return out


def _note_superseded(b: dict, families: list[str]) -> int | None:
    """ONE note to the robot, by the app, naming each superseded line (file:line)."""
    found = superseded_notes(b, families)
    if not found:
        return None
    try:
        from . import watch
        text = WORDS["superseded"].format(families=", ".join(families),
                                          where="; ".join(f"{x['file']}:{x['line']}" for x in found))
        got = watch.add_note(b, {"text": text[:watch.NOTE_MAX]}, "the app")
        return ((got or {}).get("note") or {}).get("id")
    except Exception:
        return None



def needs_rebuild(b: dict, old_levers: dict, new_levers: dict) -> str:
    try:
        if not _on():
            return ""
        risk = _risk()
        g = risk.grid(b)
        g = g if isinstance(g, dict) else {}
        by_family = g.get("by_family") if isinstance(g.get("by_family"), dict) else None
        old_s = set((old_levers.get("recon") or {}).get("signals") or [])
        why = []
        for fam in sorted(set((new_levers.get("recon") or {}).get("signals") or []) - old_s):
            from . import recon
            if by_family is not None:
                if not int(by_family.get(fam) or 0):
                    why.append(WORDS["why_family"].format(family=fam))
            elif fam not in recon.STANDARD:
                why.append(WORDS["why_family"].format(family=fam))
        refs = g.get("refs") if isinstance(g.get("refs"), dict) else {}
        old_r = old_levers.get("refs") or {}
        ref_part = risk._part("risk_reference")
        for k, on in sorted((new_levers.get("refs") or {}).items()):
            if on is not True or old_r.get(k) is True:
                continue
            merged = ref_part.is_merged(b, k) if ref_part is not None and hasattr(ref_part, "is_merged") else None
            if merged is False or (merged is None and not int((refs.get(f"ref:{k}:") or {}).get("rows") or 0)):
                why.append(WORDS["why_ref"].format(set=k))
        return "; ".join(why)
    except Exception:
        return ""


def _attach_owed(bid: str, cid: int) -> None:
    db.x("UPDATE risk_versions SET change_id=? WHERE business_id=? AND change_id=?", (cid, bid, OWED))


def _pending(bid: str) -> dict | None:
    """The newest version whose rebuild a change carries or owes: {id, seq, change_id, created_at, run_id, cstatus, ckind, cseq} — None when no version asks for one."""
    return db.q1("SELECT v.id, v.seq, v.change_id, v.created_at, v.run_id, c.status cstatus, c.kind ckind, c.seq cseq "
                 "FROM risk_versions v LEFT JOIN business_changes c ON c.id=v.change_id WHERE v.business_id=? AND "
                 "v.change_id IS NOT NULL ORDER BY v.id DESC LIMIT 1", (str(bid),))


def rebuilt_mark(b: dict) -> dict:
    """The robot's own word that the outcomes were rebuilt for a version (`hcb risk rebuilt`): {version_id, seq, at, run_id, note} — {} when none."""
    m = _meta(b).get("risk_rebuilt")
    return m if isinstance(m, dict) else {}


def unbuilt(b: dict) -> dict | None:
    """The version the outcomes are NOT rebuilt for yet (`_pending`, newer than the robot's mark) — else None."""
    p = _pending(b["id"])
    if not p or p.get("cstatus") == "cancelled":
        return None
    return p if int(rebuilt_mark(b).get("version_id") or 0) < int(p["id"]) else None


def fit_hold(b: dict) -> str:
    try:
        if not _on() or not (b or {}).get("id"):
            return ""
        if not b.get("risk_brief"):
            return ""
        b = db.business(b["id"]) or b
        p = unbuilt(b)
        return WORDS["fit_hold"].format(seq=p["seq"]) if p else ""
    except Exception:
        return ""


def refusal_words(b: dict, held: str) -> str:
    st = (b or {}).get("stage")
    if st in ("collect", "assemble"):
        return held + " — end this run with `hcb done --summary …` when that is done"
    if st == "fit":
        return WORDS["fit_hold_later"]
    return WORDS["fit_hold_menu"]


def stale_thread(b: dict, thread_id: str | None) -> bool:
    """A conversation that began before the version the outcomes must be rebuilt for: its `hcb risk rebuilt` would be refused — the next run starts a fresh one."""
    try:
        if not thread_id or not (b or {}).get("risk_brief"):
            return False
        p = unbuilt(db.business(b["id"]) or b)
        if not p:
            return False
        from . import cost_structure
        return cost_structure._run_start({"thread_id": thread_id}, queued=True) < float(p["created_at"])
    except Exception:
        return False


def change_of(bid: str) -> dict | None:
    """The `risk` business change on its way (waiting or running), or None."""
    try:
        from . import business_change
        act = business_change.active(bid)
        return act if act and act.get("kind") == KIND else None
    except Exception:
        return None


def carried(cid: int) -> dict:
    """The versions change `cid` carries: {id (the newest), seq, at} — {} when none."""
    r = db.q1("SELECT MAX(id) id, MAX(seq) seq, MAX(created_at) at FROM risk_versions WHERE change_id=?",
              (int(cid),)) or {}
    return r if r.get("id") else {}


def file_rebuild(b: dict, version: dict, *, by: str = "") -> dict:
    from . import business_change
    bid, vid = b["id"], int(version["id"])
    who = by if by and _risk()._kind_of(by) == "member" else caller.MEMBER
    with _lock:
        b = db.business(bid) or b
        act = business_change.active(bid)
        if act and (act.get("kind") == KIND and (act["status"] == "waiting"
                                                 or _stage_i(b.get("stage")) <= _stage_i("assemble"))
                    or act["status"] == "running" and act.get("kind") != "description"
                    and _stage_i(act.get("entry_stage")) <= _stage_i(ENTRY)
                    and _stage_i(b.get("stage")) <= _stage_i(ENTRY)):
            db.x("UPDATE risk_versions SET change_id=? WHERE id=?", (act["id"], vid))
            _attach_owed(bid, act["id"])
            out = {"status": "ride", "change": act}
        elif act:
            db.x("UPDATE risk_versions SET change_id=? WHERE id=?", (OWED, vid))
            return {"status": "owed", "change": act}
        else:
            why = needs_rebuild_words(b, version)
            try:
                c = business_change.request(b, {"summary": _clip(WORDS["change_summary"].format(
                    seq=version.get("seq", "?"), why=why), 1990), "kind": KIND}, who, internal=True, entry=ENTRY,
                    start=False)
            except business_change.Busy as e:
                db.x("UPDATE risk_versions SET change_id=? WHERE id=?", (OWED, vid))
                return {"status": "owed", "change": e.change}
            db.x("UPDATE risk_versions SET change_id=? WHERE id=?", (c["id"], vid))
            _attach_owed(bid, c["id"])
            out = {"status": "rebuild", "change": c}
    if out["status"] == "rebuild":
        business_change.try_start(business_change.get(out["change"]["id"]))
        out["change"] = business_change.get(out["change"]["id"])
    events.state(bid, "risk")
    return out


def release_rebuild(b: dict, levers: dict) -> bool:
    try:
        if not _on() or not (b or {}).get("id"):
            return False
        from . import business_change
        bid = b["id"]
        b = db.business(bid) or b
        if not unbuilt(b):
            return False
        risk = _risk()
        mark = int(rebuilt_mark(b).get("version_id") or 0)
        first = (db.q1("SELECT MIN(id) id FROM risk_versions WHERE business_id=? AND change_id IS NOT NULL AND id>?",
                       (bid, mark)) or {}).get("id")
        if not first:
            return False
        prev = db.q1("SELECT levers FROM risk_versions WHERE business_id=? AND id<? ORDER BY id DESC LIMIT 1",
                     (bid, int(first)))
        built = risk.norm_levers(db.jload(prev["levers"], {}))[0] if prev else copy.deepcopy(risk.DEFAULT)
        if needs_rebuild(b, built, levers):
            return False
        waiting, did = [], False
        with _lock:
            for r in db.q("SELECT DISTINCT change_id FROM risk_versions WHERE business_id=? AND change_id IS NOT NULL "
                          "AND id>?", (bid, mark)):
                cid = int(r["change_id"])
                c = None if cid == OWED else business_change.get(cid)
                if c and c.get("kind") == KIND and c.get("status") == "running":
                    continue
                if c and c.get("kind") == KIND and c.get("status") == "waiting":
                    waiting.append(c)
                    continue
                db.x("UPDATE risk_versions SET change_id=NULL WHERE business_id=? AND change_id=? AND id>?",
                     (bid, cid, mark))
                did = True
        for c in waiting:
            try:
                business_change.cancel(c, "the app", replaced=True, only_if="waiting")
                did = True
            except LookupError:
                pass
        if did:
            if not unbuilt(db.business(bid) or b) and \
                    str(_meta(db.business(bid) or b).get("fit_error") or "").startswith(WORDS["fit_hold"][:30]):
                db.merge_meta(bid, fit_error=None, fit_retry_at=None)
            events.emit("supervisor", WORDS["released_event"], business_id=bid)
            events.state(bid, "risk")
        return did
    except Exception as e:
        try:
            events.emit("error", f"the risk strategy's rebuild could not be released: {type(e).__name__}: {e}"[:300],
                        business_id=(b or {}).get("id"))
        except Exception:
            pass
        return False


def needs_rebuild_words(b: dict, version: dict) -> str:
    """Why version `version` needs the rebuild, for the change's summary: its journal rows in words."""
    try:
        risk = _risk()
        rows = db.q("SELECT lever, frm, dst FROM risk_journal WHERE version_id=? ORDER BY id", (int(version["id"]),))
        return _clip("; ".join(risk.change_words_of(r["lever"], db.jload(r["frm"], None), db.jload(r["dst"], None))
                               for r in rows) or "the reconstruction's signals changed", 600)
    except Exception:
        return "the reconstruction's signals changed"


def owed_tick(b: dict) -> bool:
    """orchestrator.business_tick: a waiting `risk` change the robot already covered ends done; the OWED rebuild is filed once no change is active."""
    try:
        if not (b or {}).get("risk_brief"):
            return False
        from . import business_change
        bid = b["id"]
        b = db.business(bid) or b
        act = business_change.active(bid)
        if act and act.get("kind") == KIND and act["status"] == "waiting":
            car = carried(act["id"])
            if car and int(rebuilt_mark(b).get("version_id") or 0) >= int(car["id"]):
                return bool(business_change._end(act, "done", WORDS["covered"].format(seq=car.get("seq")),
                                                 by="the app"))
            return False
        p = _pending(bid)
        if not p or p.get("change_id") != OWED or act:
            return False
        with _lock:
            p = _pending(bid)
            if not p or p.get("change_id") != OWED or business_change.active(bid):
                return False
            if int(rebuilt_mark(b).get("version_id") or 0) >= int(p["id"]) or not _on():
                db.x("UPDATE risk_versions SET change_id=NULL WHERE business_id=? AND change_id=?", (bid, OWED))
                events.state(bid, "risk")
                return False
            try:
                c = business_change.request(b, {"summary": _clip(WORDS["change_summary"].format(
                    seq=p["seq"], why=needs_rebuild_words(b, p)), 1990), "kind": KIND}, caller.MEMBER, internal=True,
                    entry=ENTRY, start=False)
            except business_change.Busy:
                return False
            _attach_owed(bid, c["id"])
        events.emit("supervisor", WORDS["owed_event"].format(seq=c["seq"]), business_id=bid)
        business_change.try_start(business_change.get(c["id"]))
        events.state(bid, "risk")
        return True
    except Exception as e:
        events.emit("error", f"the risk strategy's rebuild could not be filed: {type(e).__name__}: {e}"[:300],
                    business_id=(b or {}).get("id"))
        return False


def ride_running(b: dict) -> dict | None:
    """orchestrator._risk_fit_held: a version owed behind a RUNNING change is now carried by it (its menu goes back to Collect data) → that change; None when no running change can carry it."""
    from . import business_change
    bid = b["id"]
    with _lock:
        act = business_change.active(bid)
        if not act or act["status"] != "running":
            return None
        _attach_owed(bid, act["id"])
        return act


def on_change_status(c: dict, status: str | None = None) -> None:
    """business_change: ANY change started or ended."""
    try:
        bid = c.get("business_id")
        b = db.business(bid)
        if not b or not b.get("risk_brief"):
            return
        status = status or c.get("status")
        if status == "running":
            if c.get("kind") != "description" and _stage_i(c.get("entry_stage")) <= _stage_i(ENTRY):
                _attach_owed(bid, c["id"])
            if str(_meta(b).get("fit_error") or "").startswith(WORDS["fit_hold"][:30]):
                db.merge_meta(bid, fit_error=None, fit_retry_at=None)
        elif status == "done":
            car = carried(c["id"])
            if car and int(rebuilt_mark(b).get("version_id") or 0) < int(car["id"]):
                db.x("UPDATE risk_versions SET change_id=? WHERE change_id=?", (OWED, c["id"]))
                events.emit("supervisor", WORDS["undone_event"].format(seq=c.get("seq")), business_id=bid)
        events.state(bid, "risk")
    except Exception as e:
        events.emit("error", f"the risk strategy after business change #{c.get('seq')}: {e}"[:300],
                    business_id=c.get("business_id"))


def on_change_cancelled(c: dict, who: str = "", *, replaced: bool = False) -> None:
    """business_change.cancel (any change)."""
    try:
        bid = c["business_id"]
        b = db.business(bid)
        if not b or not carried(c["id"]):
            return
        if c.get("kind") != KIND:
            db.x("UPDATE risk_versions SET change_id=? WHERE change_id=?", (OWED, c["id"]))
        else:
            db.x("UPDATE risk_versions SET change_id=NULL WHERE change_id=?", (c["id"],))
            if str(_meta(b).get("fit_error") or "").startswith(WORDS["fit_hold"][:30]):
                db.merge_meta(bid, fit_error=None, fit_retry_at=None)
            if not replaced:
                db.notify(bid, "info", WORDS["cancel_notice"].format(name=b.get("name") or bid, seq=c.get("seq"),
                                                                     who=who or "you"))
        events.state(bid, "risk")
    except Exception as e:
        events.emit("error", f"the risk strategy after cancelling change #{c.get('seq')}: {e}"[:300],
                    business_id=c.get("business_id"))


def rebuilt(b: dict, note: Any, *, run_id: str | None) -> dict:
    from . import cost_structure
    bid = b["id"]
    b = db.business(bid) or b
    if not isinstance(note, str) or not 10 <= len(note.strip()) <= NOTE_MAX or CONTROL_RE.search(note):
        raise Invalid([WORDS["rebuilt_note"]])
    p = unbuilt(b)
    if not p:
        raise Invalid([WORDS["rebuilt_none"]])
    run = _run(run_id)
    if run.get("kind") != "main" or p.get("change_id") == OWED or p.get("cstatus") != "running":
        raise Invalid([WORDS["rebuilt_run"]])
    if b.get("stage") not in ("collect", "assemble"):
        raise Invalid([WORDS["rebuilt_stage"]])
    started = cost_structure._run_start(run, queued=True)
    if p.get("run_id") != run_id and started and started < float(p["created_at"]):
        if run.get("thread_id"):
            db.merge_meta(bid, risk_fresh_thread=run["thread_id"])
        raise Invalid([WORDS["rebuilt_late"].format(seq=p["seq"])])
    lab = db.q1("SELECT lr.* FROM label_reports lr LEFT JOIN runs r ON r.id=lr.run_id WHERE lr.business_id=? AND "
                "COALESCE(r.kind,'')!='scheduler' ORDER BY lr.id DESC LIMIT 1", (bid,)) or {}
    if float(lab.get("at") or 0) < float(p["created_at"]):
        raise Invalid([WORDS["rebuilt_labels"].format(seq=p["seq"])])
    now = time.time()
    upd: dict[str, Any] = {"risk_rebuilt": {"version_id": p["id"], "seq": p["seq"], "at": now, "run_id": run_id,
                                            "note": _clip(note, NOTE_MAX)},
                           "p34_context_refresh": {"at": now, "by": "the app",
                                                   "why": f"the outcomes were rebuilt for the risk strategy (version "
                                                          f"{p['seq']})"}}
    if str(_meta(b).get("fit_error") or "").startswith(WORDS["fit_hold"][:30]):
        upd.update(fit_error=None, fit_retry_at=None)
    db.merge_meta(bid, **upd)
    try:
        ref_part = _risk()._part("risk_reference")
        if ref_part is not None and hasattr(ref_part, "on_rebuilt"):
            ref_part.on_rebuilt(db.business(bid) or b)
    except Exception:
        pass
    events.emit("system", f"the robot rebuilt the outcomes for the risk strategy (version {p['seq']}): "
                          f"{_clip(note, 200)}", business_id=bid, run_id=run_id)
    try:
        from . import risk_journal
        risk_journal.write_file(db.business(bid) or b)
    except Exception:
        pass
    events.state(bid, "risk")
    return {"ok": True, "status": "rebuilt", "version": p["seq"], "note": WORDS["rebuilt_ok"].format(seq=p["seq"])}



def _side_active(bid: str, which: str = "") -> dict | None:
    for r in db.q("SELECT id, kind, title, meta FROM runs WHERE business_id=? AND kind='main' AND status IN "
                  "('queued','running') ORDER BY created_at DESC", (str(bid),)):
        if (which != "strategy" and is_paths_run(r)) or (which != "paths" and is_step_run(r)):
            return r
    return None


def busy(b: dict) -> dict | None:
    """The Risk tab's `busy`: {line, run_id} while a step run works, a proposal is counted or the rebuild runs."""
    try:
        bid = b["id"]
        r = _side_active(bid)
        if r:
            first = "_first" if _base_title(r) in (FIRST_PATHS_TITLE, FIRST_STEP_TITLE) else ""
            return {"line": WORDS[("busy_paths" if is_paths_run(r) else "busy_step") + first], "run_id": r["id"]}
        if db.q1("SELECT 1 FROM risk_proposals WHERE business_id=? AND kind='setup' AND status='checking' LIMIT 1",
                 (bid,)):
            return {"line": WORDS["busy_checking"], "run_id": None}
        if b.get("risk_brief"):
            p = unbuilt(b)
            if p and p.get("cstatus") == "running":
                return {"line": WORDS["busy_rebuild"].format(seq=p.get("cseq")), "run_id": None}
    except Exception:
        pass
    return None


def context(b: dict) -> dict | None:
    try:
        risk = _risk()
        out: dict[str, Any] = {}
        if b.get("risk_brief"):
            from . import risk_journal
            line, tail = risk.robot_line(b), risk_journal.tail(b["id"])
            if line or tail:
                out.update(line=line, tail=tail, rule=risk.WORDS["never_again"])
            held = fit_hold(b)
            if held:
                out["hold"] = held
                ref_part = risk._part("risk_reference")
                merge = ref_part.merge_lines(b) if ref_part is not None and hasattr(ref_part, "merge_lines") else []
                if merge:
                    out["merge"] = merge
        if _on():
            if paths_pending(b):
                out["paths_step"] = True
            if b.get("stage") == "collect" and required(b):
                out["required"] = True
                if step_pending(b):
                    out["risk_step"] = True
            if _meta(b).get(ADMIT_KEY):
                try:
                    adm = _admit_context(b)
                    if adm:
                        out["admit"] = adm
                    kept = _kept_out(b)
                    if kept:
                        out["kept_out"] = kept[1]
                except Exception:
                    out.pop("admit", None)
        return out or None
    except Exception:
        return None


def schema_view() -> dict:
    return {"paths": {"example": PATHS_EXAMPLE, "rules": PATHS_RULES, "file": PATHS_FILE},
            "propose": {"example": PROPOSAL_EXAMPLE, "rules": PROPOSAL_RULES, "file": PROPOSAL_FILE}}



def assess(b: dict, who: str, *, app: bool = False, backfill: dict | None = None) -> dict:
    with _lock:
        return _assess_locked(b, who, app=app, backfill=backfill)


def _assess_locked(b: dict, who: str, *, app: bool = False, backfill: dict | None = None) -> dict:
    bid = b["id"]
    if not _on():
        return {"said": WORDS["assess_off"], "run_id": None, "reason": "off"}
    act = _side_active(bid)
    if act:
        return {"said": WORDS["assess_busy"], "run_id": act["id"], "reason": "busy"}
    cur = db.business(bid) or b
    a0 = _assess(cur)
    if assessing(cur) or (a0.get("queued_at") and not a0.get("done") and (app or a0.get("by") == BY_BACKFILL)):
        return {"said": WORDS["assess_busy"], "run_id": a0.get("run_id"), "reason": "busy"}
    if counting(cur):
        return {"said": WORDS["busy_checking"], "run_id": None, "reason": "count"}
    key, fields = _place_reason(cur)
    if app and key:
        return {"said": reason_words(key, fields), "run_id": None, "reason": key}
    new: dict[str, Any] = {"at": time.time(), "by": who}
    mark = backfill or a0.get("backfill")
    if mark:
        new["backfill"] = mark
    old_step = _meta(cur).get("risk_step")
    db.merge_meta(bid, risk_assess=new, risk_step=None)
    rid = _assess_start(db.business(bid) or cur)
    if app and not rid:
        now_a = _assess(db.business(bid) or cur)
        if now_a.get("at") == new["at"] and now_a.get("by") == who and not now_a.get("queued_at") \
                and not now_a.get("done"):
            db.merge_meta(bid, risk_assess=a0 or None, risk_step=old_step)
        return {"said": WORDS["assess_later"], "run_id": None, "reason": "later"}
    events.state(bid, "risk")
    if rid:
        paths_first = _assess(db.business(bid) or cur).get("phase") == "paths"
        return {"said": WORDS["assess_paths_first" if paths_first else "assess_started"], "run_id": rid, "reason": ""}
    return {"said": reason_words(key, fields), "run_id": None, "reason": key or "later"}


def _assess_start(b: dict) -> str | None:
    from . import orchestrator
    a = _assess(b)
    if not a or a.get("queued_at") or a.get("done") or _place_reason(b)[0]:
        return None
    if any(p["status"] in DONE_STATUSES for p in _proposals(b["id"], float(a.get("at") or 0))):
        return None
    if _spent(b, "risk_step", _step_since(b)):
        return None
    if _first_menu(b):
        return _start_first(b, a)
    if b.get("status") == "waiting_data":
        why = orchestrator.status_reason_full(b) or b.get("status_reason") or ""
        orchestrator.set_status(b["id"], "running")
        rid = take_blocked(b, why, _meta(b).get("waiting_reason") or "waiting_data", waiting=True)
        if not rid:
            orchestrator.set_status(b["id"], "waiting_data", why)
    else:
        rid = queue_step(b)
    if rid:
        db.merge_meta(b["id"], risk_assess={**_assess(db.business(b["id"]) or b), "queued_at": time.time(),
                                            "run_id": rid, "place": b.get("stage")})
    return rid


def _start_first(b: dict, a: dict) -> str | None:
    """Start the assessment at a first menu, in place."""
    from . import orchestrator
    bid, meta, now, st = b["id"], _meta(b), time.time(), b.get("status")
    why = orchestrator.status_reason_full(b) or b.get("status_reason") or ""
    old = meta.get("risk_step_blocked")
    reuse = st != "waiting_data" and isinstance(old, dict) and old.get("stage") == FIRST         and old.get("entered") == _entered(b, FIRST) and float(old.get("at") or 0) >= float(a.get("at") or 0)
    if reuse:
        kept = old
    else:
        kept = {"explain": str(why)[:2000], "at": now, "stage": FIRST, "entered": _entered(b, FIRST),
                "reason": str(meta.get("waiting_reason") or "waiting_data"), "status": st,
                "status_at": meta.get("status_at")}
        if st == "waiting_data":
            kept["was"] = {k: meta.get(k) for k in WAIT_KEYS}
    phase = "paths" if _needs_paths(b) else "strategy"
    if phase == "paths" and int(a.get("paths_n") or 0) >= STEP_RUNS_MAX:
        _mark_done(b, a, "spent")
        return None
    new = {**a, "queued_at": now, "phase": phase, "place": FIRST}
    db.merge_meta(bid, risk_step_blocked=kept, risk_assess=new)
    if st != "running":
        orchestrator.set_status(bid, "running")
    rid = _queue_phase(db.business(bid) or b, new)
    if not rid:
        db.merge_meta(bid, risk_step_blocked=old if isinstance(old, dict) else None, risk_assess=a)
        _restore(db.business(bid) or b, kept)
        return None
    return rid


_stale: dict[str, float] = {"at": 0.0}


def _stale_wait(a: dict) -> bool:
    try:
        from . import schedule
        started = float(schedule.STARTED_AT)
        if float(a.get("at") or 0) >= started:
            return False
        now = time.time()
        return now - started < float(_risk().CALIBRATION["backfill_quiet_s"]) or now - _stale["at"] < 60
    except Exception:
        return False


def on_tick(b: dict, event: str, **kw: Any) -> None:
    if event != "tick":
        return
    cur = db.business(b["id"]) or b
    if _meta(cur).get("risk_step_waits") and not counting(cur):
        _resume(cur["id"])
        cur = db.business(b["id"]) or cur
    a = _assess(cur)
    if a.get("queued_at") and not a.get("done") and a.get("place") == FIRST:
        _tick_first(cur, a)
        cur = db.business(b["id"]) or cur
        a = _assess(cur)
    elif a and not a.get("done") and a.get("by") == BY_BACKFILL and a.get("backfill"):
        _tick_app(cur, a)
        cur = db.business(b["id"]) or cur
        a = _assess(cur)
    if a and a.get("queued_at") and not a.get("done") and a.get("place") != FIRST \
            and a.get("by") != BY_BACKFILL \
            and not _side_active(cur["id"], "strategy") and not counting(cur) \
            and not _proposals(cur["id"], float(a.get("at") or 0)):
        from . import orchestrator
        if not orchestrator.main_active(cur["id"]) and not orchestrator.deciding(cur["id"]):
            a = {k: v for k, v in a.items() if k not in ("queued_at", "run_id")}
            db.merge_meta(cur["id"], risk_assess=a)
            cur = db.business(b["id"]) or cur
    if a and not a.get("queued_at") and not a.get("done") and a.get("by") != BY_BACKFILL and not _stale_wait(a):
        if _assess_start(cur):
            try:
                from . import schedule
                if float(a.get("at") or 0) < float(schedule.STARTED_AT):
                    _stale["at"] = time.time()
            except Exception:
                pass
        cur = db.business(b["id"]) or cur
    kept = _kept_wait(cur)
    if kept and isinstance(kept.get("was"), dict) and cur.get("status") in ("running", "idle") \
            and not assessing(cur) and _spent(cur, "risk_step", _step_since(cur)) and not counting(cur):
        from . import orchestrator
        if not orchestrator.main_active(cur["id"]) and not orchestrator.deciding(cur["id"]):
            _after(cur)



def review(b: dict, now: float, apply: bool) -> list[dict]:
    """A business that stands at Collect data because a signal is not admitted and nothing proposed it → the risk strategy run is started (`_review_admission`: `risk_admission_waits`)."""
    out: list[dict] = []
    try:
        out += _review_admission(b, now, apply)
    except Exception as e:
        try:
            events.emit("error", f"the review of a signal that waits for admission: {type(e).__name__}: {e}"[:300],
                        business_id=(b or {}).get("id"))
        except Exception:
            pass
    if not b.get("risk_brief"):
        return out
    p = unbuilt(b)
    if not p or p.get("change_id") == OWED or p.get("cstatus") in ("waiting", "running"):
        return out
    if apply:
        db.x("UPDATE risk_versions SET change_id=? WHERE id=?", (OWED, p["id"]))
    out.append({"check": "risk_hold_no_change", "problem": WORDS["review_hold"],
                "evidence": f"risk strategy version {p['seq']}; the change that carried it is "
                            f"{p.get('cstatus') or 'gone'}",
                "fix": "the rebuild is owed again: a business change is filed at the next tick",
                "applied": bool(apply)})
    return out


def command_refusal(cmd: str, body: Any, ctx: dict) -> str | None:
    """A paths run or a risk strategy run searches, assesses and proposes — it builds nothing: no fit, no trade, no labels report, no cost structure, no menu command."""
    if not ctx.get("run_id") or not (cmd in BLOCKED_COMMANDS or cmd.startswith(BLOCKED_PREFIXES)):
        return None
    r = db.q1("SELECT kind, title, meta, created_at FROM runs WHERE id=?", (ctx["run_id"],))
    if r and (is_paths_run(r) or is_step_run(r) or in_assess(r, ctx.get("b"))):
        return WORDS["step_only"].format(cmd=cmd.replace("_", " "))
    return None


def _cmd_schema(ctx, body):
    return schema_view()


def _doc_of(body: Any) -> Any:
    return body.get("doc") if isinstance(body, dict) and "doc" in body else body


def _cmd_paths(ctx, body):
    from .agent_api import Bad, _b, _emit
    b = _b(ctx)
    if ctx.get("script") or not ctx.get("run_id"):
        raise Bad(WORDS["script"])
    run = _run(ctx["run_id"])
    main = run.get("kind") == "main" and (run.get("role") or "") == ""
    side = is_paths_run(run) or is_step_run(run) or in_step(run, b) or in_assess(run, b)
    if main and not side and b.get("stage") == "discover" and paths_required(b) and not in_paths(run, b):
        if not paths_done(b):
            raise Bad(WORDS["paths_own_run"])
    if not (side or (main and b.get("stage") in ("discover", "collect"))):
        raise Bad(WORDS["paths_run"])
    try:
        out = file_paths(b, _doc_of(body), run_id=ctx["run_id"])
    except Invalid as e:
        _emit(ctx, "error", "outcome paths rejected:\n" + "\n".join(e.errors[:20]))
        raise Bad(e.errors) from None
    _emit(ctx, "tool", f"outcome paths recorded ({out['checks'].get('n', 0)} paths)")
    return out


def _cmd_propose(ctx, body):
    from .agent_api import Bad, _b, _emit
    b = _b(ctx)
    if ctx.get("script") or not ctx.get("run_id"):
        raise Bad(WORDS["script"])
    if not in_step(_run(ctx["run_id"]), b):
        raise Bad(WORDS["propose_run"])
    try:
        out = propose(b, _doc_of(body), run_id=ctx["run_id"])
    except Invalid as e:
        _emit(ctx, "error", "risk proposal rejected:\n" + "\n".join(e.errors[:20]))
        raise Bad(e.errors) from None
    _emit(ctx, "tool", f"risk proposal {out['status']}"
          + (f": question #{out['asked']} for the member" if out.get("asked") else ""))
    return out


def _cmd_rebuilt(ctx, body):
    from .agent_api import Bad, _b, _emit
    b = _b(ctx)
    if ctx.get("script") or not ctx.get("run_id"):
        raise Bad(WORDS["script"])
    try:
        out = rebuilt(b, (body or {}).get("note") if isinstance(body, dict) else None, run_id=ctx["run_id"])
    except Invalid as e:
        raise Bad(e.errors) from None
    _emit(ctx, "tool", f"outcomes rebuilt for the risk strategy: version {out['version']}")
    return out


def register_agent_commands() -> None:
    """`hcb risk schema | paths | propose | rebuilt` (risk.register_routes calls it once)."""
    from .agent_api import HANDLERS, handler
    for name, fn in zip(COMMANDS, (_cmd_schema, _cmd_paths, _cmd_propose, _cmd_rebuilt)):
        if name not in HANDLERS:
            handler(name)(fn)


router = APIRouter()


@router.post("/api/businesses/{bid}/risk/assess")
def post_assess(bid: str, request: Request = None):
    from . import archive
    risk = _risk()
    b = db.business(bid)
    if not b:
        raise HTTPException(404, "unknown business")
    archive.refuse_if_archived(b, WORDS["archived"])
    who, _source, is_agent = risk._who(request)
    if is_agent:
        raise HTTPException(403, WORDS["assess_member"])
    risk.refuse_guest(request)
    out = assess(b, who)
    return {"said": out["said"], "run_id": out["run_id"], "view": risk.view(db.business(bid) or b)}
