from __future__ import annotations

import json
import os
import re
import threading
import time
from typing import Any

from . import caller, db, events, outcome_audit, workflow_schema
from .outcome_audit import MIN_COMPARABLE

CATEGORY = "outcome_choice"
DAY = 86400.0
OPTIONS_MAX = 4
REC = " (recommended)"
REC_DASH = " — recommended"
FINDING_TEXT_MAX = 700
BODY_MAX = 9000
HISTORY_SHOWN = 6
REREVIEWS_KEPT = 10
SHARE_MOVE = 0.1
COUNT_MOVE = 0.25
COMPARABLE_FIRST = MIN_COMPARABLE
OWN_FIRST = 5
METHODS_WATCHED = 2
STATED_KEYS = ("stated", "stated_text", "stated_plain", "declares")
REVIEW_PREFIX = "review:"
TRUST = ("ours", "observed", "calculated", "speculated", "unstated")
BLANK_CAUSE = "outcome question"
APP_BLANK_CAUSE = "transition:contradicted"
VOID_BACK_S = 7 * DAY
VOID_CHECK_S = 600.0
QUIET_S = DAY
BELL_GAP_S = DAY
BELL_AT = "outcome_choice_bell_at"
QUIET_WHY_MAX = 750
COMPOSE_TRIES = 3
PENDING_DAYS = 1
_locks: dict[str, threading.RLock] = {}
_locks_guard = threading.Lock()

WORDS = {
    "title": "The app measured the outcomes of “{name}”: what should P34 be sent?",
    "title_review": "{who} questioned the outcomes of “{name}”: what should P34 be sent?",
    "intro": ("The app measured this history's outcomes itself (its outcome audit, {when}: every past deal and sale "
              "counted one by one) and found {what} about whether they are right. Nothing changes until you answer: "
              "P34 is sent {sent} as now, and no fit, menu or trade waits for this."),
    "intro_review": ("{who} of the outcomes found {what}. Nothing changes until you answer: P34 is sent {sent} as now, "
                     "and no fit, menu or trade waits for this."),
    "review_who": {"one": "A senior review", "several": "Senior reviews"},
    "review_what": {"one": "a blocking problem that names a labelling method",
                    "several": "{n} blocking problems that name labelling methods"},
    "intro_sent": {"all": "every outcome", "some": "the outcomes"},
    "one": "a problem", "several": "{n} problems",
    "replaces": "This question replaces question #{tid}: {why}.",
    "replaces_new": "a new finding came since, and one question covers them all",
    "replaces_void": "a finding withdrawn before is asked again, and one question covers them all",
    "replaces_moved": "the robot relabelled again deals of a method you left blank, and the choices read as they do now",
    "replaces_tab": ("the methods left blank were changed on the Data tab since ({who}: now {now}, was {was}) — what "
                     "it said about the robot's relabel no longer holds; the choices read as they do now"),
    "relabel_open": ("Not chosen on yet — since your answer the robot relabelled outcomes of a method you left blank: "
                     "{why}."),
    "replaces_gone": "{n} of its findings are gone since",
    "replaces_gone_one": "1 of its findings is gone since",
    "replaces_back": "{n} of its findings are back since",
    "replaces_stated": "what the robot states about its labels changed since, and so did the choices",
    "replaces_unjudged": ("whether the audit judges its findings changed since (or which ids label their deals now), "
                          "and so did the choices"),
    "again": ("You answered this on {date}: “{answer}” ({did}). The re-review found it changed: {why}. The new numbers "
              "are below."),
    "again_plain": "You answered this on {date}: “{answer}” ({did}). It is asked again — the numbers now are below.",
    "no_answer": "no answer",
    "again_gone": ("You answered this on {date}: “{answer}” ({did}). The re-review found the finding gone: {why}. "
                   "Keep your choice, or undo it."),
    "again_gone_since": ("You answered this on {date}: “{answer}” ({did}). The finding is gone since: {why}. Keep your "
                         "choice, or undo it."),
    "again_void": "{name} was asked in question #{tid} on {asked} and withdrawn on {date}; it is asked again: {why}.",
    "again_void_day": "{name} was asked in question #{tid} and withdrawn on {date}; it is asked again: {why}.",
    "again_void_this": "This finding",
    "h_found": "What was measured:",
    "h_concerns": "How much of the history it concerns:",
    "h_unknown": "What is not known:",
    "h_stated": "What the robot states:",
    "h_options": "What P34 would be sent with each answer (counted now from the tables, the way the request is built):",
    "h_robot": "What the robot is doing:",
    "h_after": "After you answer:",
    "finding": "- [{tag}] {text}",
    "finding_gone": "- [gone] {text}",
    "unjudged": {"unnamed": "not judged since {date}: the robot stopped naming the cross-check table in its labels "
                            "report",
                 "unread": "not judged since {date}: the cross-check table the robot names could not be read "
                           "({detail})",
                 "few": "not judged since {date}: only {n} of its deals can be compared with better evidence now "
                        "({min} needed)",
                 "own": "not judged since {date}: only {n} of your own settled trades are compared with it now "
                        "({min} needed)",
                 "renamed": "not judged since {date}: the robot renamed or dropped the method — {n} of the deals it "
                            "labelled are labelled by {detail} now"},
    "unjudged_brief": {"unread": "not judged since {date}: the cross-check table the robot names could not be read",
                       "few": "not judged since {date}: fewer than {min} of its deals can be compared with better "
                              "evidence now",
                       "own": "not judged since {date}: fewer than {min} of your own settled trades are compared with "
                              "it now",
                       "renamed": "not judged since {date}: the robot renamed or dropped the method — the deals it "
                                  "labelled are labelled by {detail} now"},
    "unjudged_tail": " — it stays asked until the method is judged again",
    "unjudged_tail_renamed": " — it stays asked until you answer, or until the method labels its deals again",
    "unjudged_tail_class": (" — no method id labels those deals now, so leaving a method blank cannot leave them out "
                            "(P34 is sent their outcomes); it stays asked until you answer, or until the method "
                            "labels its deals again"),
    "finding_declares": "the robot's labels report declares other exit evidence; by the outcome classes in the "
                        "tables the finding stays",
    "finding_declares_rule": "the robot changed the write-off rule and you have not applied that; the finding is "
                             "judged on your rule",
    "finding_unjudged": "  ({line})",
    "tag_serious": "serious", "tag_review": "a senior review's blocking finding",
    "c_split": ("the outcomes before menu {menu}: {deals} ({share} of the labelled) in {mb} menus, and {da} in the "
                "{ma} menus from it on"),
    "c_deals": {"one": "{n} labelled deal", "many": "{n} labelled deals"},
    "c_method": "{method}: {deals} ({share} of the labelled){menus}{rows}",
    "c_rows": {"one": ", and {n} labelled row in the whole history", "many": ", and {n} labelled rows in the whole history"},
    "c_method_other": ("{method}: its labelled deals are not counted one by one (the audit counts the {cap} methods "
                       "with the most deals apart, the rest — {deals} — together){rows}"),
    "c_menus": ", in menus {first} to {last}",
    "c_menus_kept": ", in menus {first} to {last} of the newest {n} (the audit lists no older one by menu)",
    "c_all": "the whole history: {deals} labelled deals in {menus} menus",
    "u_compare": ("whether {methods}'s outcomes are right — nothing compares them with better evidence yet (0 "
                  "comparable deals)"),
    "u_compared": "{method} can be compared with better evidence on {n} deals",
    "u_writeoffs": ("which of the deals without an outcome found no buyer at our ask: the tables show no unsold "
                    "deal{ours}, and no trade the app placed has settled to show one"),
    "u_writeoffs_ours": " (the {n} deals the history labels as own trades included)",
    "u_review": ("how many deals the reviewer's finding changes: it reads the labelling scripts and the data, it does "
                 "not measure them"),
    "u_own": "{n} trades the app placed have settled so far (the own trades the app has on record)",
    "u_own_labelled": ("the history labels {n} deals as own trades — the robot labelled them from the history, they "
                       "are not trades the app placed; the check against better evidence uses them as own trades, "
                       "the count of trades the app placed does not"),
    "o_keep": "Keep sending every outcome (as now)",
    "o_keep_set": "Keep what P34 is sent as it is (as now)",
    "o_blank": "Leave {methods}'s outcomes blank in what P34 is sent",
    "o_window": "Fit only from menu {menu} on",
    "o_rework": "Have the robot rework the method first",
    "o_rework_all": "Have the robot rework the outcomes first",
    "o_undo_blank": "Send {methods}'s outcomes again",
    "o_undo_window": "Send {window} again",
    "o_more": " — every fit then sends more history: it takes longer and costs more on P34",
    "h_rec": "Recommended:",
    "rec": "Recommended: “{label}”. {why}",
    "rec_window": ("From menu {menu} on the outcomes rest on better evidence than before it (mostly {after}, against "
                   "mostly {before}), so the older ones are best left out instead of mixed in."),
    "rec_window_same": ("From menu {menu} on the outcomes were obtained differently than before it, so the older ones "
                        "are best left out instead of mixed in."),
    "rec_window_then": ("P34 then learns from the menus from menu {menu} on — {lab} labelled rows in {menus} menus "
                        "now, instead of {lab_now} in {menus_now} — and from every menu added later. The older menus "
                        "stay in your data, and the amount can be changed on the Data tab at any time."),
    "rec_blank": "{why}, so {whose} are best left blank instead of taught to P34.",
    "rec_blank_why": {"method_failed": "{methods} {fail} the app's check against better evidence",
                      "own_contradicted": "Your own settled trades contradict {methods}",
                      "review": "A senior review's blocking finding names {methods}",
                      "split": "{methods} {label} only the side of the split that rests on weaker evidence"},
    "rec_blank_whose": {"its": "its outcomes", "their": "their outcomes", "all": "the outcomes of {methods}"},
    "rec_blank_then": ("P34 then learns from {lab} labelled rows instead of {lab_now}; the deals stay in the history, "
                       "without an outcome. The list can be changed on the Data tab at any time."),
    "rec_rework": ("No setting can leave these outcomes out{why}, so the robot is asked to rework how it labels them, "
                   "by the app's labelling standard; P34 is sent as now meanwhile."),
    "rec_rework_why": {"floors": " and still leave P34 enough history to fit",
                       "whole": " — the finding is about the whole history", "none": ""},
    "rec_keep_window": ("Your fit data amount already starts at menu {menu}, which leaves out the menus before the "
                        "split — nothing more needs to change."),
    "rec_keep_blank": "{methods} {is} already left blank in what P34 is sent — nothing more needs to change.",
    "rec_keep_sent": "What P34 is sent already leaves these outcomes out — nothing more needs to change.",
    "rec_keep_gone": "{what} gone, so nothing needs to change now.",
    "rec_gone_what": {"one": "The finding is", "many": "The findings are"},
    "side": {"ours": "own trades", "observed": "observed", "calculated": "calculated", "speculated": "speculated",
             "unstated": "not classified"},
    "opt_line": "{i}. “{label}”{rec}: {line}",
    "opt_rec": " — recommended",
    "sent": ("P34 would be sent {lab} labelled rows of {rows} history rows in {menus} menus{window}, and {sales} sales "
             "rows{left}."),
    "sent_window": " (the fit data amount: {what})",
    "sent_left": " — {what}",
    "sent_unsettled": (" Of them, {menus} unsettled menu{ms} ({lab} labelled row{ls}) {are} left out by P34{until}: "
                       "it learns from {s_lab} labelled rows in {s_menus} settled menus."),
    "sent_unsettled_learned": (" Of them, {menus} unsettled menu{ms} ({lab} labelled row{ls}) {are} learned by P34 as "
                               "open outcomes; the oldest stays unsettled {until}."),
    "then_settled": " These figures count the settled menus: P34 leaves the unsettled ones out{until}.",
    "left_blank": "{rows} rows labelled by {methods} left blank and {sales} of their sales rows dropped",
    "left_policy": "{rows} speculated or unclassified outcomes left blank by your outcome policy",
    "left_methods": "{rows} rows of the methods you left blank already",
    "menus_out": "{n} of the {total} menus sent now left out",
    "grows": ("It starts at menu {menu} and keeps every menu added later (the amount can be changed on the Data "
              "tab)."),
    "floors_ok": "P34 still gets enough history to fit (at least {mm} menus, and {q} outcomes at one quantity).",
    "floors_bad": "P34 could not fit on it: {why}.",
    "floor_none": "no labelled row",
    "floor_menus": "{n} menus (P34 needs at least {mm})",
    "floor_qty": "its best quantity has {n} labelled rows (P34 wants at least {q})",
    "rework": ("The robot reworks how it labels these outcomes, by the app's labelling standard, with the "
               "finding{s} above; P34 is sent as now meanwhile."),
    "undo_blank": "{methods}'s outcomes are sent again.",
    "undo_window": "The fit data amount goes back to {window}.",
    "keep": "Nothing changes.",
    "not_counted": "The app could not count the tables now ({why}) — the numbers come with the next question.",
    "uncounted_why": "no data/menus table it can read",
    "r_pass": "a labelling pass of the outcomes is at work ({ago})",
    "r_review": "a senior review of the outcomes is under way",
    "r_review_wait": ("a senior review of the outcomes waits for today's senior limit to free up — a senior review "
                      "you start replaces it"),
    "r_none": "nothing about this: it labels as before, and is told nothing until you answer",
    "r_review_items": ("the {whose} {what} open labelling item{s} it answers in its next labels report — fixed "
                       "(with a change in the labelling), disputed (then you decide) or pending"),
    "r_review_whose": {"one": "review's", "several": "reviews'"},
    "r_review_done": "it has answered {this} in its labels report; nothing more about {it} is asked of it",
    "r_review_accepted": "nothing about this: {this} {was} accepted as {it} {stand}",
    "r_review_void": "nothing about this: the review that found {it} read nothing",
    "r_review_closed": "nothing more about {this} is asked of it: {it} {is} closed",
    "r_review_held": "a senior review of the outcomes waits: {why} — it starts by itself as soon as it may",
    "after": ("Whatever you answer, the app looks at it again: {how}, or in {days} days at the latest. If the finding "
              "changed by then, you are asked again with the new numbers."),
    "after_backstop": "Whatever you answer, the app looks at it again in {days} days at the latest.",
    "after_how": {"split": "when the menus after the split have doubled",
                  "no_writeoffs": "when the labelled deals have doubled, or {own} trades the app placed have settled",
                  "method": "when the deals that can be compared with {method} have doubled (or reach {first}), or "
                            "{own} trades the app placed are compared with it"},
    "notify": "“{name}”: the app's outcome audit found {what} — choose what P34 is sent (question #{tid}).",
    "notify_review": "“{name}”: {who} of its outcomes found {what} — choose what P34 is sent (question #{tid}).",
    "notify_tail": "choose what P34 is sent (question #{tid}).",
    "event_ask": "question #{tid}: {title} ({ids})",
    "event_void": "the outcome question #{tid} is withdrawn: {why}",
    "event_refreshed": ("the outcome question #{tid} now says what the robot states about its findings today ({ids}) "
                        "— the same findings and choices, nothing asked again"),
    "void_gone": "its findings are gone",
    "task_void": ("Withdrawn by the app: the audit's next pass no longer finds {what} — nothing was changed, and P34 "
                  "is sent what it was sent before."),
    "task_void_what": {"one": "this finding", "many": "these findings"},
    "task_void_why": "Withdrawn by the app: {why}{stop} Nothing you chose was changed.",
    "gone_audit": {"one": "the audit's next pass no longer found it", "many": "the audit's next pass no longer found them"},
    "gone_fixed": "the robot's labels report{rep} says it fixed {it}{how}",
    "gone_fixed_rep": " #{n}",
    "gone_fixed_how": ": “{how}”",
    "gone_accepted": {"one": "it was accepted as it stands, by name", "many": "they were accepted as they stand, by name"},
    "gone_void": {"one": "its review was found to have read nothing", "many": "their review was found to have read nothing"},
    "gone_other": {"one": "its labelling item was closed then", "many": "their labelling items were closed then"},
    "gone_restored": ("the later review that reported {it} again was found to have read nothing; the robot's labels "
                      "report{rep} had fixed {it}"),
    "gone_finding": "{scope}: {why}",
    "task_void_rollback": ("Withdrawn by the app before it was rolled back to a version without the outcome audit: the "
                           "question was not answered, and nothing was changed by this. Once the app is updated, the "
                           "audit asks again if it still finds it."),
    "task_replaced_plain": "Replaced by the app with question #{tid} — nothing was changed by this.",
    "task_replaced_part": "Replaced by the app with question #{tid} — nothing was changed by this. {gone}",
    "task_part_gone": "Withdrawn instead: {list}{stop}",
    "task_part_one": "{name} — {why}",
    "task_replaced": "Replaced by the app with question #{tid}: the same findings with the audit's newer numbers.",
    "task_replaced_why": "Replaced by the app with question #{tid}, which asks the same findings: {why} — nothing was "
                         "changed by this.",
    "task_replaced_changed": ("Replaced by the app with question #{tid}, which asks the audit's findings as they are "
                              "now: {changes} — nothing was changed by this."),
    "task_replaced_gone": "{n} no longer found",
    "task_replaced_review": ("Replaced by the app with question #{tid}, which asks the findings as they are now — "
                             "{why}{added}; nothing you chose was changed."),
    "task_replaced_changed_review": ("Replaced by the app with question #{tid}, which asks the findings as they are now: "
                                     "{changes} — nothing was changed by this."),
    "task_replaced_review_added": "; {n} added",
    "task_replaced_added": "{n} added",
    "task_settled": ("Closed by the app: at most {n} of the {base} outcomes P34 is sent changed sides since your "
                     "answer, so there is nothing new to choose. Your choice stands; change it on the Data tab."),
    "task_replaced_finding": {"one": "finding", "many": "findings"},
    "did_keep": "nothing changed",
    "did_unmatched": "the answer named no option — nothing changed",
    "did_unmatched_relabel": ("the answer named no option — nothing changed, and the robot's relabel it asked about "
                              "is still open: the next question carries it, or set the methods left blank on the Data "
                              "tab"),
    "did_blank": "{methods}'s outcomes are left blank in what P34 is sent, from the next fit on",
    "did_window": ("P34 is sent the menus from menu {menu} on, from the next fit on — {n} menus when this was "
                   "answered, and every menu added later"),
    "did_window_count": ("P34 is sent the newest {n} menus, from the next fit on — menu {menu} is no longer in the "
                         "history, so the amount cannot start at it"),
    "did_window_short": ("nothing changed: from menu {menu} on the history has {n} menus now, and P34 needs at least "
                         "{mm} — the amount can be set on the Data tab"),
    "did_window_uncounted": ("nothing changed: the history could not be counted when the answer came, so the amount "
                             "could not start at menu {menu} — answer again, or set it on the Data tab"),
    "did_rework": "a labelling pass reworks the method (outcomes are sent as now meanwhile)",
    "did_rework_busy": "a labelling pass is already at work — it reads the finding in research/OUTCOME_AUDIT.md",
    "did_rework_busy_review": ("a labelling pass is already at work — the reviewer's finding is an open labelling item "
                               "its report answers"),
    "did_rework_refused": "the labelling pass could not start: {why}",
    "did_undo_blank": "{methods}'s outcomes are sent again, from the next fit on",
    "did_undo_window": "P34 is sent {window} again, from the next fit on",
    "did_failed": "it could not be applied ({why})",
    "did_dismissed": "the question was {how} without an answer — nothing changed",
    "dismissed_how": {"dismiss": "dismissed", "done": "marked done", "gone": "closed"},
    "anchored_notice": ("“{name}”: you answered “Fit only from menu {menu} on” (question #{tid}), and the app stored "
                        "that as “the newest {n} menus” — an amount that drops its oldest menu whenever one is "
                        "added{lost}. It now stores what you chose: P34 is sent the menus from menu {menu} on ({now} "
                        "now, and every menu added later), from the next fit on. You can change it on the Data tab at "
                        "any time."),
    "anchored_lost": ", so it had come to send only {n} of the {now} menus from menu {menu} on",
    "event_anchor_skipped": ("the answer “Fit only from menu {menu} on” (question #{tid}) stays stored as the newest "
                             "{n} menus: it cannot start at that menu now — {why}"),
    "event_dismissed": ("the outcome question #{tid} was {how} without an answer{by} — nothing changed; its findings "
                        "are looked at again (their re-review), never asked again unless they change"),
    "event_by": " by {who}",
    "event_reopened": "the outcome question #{tid} is open again — nothing changed meanwhile, its answer is awaited",
    "event_answer": "the outcome question #{tid}: {who} chose “{label}” — {did}",
    "rework_why": "The findings the member chose to have reworked:\n{lines}",
    "rework_audit": "- [the app's outcome audit — research/OUTCOME_AUDIT.md] {text}",
    "rework_review": ("- [a senior review's finding — research/SENIOR_REVIEW.md; open labelling item #{seq}, answer it "
                      "under `issues`] {text}"),
    "why_trigger": "re-review the choice on “{finding}” (question #{tid})",
    "rr_unchanged": "re-reviewed {date}: unchanged — looked at again when the data changes (its new triggers)",
    "rr_unchanged_end": "re-reviewed {date}: unchanged — {method} labels nothing any more, so no further re-review",
    "rr_unjudged": "re-reviewed {date}: {line} — your choice stands; looked at again when the data changes",
    "rr_older": ("re-reviewed {date}: the audit is of older tables (they changed since) — judged with the next "
                 "audit pass ({days} day at the latest)"),
    "why_pending": "re-review the choice on “{finding}” with the next audit pass (question #{tid})",
    "rr_asked": "re-reviewed {date}: changed ({why}) — asked again (question #{tid})",
    "rr_gone_kept": "re-reviewed {date}: the finding is gone ({why}) — your choice changed nothing to undo",
    "rr_settled": ("re-reviewed {date}: at most {n} of the {base} outcomes P34 is sent changed sides since your "
                   "answer — question #{tid} is closed, your choice stands; looked at again when the data changes"),
    "rr_moot": "nothing to re-review: the choice is {status}",
    "m_gone": "the finding is gone",
    "m_gone_review": "the reviewer's finding is {status} now",
    "m_reopened": "a later senior review reports it again",
    "m_serious": "it is no longer serious",
    "m_number": "{what} {old} → {new}",
    "m_comparable": "deals comparable with {method} {old} → {new}",
    "m_own": "own trades compared with {method} {old} → {new}",
    "m_settled": "own trades settled {old} → {new}",
    "m_stated": "the robot now states that every deal of {methods} sells",
    "m_stated_back": ("the robot states that every deal of {methods} sells, and a robot's statement no longer "
                      "withdraws a finding"),
    "status": {"asked": "asked", "answered": "answered", "superseded": "replaced by a newer question",
               "void": "withdrawn"},
}
CODE_WORDS = {"split": "The split", "no_writeoffs": "No write-offs", "review": "The reviewer's finding",
              "method_failed": "The failed method", "own_contradicted": "The method own trades contradict"}
NUMBER_WORDS = {"distance": "the split's distance", "share": "the share", "deals": "the deals",
                "deals_before": "the deals before the split", "deals_after": "the deals after it",
                "menus_before": "the menus before the split", "menus_after": "the menus from it on",
                "sold": "the sold deals", "written_off": "the written-off deals", "menu": "the split's menu",
                "labelled": "the labelled deals", "unknown": "the deals without an outcome",
                "comparable": "the deals compared with better evidence", "winners": "the real winners among them",
                "recall": "the real winners it finds", "false_share": "its false winners",
                "sign_agree": "winner or not agreeing", "median_error": "its median error",
                "compared": "the own trades compared with it", "agree": "the own trades agreeing with it",
                "median_ratio": "the median of realised ÷ labelled"}
RATE_KEYS = ("recall", "false_share", "sign_agree", "median_error")
WORDS_UI = {
    "head": "Your answers to the audit",
    "text": ("When the audit finds a serious problem, the app asks you what P34 is sent — nothing changes before you "
             "answer, and every answer is looked at again when the data changes."),
    "open": "Waiting for your answer: question #{tid}",
    "recommended": "The app recommends: “{label}”",
    "open_tip": "Open the question — what each answer sends P34 is in it",
    "held": "Your answer to question #{tid} is applied when the pause ends",
    "dismissed": "{how} without an answer — {who}, {ago}",
    "asked": "asked {ago}",
    "answered": "“{answer}” — {who}, {ago}",
    "result": "{did}",
    "rereviews": "Re-reviews",
    "triggers": "Looked at again",
    "none": "No question yet.",
    "withdrawn": "Withdrawn by the app {ago} (question #{tid}): the audit's next pass no longer found it",
    "withdrawn_many": "Withdrawn by the app {ago} (question #{tid}): the audit's next pass no longer found them",
    "replaced_gone": ("Replaced by the app {ago} (question #{tid}, by question #{new}): the audit's next pass no longer "
                      "found it"),
    "replaced_gone_many": ("Replaced by the app {ago} (question #{tid}, by question #{new}): the audit's next pass no "
                           "longer found them"),
    "withdrawn_result": "Nothing was changed — P34 is sent what it was sent before; if a finding comes back, you are "
                        "asked again.",
    "withdrawn_why": "Withdrawn by the app {ago} (question #{tid}): {why}",
    "replaced_gone_why": "Replaced by the app {ago} (question #{tid}, by question #{new}): {why}",
    "withdrawn_result_review": "Nothing you chose was changed — P34 is sent the history's labels as they are now.",
    "withdrawn_back": "Withdrawn by the app {ago} (question #{tid}) when an audit pass no longer found it",
    "withdrawn_back_many": "Withdrawn by the app {ago} (question #{tid}) when an audit pass no longer found them",
    "back_tail": " — the audit finds {what} again now",
    "back_what": {"one": "it", "some": "{n} of them"},
    "back_due": "You are asked again within minutes — nothing was changed meanwhile; P34 is sent what it was sent before.",
    "back_later": ("You are asked again from {date} if the audit still finds it (within a day of a withdrawal only a "
                   "change brings it back) — nothing was changed meanwhile; P34 is sent what it was sent before."),
    "back_next": ("You are asked again at this business's next audit pass — nothing was changed meanwhile; P34 is sent "
                  "what it was sent before."),
    "back_held": ("You are asked again once the pause ends and your answer to question #{tid} is applied — nothing was "
                  "changed meanwhile; P34 is sent what it was sent before."),
    "back_held_next": ("You are asked again at this business's next audit pass after your answer to question #{tid} "
                       "is applied — nothing was changed meanwhile; P34 is sent what it was sent before."),
    "withdrawn_rollback": ("Withdrawn by the app {ago} (question #{tid}) before the app was rolled back to a version "
                           "without the outcome audit — it was not answered"),
    "rollback_result": ("Nothing was changed by this; the audit asks again if it still finds it now that the app is "
                        "updated."),
    "finding_review": "a senior review's finding",
    "finding_open": "asked: question #{tid}, waiting for your answer",
    "finding_held": "answered: question #{tid}, applied when the pause ends",
    "finding_answered": "answered {ago} — your answer, and when it is looked at again, under “{head}”",
    "finding_dismissed": "its question {how} without an answer {ago} — nothing changed; asked again only if it "
                         "changes",
    "finding_back_due": "withdrawn in question #{tid}, found again — you are asked again within minutes",
    "finding_back_later": "withdrawn in question #{tid}, found again — you are asked again from {date} if it is still "
                          "found",
    "finding_back_next": "withdrawn in question #{tid}, found again — you are asked again at the next audit pass",
    "finding_back_held": ("withdrawn in question #{tid}, found again — you are asked again once the pause ends and "
                          "your answer to question #{held} is applied"),
    "finding_back_held_next": ("withdrawn in question #{tid}, found again — you are asked again at the next audit "
                               "pass after your answer to question #{held} is applied"),
}

db.register_schema("""
CREATE TABLE IF NOT EXISTS outcome_choices (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  business_id TEXT NOT NULL,
  finding_id TEXT NOT NULL,
  finding TEXT NOT NULL DEFAULT '{}',
  options TEXT NOT NULL DEFAULT '[]',
  task_id INTEGER,
  status TEXT NOT NULL DEFAULT 'asked',
  answer TEXT NOT NULL DEFAULT '',
  answered_by TEXT NOT NULL DEFAULT '',
  answered_at REAL,
  result TEXT NOT NULL DEFAULT '{}',
  parent_id INTEGER,
  created_at REAL NOT NULL,
  updated_at REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS outcome_choices_business ON outcome_choices(business_id, status);
""")
workflow_schema.BUSINESS_TABLES = (*workflow_schema.BUSINESS_TABLES,
                                   *(t for t in ("outcome_choices",) if t not in workflow_schema.BUSINESS_TABLES))


def enabled() -> bool:
    return os.environ.get("HCB_OUTCOME_CHOICE", "on").strip().lower() != "off"


def _lock(bid: str) -> threading.RLock:
    """The business's lock (one question a business: offer, the answer, the re-review, a put-away question)."""
    with _locks_guard:
        lk = _locks.get(bid)
        if lk is None:
            lk = _locks[bid] = threading.RLock()
        return lk



def _row(r: dict | None) -> dict | None:
    if not r:
        return None
    return {**r, "finding": db.jload(r.get("finding"), {}) or {}, "options": db.jload(r.get("options"), []) or [],
            "result": db.jload(r.get("result"), {}) or {}}


def get(cid: Any) -> dict | None:
    try:
        return _row(db.q1("SELECT * FROM outcome_choices WHERE id=?", (int(cid),)))
    except (TypeError, ValueError):
        return None


def rows(bid: str, status: str | None = None) -> list[dict]:
    if status:
        return [_row(r) for r in db.q("SELECT * FROM outcome_choices WHERE business_id=? AND status=? ORDER BY id",
                                      (bid, status))]
    return [_row(r) for r in db.q("SELECT * FROM outcome_choices WHERE business_id=? ORDER BY id", (bid,))]


def _set(cid: int, **kw: Any) -> None:
    for k in ("finding", "options", "result"):
        if k in kw and not isinstance(kw[k], str):
            kw[k] = db.jdump(kw[k])
    db.update("outcome_choices", "id", cid, {**kw, "updated_at": time.time()})


def _date(ts: float | None) -> str:
    return time.strftime("%Y-%m-%d", time.gmtime(float(ts))) if ts else "?"


def _exact(v: Any) -> str:
    from . import profile
    return profile.exact(v)


def _pct(x: Any) -> str:
    from . import outcome_audit
    return outcome_audit._pct(x)


def _join(ids: list[str]) -> str:
    ids = list(ids)
    return ids[0] if len(ids) == 1 else ", ".join(ids[:-1]) + " and " + ids[-1] if ids else ""


def _ids_said(ids: Any, none: str = "") -> str:
    from .label_issues import _safe
    return _join([_safe(i, 60) if i else none for i in ids or [] if i or none])


def _nameable(i: Any) -> bool:
    from .label_issues import _safe
    from .labels import METHOD_ID
    return isinstance(i, str) and bool(METHOD_ID.match(i)) and _safe(i, 60) == i


def _method_ids(ids: Any) -> list[str]:
    return [str(i) for i in ids or [] if _nameable(i)]


def _clip(s: str, n: int) -> str:
    from .task_views import clip_words
    return clip_words(" ".join(str(s or "").split()), n)



def _side_methods(sp: dict, facts: dict | None) -> list[str]:
    from .labels import EXIT_EVIDENCE, METHOD_ID, grade_of
    if not facts or facts.get("by") != "method" or not isinstance(sp, dict):
        return []
    graded = _side_grades(sp, facts)
    order = EXIT_EVIDENCE if graded else TRUST
    cb, ca = graded or (sp.get("classes_before") or {}, sp.get("classes_after") or {})
    if not cb or not ca:
        return []

    def main(c: dict) -> int:
        top = max(c.items(), key=lambda kv: (int(kv[1] or 0), -order.index(kv[0]) if kv[0] in order else -9))[0]
        return order.index(top) if top in order else len(order)

    rb, ra = main(cb), main(ca)
    if rb == ra:
        return []
    weak, other = ((sp.get("before") or {}), (sp.get("after") or {})) if rb > ra else \
        ((sp.get("after") or {}), (sp.get("before") or {}))
    strong = min(rb, ra)
    ms = {m.get("id"): m for m in facts.get("methods") or [] if isinstance(m, dict)}

    def weaker(mid: str) -> bool:
        m = ms.get(mid) or {}
        if m.get("class") == "ours" or m.get("exit_evidence") == "own_trade":
            return False
        k = (m.get("exit_evidence") or grade_of(m.get("class"))) if graded else m.get("class")
        return (order.index(k) if k in order else len(order)) > strong

    return sorted(m for m, n in weak.items() if int(n or 0) and m not in other and METHOD_ID.match(m or "")
                  and _nameable(m) and weaker(m))


def _side_grades(sp: dict, facts: dict) -> tuple[dict, dict] | None:
    from .labels import grade_of
    if isinstance(sp.get("declared"), dict):
        return None
    if isinstance(sp.get("evidence_before"), dict) and isinstance(sp.get("evidence_after"), dict):
        return sp["evidence_before"], sp["evidence_after"]
    ms = {m.get("id"): m for m in facts.get("methods") or []}
    if not any(m.get("exit_evidence") for m in ms.values()):
        return None
    out = []
    for side in (sp.get("before") or {}, sp.get("after") or {}):
        c: dict[str, int] = {}
        for mid, n in side.items():
            m = ms.get(mid) or {}
            k = m.get("exit_evidence") or grade_of(m.get("class"))
            c[k] = c.get(k, 0) + int(n or 0)
        out.append(c)
    return out[0], out[1]


def _side_ranks(sp: dict, facts: dict | None) -> tuple[int, int, tuple, dict, dict] | None:
    from .labels import EXIT_EVIDENCE
    if not isinstance(sp, dict):
        return None
    graded = _side_grades(sp, facts) if facts and facts.get("by") == "method" else None
    order = EXIT_EVIDENCE if graded else TRUST
    cb, ca = graded or (sp.get("classes_before") or {}, sp.get("classes_after") or {})
    if not cb or not ca:
        return None

    def main(c: dict) -> tuple[int, str]:
        top = max(c.items(), key=lambda kv: (int(kv[1] or 0), -order.index(kv[0]) if kv[0] in order else -9))[0]
        return (order.index(top) if top in order else len(order)), top

    (rb, tb), (ra, ta) = main(cb), main(ca)
    return rb, ra, order, {"top": tb, **cb}, {"top": ta, **ca}


def _sides(sp: dict, facts: dict | None) -> dict:
    from .labels import EVIDENCE_WORDS, EXIT_EVIDENCE
    r = _side_ranks(sp, facts)
    if r is None:
        return {}
    rb, ra, order, cb, ca = r
    words = EVIDENCE_WORDS if order is EXIT_EVIDENCE else WORDS["side"]
    return {"newer": "better" if ra < rb else "worse" if ra > rb else "same",
            "sides": [words.get(cb["top"], str(cb["top"])), words.get(ca["top"], str(ca["top"]))]}


def _shape(f: dict, facts: dict | None, a: dict | None = None) -> dict:
    from .labels import METHOD_ID
    out = {k: f.get(k) for k in ("id", "code", "scope", "item", "serious", "text", "plain", "numbers", "sig")}
    out.update({k: f[k] for k in STATED_KEYS if f.get(k)})
    if f.get("code") == "split":
        out["methods"] = _side_methods((facts or {}).get("split") or {}, facts)
        out.update(_sides((facts or {}).get("split") or {}, facts))
    elif f.get("scope") and METHOD_ID.match(f["scope"]):
        out["methods"] = [f["scope"]]
        if f.get("code") in ("method_failed", "own_contradicted") and \
                (w := outcome_audit.method_where(a, f["scope"])) is not None:
            out["where"] = w
    return out


class Serious(list):
    facts: dict | None = None
    audit: dict | None = None


def serious_now(b: dict) -> list[dict] | None:
    from . import outcome_audit, profile
    a = profile.audit(b["id"])
    f = outcome_audit.facts(b, a) if a is not None else None
    if not f or not outcome_audit.profile_current(b):
        return None
    out = Serious(_shape(x, f, a) for x in outcome_audit.findings(b, f) if x.get("serious"))
    out.facts, out.audit = f, a
    return out


def kept(bid: str) -> set[str]:
    newest: dict[str, str] = {}
    for r in db.q("SELECT finding, result FROM outcome_choices WHERE business_id=? AND status='answered' "
                  "ORDER BY id", (str(bid),)):
        f, res = db.jload(r.get("finding"), {}) or {}, db.jload(r.get("result"), {}) or {}
        action = "" if res.get("unmatched") else str(res.get("action") or "")
        for m in f.get("methods") if isinstance(f.get("methods"), list) else []:
            newest[str(m)] = action
    return {m for m, action in newest.items() if action == "keep"}


def _unjudged(b: dict, f: dict, fs_now: list[dict] | None) -> dict | None:
    from . import outcome_audit
    if fs_now is None or any(x["id"] == f.get("id") for x in fs_now):
        return None
    nj = outcome_audit.not_judged(getattr(fs_now, "facts", None), f, getattr(fs_now, "audit", None))
    if nj is None:
        return None
    was = f.get("unjudged") if isinstance(f.get("unjudged"), dict) else {}
    since = outcome_audit.unnamed_since(b["id"]) if nj["why"] == "unnamed" else None
    return {**nj, "since": since or (was.get("since") if was.get("why") == nj["why"] else None)}


def _issue(bid: str, seq: Any) -> dict | None:
    try:
        return db.q1("SELECT seq, status, title FROM label_issues WHERE business_id=? AND kind='finding' AND seq=?",
                     (bid, int(seq)))
    except (TypeError, ValueError):
        return None


def _issue_closed(bid: str, seq: Any) -> dict | None:
    """A review finding's labelling item with how it closed (status, closed_by, closed_via, the robot's answer)."""
    try:
        return db.q1("SELECT seq, status, closed_by, closed_via, closed_at, reopened_at, answer FROM label_issues "
                     "WHERE business_id=? AND kind='finding' AND seq=?", (bid, int(seq)))
    except (TypeError, ValueError):
        return None


GONE_HOW_MAX = 160


def _close_of(it: dict | None) -> dict:
    """How a review finding's labelling item stands now, as the withdrawn choice records it (`_record_gone`): {status, rep (the labels report that closed it), how (the robot's own words, masked, cut)}."""
    st = (it or {}).get("status") or ""
    via = str((it or {}).get("closed_via") or "")
    rep = via.split(":", 1)[1] if via.startswith("report:") and via.split(":", 1)[1].isdigit() else ""
    how = ""
    if st == "fixed":
        try:
            how = str((db.jload((it or {}).get("answer"), {}) or {}).get("how") or "")
        except Exception:
            how = ""
        if how:
            from . import label_issues
            how = _clip(label_issues._safe(" ".join(how.split()), GONE_HOW_MAX * 4), GONE_HOW_MAX)
            how = how.rstrip(" .!?;:,\"'”’")
    return {"status": st, "rep": rep, "how": how}


def _close_words(c: dict, many: bool) -> str:
    st = c.get("status") or ""
    k = "many" if many else "one"
    if st == "fixed":
        return WORDS["gone_fixed"].format(rep=WORDS["gone_fixed_rep"].format(n=c["rep"]) if c.get("rep") else "",
                                          it="them" if many else "it",
                                          how=WORDS["gone_fixed_how"].format(how=c["how"]) if c.get("how") and not many
                                          else "")
    if st == "accepted":
        return WORDS["gone_accepted"][k]
    if st == "void":
        return WORDS["gone_void"][k]
    if st == "restored":
        return WORDS["gone_restored"].format(rep=WORDS["gone_fixed_rep"].format(n=c["rep"]) if c.get("rep") else "",
                                             it="them" if many else "it")
    return WORDS["gone_other"][k]


def _record_gone(b: dict, rows: list[dict]) -> None:
    for r in rows:
        f = r.get("finding") or {}
        if f.get("code") != "review":
            continue
        it = _issue_closed(b["id"], f.get("seq"))
        c = _close_of(it)
        if c["status"] in ("fixed", "accepted") and it and float(it.get("closed_at") or 0) < \
                float(r.get("created_at") or 0) - 1:
            c = {**c, "status": "restored"}
        res = {**(r.get("result") or {}), "closed": c}
        _set(r["id"], result=res)
        r["result"] = res


def _gone_why(b: dict | None, fs: list[dict], rows: list[dict] | None = None, named: bool = False) -> str | None:
    rev = [f for f in fs if f.get("code") == "review"]
    if not rev:
        return None
    rec = {str(r.get("finding_id")): (r.get("result") or {}).get("closed") for r in rows or []}
    at = {str(r.get("finding_id")): float(r.get("updated_at") or 0) for r in rows or []}

    def close(f: dict) -> dict:
        c = rec.get(str(f.get("id")))
        if isinstance(c, dict):
            return c
        it = _issue_closed(b["id"], f.get("seq")) if b else None
        if it and it.get("status") in ("fixed", "accepted", "void") and (
                not at.get(str(f.get("id"))) or float(it.get("closed_at") or 0) <= at[str(f["id"])] + 120):
            return _close_of(it)
        return {"status": "", "rep": "", "how": ""}
    aud = [f for f in fs if f.get("code") != "review"]
    parts = [WORDS["gone_audit"]["one" if len(aud) == 1 else "many"]] if aud else []
    cs = [(f, close(f)) for f in rev]
    if named:
        parts += [WORDS["gone_finding"].format(scope=f.get("scope") or f.get("id"), why=_close_words(c, False))
                  for f, c in cs]
    elif len(cs) > 1 and len({(c["status"], c["rep"]) for _f, c in cs}) == 1:
        parts.append(_close_words(cs[0][1], True))
    elif len(cs) == 1:
        parts.append(_close_words(cs[0][1], False))
    else:
        parts += [WORDS["gone_finding"].format(scope=f.get("scope") or f.get("id"), why=_close_words(c, False))
                  for f, c in cs]
    return "; ".join(parts)


def _method_deals(b: dict, methods: list[str], a: dict | None = None) -> int:
    from . import profile
    a = a if a is not None else profile.audit(b["id"])
    ms = (a or {}).get("methods") or {}
    return sum(int((ms.get(m) or {}).get("deals") or 0) for m in methods)


def current(b: dict, f: dict, fs_now: list[dict] | None) -> tuple[bool, dict | None]:
    """(judged, the finding now — None when it is gone)."""
    if f.get("code") == "review":
        it = _issue(b["id"], f.get("seq"))
        if not it or it["status"] != "open":
            return True, None
        n = _method_deals(b, f.get("methods") or [])
        return True, {**{k: v for k, v in f.items() if k != "gone"}, "numbers": {"deals": n},
                      "sig": f"{f['id']}|deals={n}", "status": it["status"]}
    if fs_now is None:
        return False, None
    x = next((x for x in fs_now if x["id"] == f["id"]), None)
    if x is None and _unjudged(b, f, fs_now) is not None:
        return False, None
    return True, x



MENU_COLS = ("T", "menu", "qty", "profit", "label_source", "label_method")
SALES_COLS = ("T", "sale_source", "sale_method")


def frames(b: dict) -> tuple[Any, Any] | None:
    """(the history's rows — the T=0 task rows left out —, the sales tape) with only the columns the counts need; None without a readable data/menus."""
    from . import p34
    folder = b.get("folder") or ""
    mp, sp = p34.table_path(folder, "menus"), p34.table_path(folder, "sales")
    if not mp:
        return None
    setting = _risk_setting(b)
    need_key = False
    if setting:
        try:
            from . import risk_cut as _rc
            need_key = bool(_rc.needs_score(setting))
        except Exception:
            need_key = True
    mcols = (*MENU_COLS, "key") if need_key else MENU_COLS
    scols = (*SALES_COLS, "key") if need_key else SALES_COLS
    for path, cols in ((mp, mcols), (sp, scols)):
        why = p34.eager_refusal(path, cols)
        if why:
            raise p34.TableTooBig(why)
    menus = p34.read_columns(mp, mcols)
    sales = p34.read_columns(sp, scols) if sp else None
    if menus is None:
        return None
    if {"T", "menu"} <= set(menus.columns):
        menus = menus[~((menus["T"] == 0) & (menus["menu"] == 0))]
    if setting:
        scores = None
        try:
            from . import recon, risk_cut
            if risk_cut.needs_score(setting):
                scores = recon.load_scores(recon.scores_path(folder))
        except Exception:
            scores = None
        _keep_risk(menus, {"setting": setting, "folder": folder, "scores": scores})
    return menus, sales


_RISK_OF: dict[int, dict] = {}


def _keep_risk(menus: Any, kept_: dict) -> None:
    import weakref
    at = id(menus)
    _RISK_OF[at] = kept_
    weakref.finalize(menus, _RISK_OF.pop, at, None)


def _risk_setting(b: dict) -> dict:
    try:
        from . import p34
        got = p34.risk_of(b)
        return got if isinstance(got, dict) else {}
    except Exception:
        return {}


def _risk_cut_of(fr: tuple[Any, Any]) -> Any:
    """A fresh cut (risk_cut.Cut: one a request) for the frames' business — None without a risk setting."""
    menus = fr[0]
    kept_ = _RISK_OF.get(id(menus)) if menus is not None else None
    if not kept_:
        return None
    from . import risk_cut
    sc = kept_.get("scores")
    cut = risk_cut.Cut(kept_["setting"], kept_.get("folder"), **({"scores": sc} if isinstance(sc, dict) else {}))
    return cut if cut.active else None


def count(fr: tuple[Any, Any], window: Any, policy: Any, blank: Any, risk: Any = None, blk: Any = None) -> dict:
    from . import p34
    menus, sales = fr
    cut = risk if risk is not None else _risk_cut_of(fr)
    if cut is not None and getattr(cut, "refs", None) and menus is not None:
        cut.ref_menus(menus)
    m = p34.window_history(menus, window).copy(deep=False)
    s = sales.copy(deep=False) if sales is not None else None
    st: dict = {}
    m, s = p34.label_request(m, s, policy, st, blank, **({"risk": cut} if cut is not None else {}))
    import numpy as np
    lab = m["profit"].notna().to_numpy() if "profit" in m.columns else np.zeros(len(m), dtype=bool)
    per = m.loc[lab, "qty"].value_counts() if "qty" in m.columns and lab.any() else None
    out = {"menus": int(m["menu"].nunique()) if "menu" in m.columns else 0, "rows": int(len(m)),
           "labeled_rows": int(lab.sum()), "max_labeled_rows_one_qty": int(per.max()) if per is not None and len(per)
           else 0, "sales_rows": int(len(s)) if s is not None else 0, "blanked": st.get("blanked") or {}}
    h = blk.get("horizon") if isinstance(blk, dict) else None
    if h and {"T", "menu"} <= set(m.columns) and len(m):
        import pandas as pd

        from . import unsettled
        t = pd.to_numeric(m["T"], errors="coerce").to_numpy(dtype="float64")
        full = ~np.isnan(t)
        if "key" in m.columns:
            full &= m["key"].notna().to_numpy()
        if "qty" in m.columns:
            full &= ~np.isnan(pd.to_numeric(m["qty"], errors="coerce").to_numpy(dtype="float64"))
        late = unsettled.mask(t, h) & full
        if late.any():
            ok, menu = full & ~late, m["menu"].to_numpy()

            def pairs(sel: Any) -> int:
                return int(len(pd.DataFrame({"m": menu[sel], "t": t[sel]}).drop_duplicates()))
            out["unsettled"] = {"menus": pairs(late), "rows": int(late.sum()),
                                "labeled_rows": int((lab & late).sum()),
                                "until": unsettled.earliest_until([float(t[late].min())], blk)
                                or unsettled.WORDS["until_none"], "counted": bool(blk.get("learned"))}
            if not blk.get("learned"):
                per_s = m.loc[lab & ok, "qty"].value_counts() if "qty" in m.columns and (lab & ok).any() else None
                out["settled"] = {"menus": pairs(ok), "labeled_rows": int((lab & ok).sum()),
                                  "max_labeled_rows_one_qty": int(per_s.max()) if per_s is not None and len(per_s)
                                  else 0}
    return out


def _learns(c: dict) -> dict:
    return {**c, **c["settled"]} if isinstance(c.get("settled"), dict) else c


def _late_words(c: dict) -> str:
    u = c.get("unsettled")
    if not isinstance(u, dict) or not u.get("menus"):
        return ""
    from . import unsettled
    n, lab = int(u["menus"]), int(u.get("labeled_rows") or 0)
    fmt = {"menus": _exact(n), "ms": "" if n == 1 else "s", "lab": _exact(lab), "ls": "" if lab == 1 else "s",
           "are": "is" if n == 1 else "are"}
    if u.get("counted"):
        return WORDS["sent_unsettled_learned"].format(**fmt, until=unsettled.out_until(u.get("until"), 1).strip())
    s = _learns(c)
    return WORDS["sent_unsettled"].format(**fmt, until=unsettled.out_until(u.get("until"), n),
                                          s_lab=_exact(s["labeled_rows"]), s_menus=_exact(s["menus"]))


def split_menus(fr: tuple[Any, Any], menu: Any) -> tuple[int, int] | None:
    from . import p34
    o = p34._menu_order(fr[0])
    if o is None:
        return None
    ids = [p34._menu_text(x) for x in o[1]["menu"].tolist()]
    want = str(menu)
    if want not in ids:
        return None
    return ids.index(want) + 1, len(ids)


def _floors(c: dict) -> list[str]:
    from . import fit_window
    why, c = [], _learns(c)
    if not c.get("labeled_rows"):
        why.append(WORDS["floor_none"])
    if (c.get("menus") or 0) < fit_window.MENUS_MIN:
        why.append(WORDS["floor_menus"].format(n=c.get("menus") or 0, mm=fit_window.MENUS_MIN))
    elif c.get("labeled_rows") and (c.get("max_labeled_rows_one_qty") or 0) < fit_window.LABELLED_ONE_QTY_MIN:
        why.append(WORDS["floor_qty"].format(n=_exact(c.get("max_labeled_rows_one_qty")),
                                             q=fit_window.LABELLED_ONE_QTY_MIN))
    return why


def _floors_line(c: dict) -> str:
    from . import fit_window
    why = _floors(c)
    if why:
        return WORDS["floors_bad"].format(why="; ".join(why))
    return WORDS["floors_ok"].format(mm=fit_window.MENUS_MIN, q=fit_window.LABELLED_ONE_QTY_MIN)


def _sent_line(c: dict, *, window: str = "", left: list[str] | None = None) -> str:
    return WORDS["sent"].format(lab=_exact(c["labeled_rows"]), rows=_exact(c["rows"]), menus=_exact(c["menus"]),
                                window=WORDS["sent_window"].format(what=window) if window else "",
                                sales=_exact(c["sales_rows"]),
                                left=WORDS["sent_left"].format(what="; ".join(left)) if left else "") + _late_words(c)


def _already(c: dict, blank: list[str]) -> list[str]:
    """What the member's settings leave out already (the outcome policy, the list), as counted for this request."""
    bl = c.get("blanked") or {}
    out = []
    pol = int(bl.get("speculated") or 0) + int(bl.get("unstated") or 0)
    if pol:
        out.append(WORDS["left_policy"].format(rows=_exact(pol)))
    meth = sum(int(v or 0) for k, v in (bl.get("methods") or {}).items() if k in blank)
    if meth:
        out.append(WORDS["left_methods"].format(rows=_exact(meth)))
    return out



def _same_amount(a: Any, z: Any) -> bool:
    from . import p34
    return p34.window_setting(a) == p34.window_setting(z)


def _shown(o: dict) -> str:
    if not o.get("recommended"):
        return o["label"]
    return o["label"] + (REC_DASH if str(o["label"]).rstrip().endswith(")") else REC)


def _undo_of(b: dict, parent: dict | None) -> dict | None:
    """The option that undoes the parent choice's setting while it is still in force: {action: undo, arg: {blank} | {window}} — None when it changed nothing, or the setting changed since."""
    from . import fit_window, p34
    if not parent:
        return None
    ap = (parent.get("result") or {}).get("applied") or {}
    if ap.get("blank"):
        ms = [m for m in ap["blank"] if m in p34.blank_of(b)]
        if ms:
            return {"label": WORDS["o_undo_blank"].format(methods=_join(ms)), "action": "undo", "arg": {"blank": ms}}
    if ap.get("window") is not None and "was" in ap and _same_amount(fit_window.of(b), ap["window"]):
        was = p34.norm_window(ap.get("was"))
        return {"label": WORDS["o_undo_window"].format(window=fit_window._the(was)), "action": "undo",
                "arg": {"window": was}}
    return None


def _options(b: dict, fs: list[dict], fr: Any, parent: dict | None, memo: dict | None = None) -> list[dict]:
    from . import fit_window, p34
    blank, win = p34.blank_of(b), fit_window.of(b)
    keep = WORDS["o_keep"] if not blank and not win and p34.policy_of(b) == "all" else WORDS["o_keep_set"]
    head = [{"label": keep, "action": "keep", "arg": {}}]
    undo = _undo_of(b, parent)
    if undo:
        if "window" in (undo.get("arg") or {}) and _wider(b, undo["arg"]["window"], fr):
            undo = {**undo, "label": undo["label"] + WORDS["o_more"]}
        head.append(undo)
    live = [f for f in fs if not f.get("gone")]
    if not live:
        return _marked(head, _recommend(b, fs, head, fr, memo))
    mid = []
    methods = sorted({m for f in live if not _by_class(f) for m in f.get("methods") or []} - set(blank))
    if methods:
        mid.append({"label": WORDS["o_blank"].format(methods=_join(methods)), "action": "blank",
                    "arg": {"methods": methods}})
    sp = next((f for f in live if f.get("code") == "split"), None)
    if sp and fr is not None:
        menu = str((sp.get("numbers") or {}).get("menu") or "")
        got = split_menus(fr, menu) if menu else None
        if got and fit_window.MENUS_MIN <= got[0] < got[1] and win.get("from") != menu:
            mid.append({"label": WORDS["o_window"].format(menu=menu), "action": "window",
                        "arg": {"menus": got[0], "menu": menu, "total": got[1]}})
    rework = {"label": WORDS["o_rework" if methods or any(f.get("methods") for f in live) else "o_rework_all"],
              "action": "rework", "arg": {}}
    room = max(OPTIONS_MAX - len(head) - 1, 0)
    if len(mid) > room:
        ap = ((parent or {}).get("result") or {}).get("applied") or {}
        set_before = "window" if ap.get("window") is not None else "blank"
        stay = sorted(mid, key=lambda o: o["action"] != set_before)[:room]
        mid = [o for o in mid if o in stay]
    opts = [*head, *mid, rework]
    return _marked(opts, _recommend(b, fs, opts, fr, memo))


def _marked(opts: list[dict], rec: tuple[int, str, dict] | None) -> list[dict]:
    """`opts` with the recommended one first and marked ({recommended: True, rec: {why, …what its words name}}); as they are when nothing is recommended."""
    if rec is None or not 0 <= rec[0] < len(opts):
        return opts
    i, why, kw = rec
    first = {**opts[i], "recommended": True, "rec": {"why": why, **kw}}
    return [first, *opts[:i], *opts[i + 1:]]


def _opt_count(b: dict, o: dict, fr: Any, memo: dict | None = None) -> dict | None:
    from . import fit_window, p34
    if fr is None:
        return None
    folder = b.get("folder") or "."
    policy, blank = p34.policy_of(b), list(p34.blank_of(b))
    win = p34.resolve_window(folder, fit_window.of(b), p34.horizon_of(b))
    act, arg = o.get("action"), o.get("arg") or {}
    if act == "blank":
        blank = sorted({*blank, *arg["methods"]})
    elif act == "window":
        win = {"menus": arg["menus"]}
    elif act == "undo" and "blank" in arg:
        blank = sorted(set(blank) - set(arg["blank"]))
    elif act == "undo":
        win = p34.resolve_window(folder, arg["window"], p34.horizon_of(b))
    key = json.dumps([win, policy, blank], sort_keys=True, default=str)
    if memo is not None and key in memo:
        return memo[key]
    c = count(fr, win, policy, blank, blk=_late_block(b, memo))
    if memo is not None:
        memo[key] = c
    return c


def _late_block(b: dict, memo: dict | None = None) -> dict | None:
    """The business's unsettled block (unsettled.info, its history table's time as the anchor) — read once a question (`memo`); None when it cannot be read (the counts are then the whole, as before)."""
    if memo is not None and "\0unsettled" in memo:
        return memo["\0unsettled"]
    try:
        from . import unsettled
        blk = unsettled.info(b, unsettled.anchor_of(b.get("folder")))
    except Exception:
        blk = None
    if memo is not None:
        memo["\0unsettled"] = blk
    return blk


def _recommend(b: dict, fs: list[dict], opts: list[dict], fr: Any,
               memo: dict | None = None) -> tuple[int, str, dict] | None:
    from . import fit_window, p34
    at = {}
    for i, o in enumerate(opts):
        at.setdefault("undo" if o["action"] == "undo" else o["action"], i)
    keep = at.get("keep")
    live = [f for f in fs if not f.get("gone")]
    if not live:
        return None if keep is None else (keep, "rec_keep_gone", {"n": len(fs)})

    def fits(i: int) -> bool:
        c = _opt_count(b, opts[i], fr, memo)
        return c is None or not _floors(c)

    win, short = fit_window.of(b), False
    blank_now = set(p34.blank_of(b))
    sp = next((f for f in live if f.get("code") == "split"), None)
    settled = None
    if sp:
        menu = str((sp.get("numbers") or {}).get("menu") or "")
        own = list(sp.get("methods") or [])
        if sp.get("newer") != "worse" and "from" in win and fr is not None and menu:
            got, st = split_menus(fr, menu), p34.from_state(b.get("folder") or ".", win)
            if got and st and not st["missing"] and st["menus"] <= got[0]:
                settled = "window"
        if settled is None and own and set(own) <= blank_now:
            settled = "blank"
        if settled is None and sp.get("newer") != "worse":
            i = at.get("window")
            if i is not None:
                if fits(i):
                    return i, "rec_window" if sp.get("newer") == "better" and len(sp.get("sides") or []) == 2 \
                        else "rec_window_same", {"menu": menu, "sides": list(sp.get("sides") or [])}
                short = True
    i, sends = at.get("blank"), False
    if i is not None:
        c, now = _opt_count(b, opts[i], fr, memo), _opt_count(b, {"action": "keep"}, fr, memo)
        sends = c is None or now is None or int(c.get("labeled_rows") or 0) < int(now.get("labeled_rows") or 0)
        if sends:
            if c is None or not _floors(c):
                ms = list((opts[i].get("arg") or {}).get("methods") or [])
                src = next((f for f in live if f is not sp and set(f.get("methods") or []) & set(ms)), None) \
                    or next((f for f in live if set(f.get("methods") or []) & set(ms)), live[0])
                return i, "rec_blank", {"methods": ms, "code": src.get("code"),
                                        "named": [m for m in src.get("methods") or [] if m in ms]}
            short = True
    left = []
    for f in live:
        ms = [] if _by_class(f) else list(f.get("methods") or [])
        if f is sp:
            if settled is None:
                left.append(f)
        elif not ms:
            left.append(f)
        elif not (set(ms) <= blank_now or (i is not None and not sends)):
            left.append(f)
    if not left and keep is not None:
        named = sorted({m for f in live if not _by_class(f) for m in f.get("methods") or []} & blank_now)
        if settled == "window":
            return keep, "rec_keep_window", {"menu": win.get("from")}
        return (keep, "rec_keep_blank", {"methods": named}) if named else (keep, "rec_keep_sent", {})
    i = at.get("rework")
    if i is None:
        return None
    whole = bool(left) and all(f is not sp and (_by_class(f) or not f.get("methods")) for f in left)
    return i, "rec_rework", {"how": "floors" if short else "whole" if whole else "none"}


def _rec_line(b: dict, opts: list[dict], fr: Any, memo: dict | None = None) -> str:
    o = next((x for x in opts if x.get("recommended")), None)
    if not o:
        return ""
    r = o.get("rec") or {}
    why, text, then = r.get("why"), "", ""
    now = _opt_count(b, {"action": "keep"}, fr, memo)
    c = _opt_count(b, o, fr, memo)
    late = next((x["unsettled"] for x in (c, now) if x and isinstance(x.get("settled"), dict)), None)
    from . import unsettled
    settled = WORDS["then_settled"].format(until=unsettled.out_until(late.get("until"), late.get("menus"))) \
        if late else ""
    c, now = (_learns(c) if c else c), (_learns(now) if now else now)
    if why in ("rec_window", "rec_window_same"):
        sides = r.get("sides") or ["", ""]
        text = WORDS[why].format(menu=r.get("menu"), before=sides[0] if sides else "", after=sides[-1] if sides else "")
        if c and now:
            then = WORDS["rec_window_then"].format(menu=r.get("menu"), lab=_exact(c["labeled_rows"]),
                                                   menus=_exact(c["menus"]), lab_now=_exact(now["labeled_rows"]),
                                                   menus_now=_exact(now["menus"])) + settled
    elif why == "rec_blank":
        ms = r.get("methods") or []
        named = [m for m in r.get("named") or [] if m in ms] or ms
        w = WORDS["rec_blank_why"].get(r.get("code")) or WORDS["rec_blank_why"]["method_failed"]
        one = len(named) == 1
        whose = WORDS["rec_blank_whose"]["all"].format(methods=_join(ms)) if set(named) != set(ms) \
            else WORDS["rec_blank_whose"]["its" if one else "their"]
        text = WORDS["rec_blank"].format(why=w.format(methods=_join(named), fail="fails" if one else "fail",
                                                      label="labels" if one else "label"), whose=whose)
        if c and now:
            then = WORDS["rec_blank_then"].format(lab=_exact(c["labeled_rows"]),
                                                  lab_now=_exact(now["labeled_rows"])) + settled
    elif why == "rec_rework":
        text = WORDS["rec_rework"].format(why=WORDS["rec_rework_why"].get(r.get("how") or "none", ""))
    elif why == "rec_keep_window":
        text = WORDS["rec_keep_window"].format(menu=r.get("menu"))
    elif why == "rec_keep_blank":
        ms = r.get("methods") or []
        text = WORDS["rec_keep_blank"].format(methods=_join(ms), **{"is": "is" if len(ms) == 1 else "are"})
    elif why == "rec_keep_sent":
        text = WORDS["rec_keep_sent"]
    elif why == "rec_keep_gone":
        text = WORDS["rec_keep_gone"].format(what=WORDS["rec_gone_what"]["one" if int(r.get("n") or 1) == 1 else "many"])
    else:
        return ""
    return WORDS["rec"].format(label=o["label"], why=text + (" " + then if then else ""))


def _wider(b: dict, was: Any, fr: Any) -> bool:
    from . import fit_window, p34
    now = fit_window.of(b)
    was = p34.norm_window(was)
    if not now:
        return False
    if not was:
        return True
    if fr is None:
        return False
    folder = b.get("folder") or "."
    h = p34.horizon_of(b)
    return count(fr, p34.resolve_window(folder, was, h), "all", ())["rows"] > \
        count(fr, p34.resolve_window(folder, now, h), "all", ())["rows"]


def _deals(n: Any) -> str:
    return WORDS["c_deals"]["one" if int(n or 0) == 1 else "many"].format(n=_exact(n))


def _concerns(b: dict, f: dict, facts: dict | None, a: dict | None) -> str:
    lab = int((facts or {}).get("labelled") or 0)
    if f.get("code") == "split":
        n = f.get("numbers") or {}
        return WORDS["c_split"].format(menu=n.get("menu"), deals=_deals(n.get("deals_before")),
                                       share=_pct(int(n.get("deals_before") or 0) / lab) if lab else "—",
                                       mb=_exact(n.get("menus_before")), da=_deals(n.get("deals_after")),
                                       ma=_exact(n.get("menus_after")))
    ms = f.get("methods") or []
    if not ms:
        return WORDS["c_all"].format(deals=_exact(lab), menus=_exact((facts or {}).get("menus_total")))
    out = []
    per = (a or {}).get("menus") or []
    cut = int((a or {}).get("menus_total") or 0) > len(per)
    for m in ms:
        row = ((a or {}).get("methods") or {}).get(m) or {}
        n = int(row.get("deals") or 0)
        if row.get("first_menu") is not None:
            where = WORDS["c_menus"].format(first=row["first_menu"], last=row.get("last_menu"))
        else:
            seen = [x.get("menu") for x in per if int(((x.get("methods") or {}).get(m)) or 0)]
            where = "" if not seen else (WORDS["c_menus_kept"].format(first=seen[0], last=seen[-1], n=_exact(len(per)))
                                         if cut else WORDS["c_menus"].format(first=seen[0], last=seen[-1]))
        r = ((a or {}).get("method_rows") or {}).get(m) if isinstance((a or {}).get("method_rows"), dict) else None
        rows = WORDS["c_rows"]["one" if int(r) == 1 else "many"].format(n=_exact(int(r))) \
            if isinstance(r, (int, float)) and int(r) != n else ""
        from .profile_child import AUDIT_METHODS, OTHER
        ms_a = (a or {}).get("methods") or {}
        if not row and OTHER in ms_a and len(ms_a) > AUDIT_METHODS:
            out.append(WORDS["c_method_other"].format(method=m, cap=_exact(AUDIT_METHODS),
                                                      deals=_deals(int(ms_a[OTHER].get("deals") or 0)), rows=rows))
            continue
        out.append(WORDS["c_method"].format(method=m, deals=_deals(n), share=_pct(n / lab) if lab else "—",
                                            rows=rows, menus=where))
    return "; ".join(out)


def _unknown(b: dict, fs: list[dict], vals: dict) -> list[str]:
    from . import audit_watch
    out = []
    ms = sorted({m for f in fs for m in f.get("methods") or []})
    none = [m for m in ms if not audit_watch.value_of(vals, "method_comparable", m)]
    if none:
        out.append(WORDS["u_compare"].format(methods=_join(none)))
    for m in ms:
        v = audit_watch.value_of(vals, "method_comparable", m)
        if v:
            out.append(WORDS["u_compared"].format(method=m, n=_exact(v)))
    ours = int(vals.get("source_deals:ours") or 0)
    if any(f.get("code") == "no_writeoffs" for f in fs):
        out.append(WORDS["u_writeoffs"].format(ours=WORDS["u_writeoffs_ours"].format(n=_exact(ours)) if ours else ""))
    if any(f.get("code") == "review" for f in fs):
        out.append(WORDS["u_review"])
    out.append(WORDS["u_own"].format(n=_exact(vals.get("own_settled") or 0)))
    if ours:
        out.append(WORDS["u_own_labelled"].format(n=_exact(ours)))
    return out


def _robot_line(bid: str, fs: list[dict] | None = None) -> str:
    from . import labels, senior
    r = labels.active_pass(bid)
    if r:
        return WORDS["r_pass"].format(ago=labels._ago(r.get("created_at")) or "now")
    if senior.review_at_work(bid):
        return WORDS["r_review"]
    if pending := senior.active_review(bid):
        from . import review_queue
        if wait := review_queue.wait(pending):
            return f"senior review {wait}"
        return WORDS["r_review_wait"]
    h = labels.held_review(db.business(bid) or {})
    if h:
        from .task_views import no_stop
        return WORDS["r_review_held"].format(why=no_stop(h.get("why")) or "—")
    rev = [f for f in fs or [] if f.get("code") == "review" and not f.get("gone")]
    if rev:
        return WORDS["r_review_items"].format(
            whose=WORDS["r_review_whose"]["several" if len({f.get("review") for f in rev}) > 1 else "one"],
            what="finding is an" if len(rev) == 1 else "findings are", s="" if len(rev) == 1 else "s")
    done = [f for f in fs or [] if f.get("code") == "review" and f.get("gone")]
    if done and len(done) == len(fs or []):
        sts = {(_issue_closed(bid, f.get("seq")) or {}).get("status") for f in done}
        one = len(done) == 1
        kw = {"this": "this finding" if one else "these findings", "it": "it" if one else "they",
              "was": "was" if one else "were", "stand": "stands" if one else "stand"}
        if sts == {"fixed"}:
            return WORDS["r_review_done"].format(this=kw["this"], it="it" if one else "them")
        if sts == {"accepted"}:
            return WORDS["r_review_accepted"].format(**kw)
        if sts == {"void"}:
            return WORDS["r_review_void"].format(it="it" if one else "them")
        if sts and sts <= {"fixed", "accepted", "void"}:
            return WORDS["r_review_closed"].format(this=kw["this"], it=kw["it"], **{"is": "is" if one else "are"})
    return WORDS["r_none"]


def _after_line(fs: list[dict]) -> str:
    from . import audit_watch
    hows = []
    for f in fs:
        if f.get("gone"):
            continue
        if f.get("code") == "split":
            hows.append(WORDS["after_how"]["split"])
        elif f.get("code") == "no_writeoffs":
            hows.append(WORDS["after_how"]["no_writeoffs"].format(own=OWN_FIRST))
        else:
            for m in (f.get("methods") or [])[:METHODS_WATCHED]:
                hows.append(WORDS["after_how"]["method"].format(method=m, first=COMPARABLE_FIRST, own=OWN_FIRST))
    hows = list(dict.fromkeys(hows))
    if not hows:
        return WORDS["after_backstop"].format(days=audit_watch.BACKSTOP_DAYS)
    return WORDS["after"].format(how="; ".join(hows), days=audit_watch.BACKSTOP_DAYS)


def _option_lines(b: dict, opts: list[dict], fs: list[dict], fr: Any, memo: dict | None = None) -> list[str]:
    from . import fit_window, p34
    blank = p34.blank_of(b)
    out = []

    def said(i: int, o: dict, line: str) -> str:
        return WORDS["opt_line"].format(i=i, label=o["label"], rec=WORDS["opt_rec"] if o.get("recommended") else "",
                                        line=line)
    if fr is None:
        why = WORDS["uncounted_why"]
        for i, o in enumerate(opts, 1):
            out.append(said(i, o, WORDS["not_counted"].format(why=why)))
        return out
    now = _opt_count(b, {"action": "keep"}, fr, memo)
    wnow = fit_window.short(fit_window.of(b)) if fit_window.of(b) else ""
    for i, o in enumerate(opts, 1):
        act, arg = o["action"], o.get("arg") or {}
        if act in ("keep", "rework"):
            line = _sent_line(now, window=wnow, left=_already(now, blank)) + " " + _floors_line(now)
            line += " " + (WORDS["keep"] if act == "keep" else
                           WORDS["rework"].format(s="" if len([f for f in fs if not f.get("gone")]) == 1 else "s"))
        elif act == "blank":
            ms = arg["methods"]
            c = _opt_count(b, o, fr, memo)
            bl = c.get("blanked") or {}
            rows_ = sum(int((bl.get("methods") or {}).get(m) or 0) for m in ms)
            sales_ = sum(int((bl.get("method_sales") or {}).get(m) or 0) for m in ms)
            left = [WORDS["left_blank"].format(rows=_exact(rows_), methods=_join(ms), sales=_exact(sales_)),
                    *_already(c, blank)]
            line = _sent_line(c, window=wnow, left=left) + " " + _floors_line(c)
        elif act == "window":
            c = _opt_count(b, o, fr, memo)
            left = [WORDS["menus_out"].format(n=_exact(max(0, now["menus"] - c["menus"])), total=_exact(now["menus"])),
                    *_already(c, blank)]
            line = (_sent_line(c, window=fit_window.short({"from": arg["menu"]}), left=left) + " "
                    + _floors_line(c) + " " + WORDS["grows"].format(menu=arg["menu"]))
        elif act == "undo" and "blank" in arg:
            c = _opt_count(b, o, fr, memo)
            rest = sorted(set(blank) - set(arg["blank"]))
            line = (_sent_line(c, window=wnow, left=_already(c, rest)) + " " + _floors_line(c) + " "
                    + WORDS["undo_blank"].format(methods=_join(arg["blank"])))
        elif act == "undo":
            c = _opt_count(b, o, fr, memo)
            line = (_sent_line(c, window=fit_window.short(arg["window"]) if arg["window"] else "",
                               left=_already(c, blank)) + " " + _floors_line(c) + " "
                    + WORDS["undo_window"].format(window=fit_window._the(arg["window"])))
        else:
            line = WORDS["keep"]
        out.append(said(i, o, line))
    return out


def unjudged_line(f: dict, *, brief: bool = False) -> str:
    from .outcome_own import OWN_MIN
    u = f.get("unjudged") if isinstance(f.get("unjudged"), dict) else None
    if not u:
        return ""
    why = str(u.get("why"))
    w = (WORDS["unjudged_brief"].get(why) if brief else None) or WORDS["unjudged"].get(why)
    if not w:
        return ""
    return w.format(date=_date(u.get("since")), detail=u.get("detail") or "?", n=_exact(u.get("n") or 0),
                    min=OWN_MIN if u.get("why") == "own" else MIN_COMPARABLE)


def _tail(f: dict) -> str:
    u = f.get("unjudged") if isinstance(f.get("unjudged"), dict) else {}
    if u.get("why") == "renamed":
        return WORDS["unjudged_tail_class" if u.get("by") == "class" else "unjudged_tail_renamed"]
    return WORDS["unjudged_tail"]


def _by_class(f: dict) -> bool:
    u = f.get("unjudged") if isinstance(f.get("unjudged"), dict) else {}
    return u.get("why") == "renamed" and u.get("by") == "class"


def _with_moved(f: dict, nj: dict) -> dict:
    if nj.get("why") != "renamed" or nj.get("by") != "method" or not _method_ids(nj.get("ids")):
        return f
    return {**f, "methods": list(dict.fromkeys([*(f.get("methods") or []), *_method_ids(nj["ids"])]))}


def _found(f: dict) -> str:
    from . import outcome_audit
    text, st = outcome_audit.plain(f), str(f.get("stated_plain") or "")
    return text[:-len(st)].rstrip() if st and text.endswith(st) else text


def _body(b: dict, fs: list[dict], opts: list[dict], fr: Any, *, replaces: dict | None = None,
          parent: dict | None = None, why: str = "", voided: list[dict] | None = None,
          relabel: str | None = None, memo: dict | None = None) -> str:
    from . import audit_watch, outcome_audit, profile
    a = profile.audit(b["id"])
    facts = outcome_audit.facts(b, a) if a and not a.get("error") else None
    vals = audit_watch.measures(b, a)
    live = [f for f in fs if not f.get("gone")]
    what = WORDS["one"] if len(fs) == 1 else WORDS["several"].format(n=len(fs))
    lines = []
    from . import p34
    sent = WORDS["intro_sent"]["some" if p34.blank_of(b) or p34.policy_of(b) != "all" else "all"]
    if _review_only(fs):
        lines.append(_intro_review(fs, sent))
    else:
        lines.append(WORDS["intro"].format(when=outcome_audit._utc((facts or {}).get("at")), what=what, sent=sent))
    rec = _rec_line(b, opts, fr, memo)
    if rec:
        lines += ["", rec]
    if parent:
        res = parent.get("result") or {}
        key = "again_gone" if not live else "again" if why else "again_plain"
        if not why and not live:
            gw = _gone_why(b, [f for f in fs if f.get("gone")])
            if gw:
                why, key = gw, "again_gone_since"
        lines += ["", WORDS[key].format(
            date=_date(parent.get("answered_at")), answer=parent.get("answer") or res.get("label") or WORDS["no_answer"],
            did=res.get("did") or WORDS["did_keep"], why=why or WORDS["m_gone"])]
    if replaces:
        lines += ["", WORDS["replaces"].format(tid=replaces["tid"], why=replaces["why"])]
    for v in voided or []:
        lines += ["", _again_void(v)]
    if relabel:
        lines += ["", WORDS["relabel_open"].format(why=relabel)]
    lines += ["", WORDS["h_found"]]
    for f in fs:
        text = _clip(_found(f), FINDING_TEXT_MAX)
        if f.get("gone"):
            lines.append(WORDS["finding_gone"].format(text=text))
        else:
            tag = WORDS["tag_review"] if f.get("code") == "review" else WORDS["tag_serious"].format(n=f.get("item"))
            lines.append(WORDS["finding"].format(tag=tag, text=text))
            if (u := unjudged_line(f, brief=True)):
                lines.append(WORDS["finding_unjudged"].format(line=u + _tail(f)))
    if live:
        lines += ["", WORDS["h_concerns"]] + [f"- {CODE_WORDS.get(f.get('code'), f.get('code'))}: "
                                              f"{_concerns(b, f, facts, a)}" for f in live]
        lines += ["", WORDS["h_unknown"]] + [f"- {x}" for x in _unknown(b, live, vals)]
        stated = list(dict.fromkeys(" ".join(str(f["stated_plain"]).split()) for f in live if f.get("stated_plain")))
        if stated:
            lines += ["", WORDS["h_stated"]] + [f"- {x}" for x in stated]
    lines += ["", WORDS["h_options"]] + _option_lines(b, opts, fs, fr, memo)
    lines += ["", f"{WORDS['h_robot']} {_robot_line(b['id'], fs)}.", "", f"{WORDS['h_after']} {_after_line(fs)}"]
    text = "\n".join(lines)
    from .task_views import clip_words
    return clip_words(text, BODY_MAX)


def _due(b: dict, f: dict, now: float | None = None) -> tuple[bool, dict | None, str]:
    bid = b["id"]
    now = now or time.time()
    last = _row(db.q1("SELECT * FROM outcome_choices WHERE business_id=? AND finding_id=? AND status='answered' "
                      "ORDER BY id DESC LIMIT 1", (bid, f["id"])))
    void = _last_void(bid, f["id"], last)
    if void and _void_by(void) == "rollback":
        void = None
    vwhy = material({k: v for k, v in (void["finding"] or {}).items() if k != "gone"}, f, {}, {}, back=True) \
        if void else []
    if void and f.get("code") == "review" and not vwhy:
        it = _issue_closed(bid, f.get("seq"))
        if it and float(it.get("reopened_at") or 0) > float(void.get("updated_at") or 0):
            vwhy = [WORDS["m_reopened"]]
    if void and now - float(void.get("updated_at") or 0) < QUIET_S and not vwhy:
        return False, last, ""
    if not last:
        return True, None, "; ".join(vwhy)
    if f.get("code") == "review" and not _open_triggers(bid, last["id"]):
        it = _issue_closed(bid, f.get("seq"))
        if it and float(it.get("reopened_at") or 0) > float(last.get("answered_at") or 0):
            return True, last, WORDS["m_reopened"]
    if (last["finding"] or {}).get("sig") == f.get("sig"):
        return False, last, ""
    if _open_triggers(bid, last["id"]) or db.q1(
            "SELECT 1 FROM audit_triggers WHERE business_id=? AND ref=? AND status='fired' AND result IS NULL LIMIT 1",
            (bid, f"choice:{last['id']}")):
        return False, last, ""
    why = material(last["finding"], f, (last["result"] or {}).get("measures") or {}, _snapshot(b, last["finding"]))
    return bool(why), last, "; ".join(why)


def _void_by(r: dict) -> str:
    return str(((r.get("result") or {}) if isinstance(r.get("result"), dict) else {}).get("by") or "")


def _label(f: dict) -> str:
    name = CODE_WORDS.get(str(f.get("code") or ""), "")
    if not name:
        return ""
    scope = str(f.get("scope") or "")
    return f"“{name}{f' ({scope})' if scope and f.get('code') != 'no_writeoffs' else ''}”"


def _again_void(v: dict) -> str:
    asked, gone = _date(v.get("asked")), _date(v.get("at"))
    key = "again_void" if v.get("asked") and asked != gone else "again_void_day"
    return WORDS[key].format(name=v.get("name") or WORDS["again_void_this"], tid=v.get("tid") or "?", asked=asked,
                             date=gone, why=v["why"])


def _last_void(bid: str, fid: str, last: dict | None) -> dict | None:
    """The finding's newest choice withdrawn ('void') after its latest answer `last` (any, without one)."""
    return _row(db.q1("SELECT * FROM outcome_choices WHERE business_id=? AND finding_id=? AND status='void' AND id>? "
                      "ORDER BY id DESC LIMIT 1", (bid, fid, int((last or {}).get("id") or 0))))


def _answered_parent(r: dict) -> dict | None:
    seen = set()
    p = get(r.get("parent_id")) if r.get("parent_id") else None
    while p and p["id"] not in seen:
        if p["status"] == "answered":
            return p
        seen.add(p["id"])
        p = get(p.get("parent_id")) if p.get("parent_id") else None
    return None


def _open_triggers(bid: str, cid: int) -> list[dict]:
    from . import audit_watch
    return db.q("SELECT * FROM audit_triggers WHERE business_id=? AND ref=? AND status='open' ORDER BY id",
                (bid, f"choice:{cid}"))


def _cancel_triggers(b: dict, cid: int) -> None:
    from . import audit_watch
    for t in _open_triggers(b["id"], cid):
        try:
            audit_watch.cancel(b, t["id"], audit_watch.APP, kind="app")
        except (LookupError, PermissionError):
            pass


def _task_status(tids: Any) -> dict[int, str]:
    """{task id: its status} for the questions given (a deleted one is missing)."""
    tids = sorted({int(t) for t in tids if t})
    if not tids:
        return {}
    return {int(r["id"]): r["status"] for r in
            db.q(f"SELECT id, status FROM tasks WHERE id IN ({','.join('?' * len(tids))})", tuple(tids))}


def _inherit(b: dict, r: dict, applied: dict, action: str) -> dict:
    from . import fit_window, p34
    if action not in ("keep", "rework", "blank", "window"):
        return applied
    p = _answered_parent(r)
    if not p or not _undo_of(b, p):
        return applied
    ap = (p.get("result") or {}).get("applied") or {}
    out = dict(applied)
    still = [m for m in ap.get("blank") or [] if m in p34.blank_of(b)]
    if still:
        out["blank"] = sorted({*(out.get("blank") or []), *still})
    if ap.get("window") is not None and "window" not in out and _same_amount(fit_window.of(b), ap["window"]):
        out["window"], out["was"] = ap["window"], ap.get("was")
    return out


def _settle_closed(b: dict, now: float, *, who: str = "", how: str | None = None, tid: Any = None) -> list[int]:
    bid = b["id"]
    asked = rows(bid, "asked")
    st = _task_status(r["task_id"] for r in asked)
    done = [r for r in asked if st.get(int(r["task_id"] or 0)) not in ("open", "answered")]
    if not done:
        return []
    for r in done:
        h = how if how and tid is not None and int(r["task_id"] or 0) == int(tid) else \
            {"done": "done", "dismissed": "dismiss"}.get(st.get(int(r["task_id"] or 0)) or "", "gone")
        by = who if tid is not None and int(r["task_id"] or 0) == int(tid) else ""
        _set(r["id"], status="answered", answered_by=by, answered_at=now,
             result={"action": "keep", "label": "", "dismissed": h,
                     "did": WORDS["did_dismissed"].format(how=WORDS["dismissed_how"].get(h, h)),
                     "applied": _inherit(b, r, {}, "keep"), "measures": _snapshot(b, r["finding"])})
        try:
            schedule(b, get(r["id"]), now)
        except Exception as e:
            events.emit("error", f"the re-review of outcome choice #{r['id']} could not be scheduled: "
                                 f"{type(e).__name__}: {e}"[:600], business_id=bid)
    for t in sorted({int(r["task_id"] or 0) for r in done}):
        r0 = next(r for r in done if int(r["task_id"] or 0) == t)
        h = (get(r0["id"])["result"] or {}).get("dismissed") or "gone"
        by = who if tid is not None and t == int(tid) and who else ""
        events.emit("supervisor", WORDS["event_dismissed"].format(
            tid=t or "?", how=WORDS["dismissed_how"].get(h, h), by=WORDS["event_by"].format(who=by) if by else ""),
            business_id=bid)
    events.state(bid, "data")
    return [r["id"] for r in done]


def _reopen(b: dict, tid: int) -> list[int]:
    bid = b["id"]
    rs = [r for r in rows(bid, "answered") if int(r["task_id"] or 0) == int(tid)
          and (r["result"] or {}).get("dismissed") and not (r["result"] or {}).get("rereviews")]
    if not rs or any(int(r["task_id"] or 0) != int(tid) for r in rows(bid, "asked")):
        return []
    for r in rs:
        _cancel_triggers(b, r["id"])
        _set(r["id"], status="asked", answer="", answered_by="", answered_at=None, result={})
    events.emit("supervisor", WORDS["event_reopened"].format(tid=tid), business_id=bid)
    events.state(bid, "data")
    return [r["id"] for r in rs]


def task_closed(t: dict, op: str, who: str = "") -> None:
    """app.task_op on an outcome question: Dismiss or Done (the member, or their agent: `who`) settles its choices at once (`_settle_closed`); Reopen asks them again (`_reopen`)."""
    if (t or {}).get("category") != CATEGORY or not t.get("business_id"):
        return
    bid = t["business_id"]
    try:
        b = db.business(bid)
        if not b:
            return
        with _lock(bid):
            if op in ("dismiss", "done"):
                _settle_closed(b, time.time(), who=who, how=op, tid=t["id"])
            elif op == "reopen":
                _reopen(b, int(t["id"]))
    except Exception as e:
        events.emit("error", f"the outcome question #{t.get('id')} could not follow its {op}: {type(e).__name__}: "
                             f"{e}"[:600], business_id=bid)


def _where_now(fs_now: Any, f: dict) -> dict | None:
    if f.get("code") not in ("method_failed", "own_contradicted") or not f.get("scope"):
        return None
    return outcome_audit.where_now(getattr(fs_now, "audit", None), str(f["scope"]), f.get("where"))


def _blank_already(b: dict, f: dict) -> bool:
    try:
        from . import p34
        if f.get("code") != "own_contradicted" or f.get("gone"):
            return False
        ms = {str(m) for m in (f.get("methods") or [f.get("scope")]) if m}
        if not ms or not ms <= set(p34.blank_of(b)):
            return False
        by_app: set[str] = set()
        for r in db.q("SELECT frm, dst FROM risk_journal WHERE business_id=? AND lever='recon.blank' AND cause=? "
                      "ORDER BY id DESC LIMIT 50", (b["id"], APP_BLANK_CAUSE)):
            was, now_ = db.jload(r.get("frm"), []) or [], db.jload(r.get("dst"), []) or []
            by_app |= {str(m) for m in now_ if m not in was}
        return ms <= by_app
    except Exception:
        return False


def _plan(b: dict, findings: list[dict] | None, parent: dict | None, why: str, now: float,
          reask: bool = False, replaces_why: str = "") -> dict | None:
    bid = b["id"]
    _settle_closed(b, now)
    asked = rows(bid, "asked")
    st = _task_status(r["task_id"] for r in asked)
    if any(st.get(int(r["task_id"] or 0)) == "answered" for r in asked):
        return None
    fs_now = serious_now(b)
    given = findings is not None
    fs = [f for f in (findings if given else (fs_now or [])) if f.get("serious") or f.get("gone")]
    rl = _relabel_for(_relabel_open(b), [*fs, *(r["finding"] for r in asked)])
    asked_ids = {r["finding_id"] for r in asked}
    new, parents, voided = [], {}, []
    again = {f["id"] for f in fs if f["id"] in asked_ids} if reask and given else set()
    for f in fs:
        if f["id"] in asked_ids and f["id"] not in again:
            continue
        if parent is not None:
            parents[f["id"]] = parent
        else:
            due, last, changed = _due(b, f, now)
            if not due:
                continue
            if not given and not last and _blank_already(b, f):
                continue
            if last:
                parents[f["id"]] = last
                why = why or changed
            elif changed and (v := _last_void(bid, f["id"], None)):
                voided.append({"tid": v.get("task_id"), "asked": v.get("created_at"), "at": v.get("updated_at"),
                               "why": changed, "id": f["id"], "name": _label(f)})
        new.append(_carried(f, rl, b=b))
    kept, gone, went, back, reword = [], [], 0, 0, []
    for r in asked:
        if r["finding_id"] in again:
            continue
        judged, f = current(b, r["finding"], fs_now)
        was_gone = bool(r["finding"].get("gone"))
        if not judged:
            fk = r["finding"]
            nj = _unjudged(b, fk, fs_now)
            u = fk.get("unjudged") if isinstance(fk.get("unjudged"), dict) else {}
            if nj is not None:
                stamp = {**nj, "since": nj["since"] or now}
                moved = _with_moved(fk, nj)
                if u.get("why") != nj["why"] or moved.get("methods") != fk.get("methods") or \
                        u.get("by") != stamp.get("by"):
                    fk = {**moved, "unjudged": stamp}
                    if fk.get("code") != "review" and not was_gone:
                        reword.append(fk["id"])
                elif any(u.get(k) != stamp.get(k) for k in ("n", "detail", "since", "ids")):
                    r["finding"] = fk = {**fk, "unjudged": stamp}
                    _set(r["id"], finding=fk)
            kept.append((r, fk))
        elif f is None:
            if was_gone:
                kept.append((r, r["finding"]))
            elif (p := _answered_parent(r)) and _undo_of(b, p):
                kept.append((r, {**r["finding"], "gone": True}))
                went += 1
            else:
                gone.append(r)
        else:
            back += was_gone
            w = _where_now(fs_now, r["finding"])
            if w is not None and w != r["finding"].get("where"):
                r["finding"] = {**r["finding"], "where": w}
                _set(r["id"], finding=r["finding"])
            now_f = {**{k: v for k, v in r["finding"].items() if k not in ("gone", "unjudged", *STATED_KEYS)}, **f}
            if r["finding"].get("where"):
                now_f["where"] = r["finding"]["where"]
            if f.get("code") != "review" and not was_gone and \
                    (_stated(f) != _stated(r["finding"]) or r["finding"].get("unjudged")):
                reword.append(f["id"])
            kept.append((r, now_f))
    kept = [(r, _carried(f, rl, b=b)) for r, f in kept]
    fids = set((rl or {}).get("fids") or ())
    relabel = str(rl["why"]) if rl and any(f["id"] in fids for f in [*(f for _r, f in kept), *new]) else None
    if not new and not gone and not went and not back:
        if not reword:
            return None
        return {"asked": asked, "kept": kept, "new": [], "gone": [], "parents": {}, "why": why, "par": None,
                "tids": sorted({int(r["task_id"]) for r in asked if r["task_id"]}), "replaces": None,
                "withdraw": False, "voided": [], "refresh": True, "reworded": reword, "relabel": relabel}
    tids = sorted({int(r["task_id"]) for r in asked if r["task_id"]})
    par = parent or next((parents[f["id"]] for f in new if f["id"] in parents), None) or \
        next((p for p in (_answered_parent(r) for r, _f in kept) if p), None)
    replaces = None
    if tids:
        replaces = {"tid": tids[-1], "why": replaces_why or WORDS["replaces_moved"] if again else
                    (WORDS["replaces_new"] if {f["id"] for f in new} - {v.get("id") for v in voided}
                     else WORDS["replaces_void"]) if new else
                    _replaces_gone(b, gone, went) if gone or went else
                    WORDS["replaces_back"].format(n=back)}
    return {"asked": asked, "kept": kept, "new": new, "gone": gone, "parents": parents, "why": why, "par": par,
            "tids": tids, "replaces": replaces, "withdraw": not new and not kept, "voided": voided, "refresh": False,
            "reworded": [], "relabel": relabel}


def _replaces_gone(b: dict, gone: list[dict], went: int) -> str:
    n = len(gone) + went
    head = WORDS["replaces_gone_one"] if n == 1 else WORDS["replaces_gone"].format(n=n)
    rev = [r for r in gone if (r.get("finding") or {}).get("code") == "review"]
    why = _gone_why(b, [r["finding"] for r in rev], rev, named=True) if rev else None
    return f"{head} — {why}" if why else head


def _stated(f: dict) -> tuple:
    return (tuple(f.get("stated") or ()), str(f.get("stated_text") or ""), str(f.get("stated_plain") or ""),
            tuple(str(x) for x in f.get("declares") or ()))


def _relabelled(p: dict, opts: list[dict]) -> bool:
    labels_now = [_shown(o) for o in opts]
    return any([_shown(o) for o in (r.get("options") or []) if o.get("label")] != labels_now for r in p["asked"])


def _plan_key(p: dict) -> tuple:
    return (tuple(r["id"] for r in p["asked"]),
            tuple((f["id"], f.get("sig"), bool(f.get("gone")), _stated(f), (f.get("unjudged") or {}).get("why"))
                  for _r, f in p["kept"]),
            tuple((f["id"], f.get("sig")) for f in p["new"]), (p["par"] or {}).get("id"), p["why"], p["refresh"],
            p.get("relabel"))


def _refresh_why(p: dict) -> str:
    stated = any(_stated(f) != _stated(r["finding"]) for r, f in p["kept"])
    return WORDS["replaces_stated" if stated else "replaces_unjudged"]


def _compose(b: dict, p: dict, fr: Any) -> tuple[list[dict], str]:
    all_f = [f for _r, f in p["kept"]] + p["new"]
    memo: dict = {}
    if p["refresh"]:
        par = next((x for x in (_answered_parent(r) for r, _f in p["kept"]) if x), None)
        opts = _options(b, all_f, fr, par, memo)
        replaces = {"tid": p["tids"][-1], "why": _refresh_why(p)} \
            if p["tids"] and _relabelled(p, opts) else None
        return opts, _body(b, all_f, opts, fr, parent=par, replaces=replaces, relabel=_relabel_of(p), memo=memo)
    opts = _options(b, all_f, fr, p["par"], memo)
    return opts, _body(b, all_f, opts, fr, replaces=p["replaces"], parent=p["par"], why=p["why"],
                       voided=p["voided"], relabel=_relabel_of(p), memo=memo)


def _relabel_of(p: dict) -> str | None:
    """The open relabel's words a question carries (`_plan`'s `relabel`) — None when its own re-ask says them."""
    r = p.get("relabel")
    return r if r and r != p.get("why") else None


def _refresh(b: dict, plan: dict, opts: list[dict], body: str) -> None:
    from .task_views import clip_words
    bid = b["id"]
    mark = "\n" + WORDS["h_found"] + "\n"
    head = body.split("\n", 1)[0]
    by_task: dict[int, list[tuple[dict, dict]]] = {}
    for r, f in plan["kept"]:
        if r["task_id"]:
            by_task.setdefault(int(r["task_id"]), []).append((r, f))
    for t in plan["tids"]:
        old = db.q1("SELECT body FROM tasks WHERE id=? AND status='open'", (t,))
        if not old:
            continue
        for r, f in by_task.get(t, []):
            _set(r["id"], finding=f, options=opts)
        was = str(old["body"] or "")
        if mark in was and mark in body:
            rec = next((x for x in body[:body.index(mark)].split("\n") if x.startswith(WORDS["h_rec"])), "")
            kept = [x for x in was[:was.index(mark)].split("\n")[1:] if not x.startswith(WORDS["h_rec"])]
            while kept and not kept[0].strip():
                kept.pop(0)
            while kept and not kept[-1].strip():
                kept.pop()
            kept = [x for i, x in enumerate(kept) if x.strip() or (i and kept[i - 1].strip())]
            parts = [head, *(["", rec] if rec else []), *(["", *kept] if kept else []), ""]
            text = "\n".join(parts) + body[body.index(mark):]
        else:
            text = body
        db.x("UPDATE tasks SET body=?, options=? WHERE id=? AND status='open'",
             (clip_words(text, BODY_MAX), db.jdump([_shown(o) for o in opts]), t))
        events.emit("supervisor", WORDS["event_refreshed"].format(
            tid=t, ids=", ".join(plan["reworded"]))[:1000], business_id=bid)
    events.state(bid, "tasks")
    events.state(bid, "data")


def _ended(b: dict, gone: list[dict], now: float) -> None:
    """A withdrawn re-ask (its finding gone, nothing of the earlier answer to undo): the earlier answer's re-review ends as `rereview` ends it then — a line on the card (rr_gone_kept)."""
    for r in gone:
        p = _answered_parent(r)
        if p:
            why = _gone_why(b, [r["finding"]], [r]) if (r.get("finding") or {}).get("code") == "review" else None
            _rr_line(p, WORDS["rr_gone_kept"].format(date=_date(now), why=why or WORDS["m_gone"]), now, material=True)


def _frames(b: dict) -> Any:
    try:
        return frames(b)
    except Exception as e:
        events.emit("error", f"the outcome question could not count the tables: {type(e).__name__}: {e}"[:600],
                    business_id=b["id"])
        return None


def _counted(b: dict, plan: dict) -> tuple[list[dict], str]:
    from . import p34
    gated = p34._measure_gate.acquire(timeout=p34.GATE_WAIT_S)
    fr = None
    try:
        fr = _frames(b)
        return _compose(b, plan, fr)
    finally:
        fr = None
        if gated:
            p34._measure_gate.release()


def _bell(b: dict, now: float) -> bool:
    try:
        last = float(((b.get("meta") or {}).get(BELL_AT)) or 0)
    except (TypeError, ValueError):
        last = 0.0
    ring = not last or now - last >= BELL_GAP_S or bool(db.q1(
        "SELECT 1 FROM outcome_choices WHERE business_id=? AND status='answered' AND answered_at>=? LIMIT 1",
        (b["id"], last)))
    if ring:
        db.merge_meta(b["id"], **{BELL_AT: now})
    return ring


def offer(b: dict, findings: list[dict] | None = None, now: float | None = None, *, parent: dict | None = None,
          why: str = "", bell: bool = True, reask: bool = False, replaces_why: str = "") -> int | None:
    now = now or time.time()
    bid = b["id"]
    if not reask:
        _tell_first(b, now)
    for _try in range(COMPOSE_TRIES):
        with _lock(bid):
            b = db.business(bid) or b
            if b.get("status") == "archived":
                return None
            plan = _plan(b, findings, parent, why, now, reask, replaces_why)
            if plan is None:
                return None
            if plan["withdraw"]:
                _withdraw(b, plan["asked"], plan["tids"], WORDS["void_gone"])
                _ended(b, plan["gone"], now)
                return None
        opts, body = _counted(b, plan)
        with _lock(bid):
            b = db.business(bid) or b
            if b.get("status") == "archived":
                return None
            again = _plan(b, findings, parent, why, now, reask, replaces_why)
            if again is None:
                return None
            if again["withdraw"]:
                _withdraw(b, again["asked"], again["tids"], WORDS["void_gone"])
                _ended(b, again["gone"], now)
                return None
            if _plan_key(again) != _plan_key(plan):
                continue
            if again["refresh"] and not _relabelled(again, opts):
                _refresh(b, again, opts, body)
                return None
            tid, all_f, ring = _ask(b, again, opts, body, now, bell=bell)
        break
    else:
        return None
    what = WORDS["one"] if len(all_f) == 1 else WORDS["several"].format(n=len(all_f))
    if _review_only(all_f):
        text = WORDS["notify_review"].format(name=b.get("name") or bid, who=_review_who(all_f).lower(), what=what,
                                             tid=tid)
    else:
        text = WORDS["notify"].format(name=b.get("name") or bid, what=what, tid=tid)
    try:
        if ring:
            db.notify(bid, "info", text, task_id=tid)
        else:
            for old in again["tids"]:
                db.x("UPDATE notifications SET text=?, task_id=? WHERE business_id=? AND task_id=? AND text LIKE ?",
                     (text, tid, bid, old, "%" + WORDS["notify_tail"].format(tid=old)))
            if bell:
                _repoint(bid, tid, text, now)
    except Exception as e:
        events.emit("error", f"could not notify the member of the outcome question: {e}", business_id=bid)
    events.emit("supervisor", WORDS["event_ask"].format(tid=tid, title=_title(b, all_f),
                                                        ids=", ".join(f["id"] for f in all_f))[:1000], business_id=bid)
    events.state(bid, "tasks")
    events.state(bid, "data")
    return tid


def _repoint(bid: str, tid: int, text: str, now: float) -> None:
    if db.q1("SELECT 1 FROM notifications WHERE business_id=? AND task_id=? LIMIT 1", (bid, tid)):
        return
    head = WORDS["notify_tail"].split("{tid}")[0]
    last = db.q1("SELECT id FROM notifications WHERE business_id=? AND task_id IS NOT NULL AND text LIKE ? "
                 "ORDER BY id DESC LIMIT 1", (bid, "%" + head + "%"))
    if last:
        db.x("UPDATE notifications SET text=?, task_id=? WHERE id=?", (text, tid, last["id"]))
    else:
        db.insert("notifications", {"ts": now, "business_id": bid, "level": "info", "text": text, "read": 1,
                                    "task_id": int(tid)})


def _review_only(fs: list[dict]) -> bool:
    """The question rests on senior reviews' findings alone (its intro, title and notice say a review found them)."""
    return bool(fs) and all(f.get("code") == "review" for f in fs)


def _review_who(fs: list[dict]) -> str:
    return WORDS["review_who"]["several" if len({f.get("review") for f in fs if f.get("review")}) > 1 else "one"]


def _intro_review(fs: list[dict], sent: str) -> str:
    """The intro of a question on senior reviews' findings alone: who found them, and what the count counts (the BLOCKING findings that name a labelling method — never all a review found)."""
    what = WORDS["review_what"]["one"] if len(fs) == 1 else WORDS["review_what"]["several"].format(n=len(fs))
    return WORDS["intro_review"].format(who=_review_who(fs), what=what, sent=sent)


def _title(b: dict, fs: list[dict]) -> str:
    if _review_only(fs):
        return WORDS["title_review"].format(who=_review_who(fs), name=b.get("name") or b["id"])
    return WORDS["title"].format(name=b.get("name") or b["id"])


def _ask(b: dict, plan: dict, opts: list[dict], body: str, now: float, *,
         bell: bool = True) -> tuple[int, list[dict], bool]:
    bid = b["id"]
    kept, new, parents, asked = plan["kept"], plan["new"], plan["parents"], plan["asked"]
    all_f = [f for _r, f in kept] + new
    for f in new:
        if f["id"] in parents:
            _cancel_triggers(b, parents[f["id"]]["id"])
    ids = []
    for r, f in kept:
        ids.append(db.insert("outcome_choices", {
            "business_id": bid, "finding_id": f["id"], "finding": db.jdump(f), "options": db.jdump(opts),
            "status": "asked", "parent_id": r["id"], "created_at": now, "updated_at": now}))
    for f in new:
        ids.append(db.insert("outcome_choices", {
            "business_id": bid, "finding_id": f["id"], "finding": db.jdump(f), "options": db.jdump(opts),
            "status": "asked", "parent_id": (parents.get(f["id"]) or {}).get("id"), "created_at": now,
            "updated_at": now}))
    if asked:
        gone_ids = {r["id"] for r in plan["gone"]}
        _record_gone(b, [r for r in asked if r["id"] in gone_ids])
        for r in asked:
            _set(r["id"], status="void" if r["id"] in gone_ids else "superseded")
        _ended(b, plan["gone"], now)
    title = _title(b, all_f)
    tid = db.insert("tasks", {"business_id": bid, "list": "question", "title": title, "body": body,
                              "options": db.jdump([_shown(o) for o in opts]), "links": db.jdump([]),
                              "owner": "user", "status": "open", "created_by": "supervisor",
                              "category": CATEGORY, "ref": f"{CATEGORY}:{ids[0]}", "holds": "nothing",
                              "created_at": now, "updated_at": now})
    for i in ids:
        db.x("UPDATE outcome_choices SET task_id=? WHERE id=?", (tid, i))
    if asked:
        for r in plan["gone"]:
            _set(r["id"], result={**(r.get("result") or {}), "replaced_by": int(tid)})
        _dismiss(plan["tids"], _replaced_note(asked, all_f, tid, plan, b))
    if not bell:
        db.merge_meta(bid, **{BELL_AT: now})
        return tid, all_f, False
    return tid, all_f, _bell(b, now)


def _replaced_note(asked: list[dict], now_f: list[dict], tid: int, plan: dict | None = None,
                   b: dict | None = None) -> str:
    old = {r["finding_id"] for r in asked}
    new = {f["id"] for f in now_f}
    if old == new:
        why = (_refresh_why(plan) if plan.get("refresh") else (plan.get("replaces") or {}).get("why")) \
            if plan else None
        return WORDS["task_replaced_why"].format(tid=tid, why=why) if why else \
            WORDS["task_replaced"].format(tid=tid)
    gone = [r for r in asked if r["finding_id"] not in new]
    if b and any((r.get("finding") or {}).get("code") == "review" for r in gone):
        why = _gone_why(b, [r["finding"] for r in gone], gone, named=True)
        k = len(new - old)
        return WORDS["task_replaced_review"].format(
            tid=tid, why=why, added=WORDS["task_replaced_review_added"].format(n=_exact(k)) if k else "")
    parts = []
    for k, n in (("task_replaced_gone", len(old - new)), ("task_replaced_added", len(new - old))):
        if n:
            parts.append(WORDS[k].format(n=f"{_exact(n)} {WORDS['task_replaced_finding']['one' if n == 1 else 'many']}"
                                         if not parts else _exact(n)))
    key = "task_replaced_changed_review" if _review_only([r.get("finding") or {} for r in asked]) and \
        _review_only(now_f) else "task_replaced_changed"
    return WORDS[key].format(tid=tid, changes=", ".join(parts))


def _dismiss(tids: list[int], note: str = "") -> None:
    for t in tids:
        db.x("UPDATE tasks SET status='dismissed', answer=CASE WHEN ?<>'' THEN ? ELSE answer END, updated_at=? "
             "WHERE id=? AND status='open'", (note, note, time.time(), t))


def closed_note(t: dict) -> str:
    if not t.get("id"):
        return ""
    rs = [_row(r) for r in db.q("SELECT * FROM outcome_choices WHERE task_id=? ORDER BY id", (int(t["id"]),))]
    if not rs or any(r["status"] not in ("void", "superseded") for r in rs):
        return ""
    if any(r["status"] == "superseded" for r in rs):
        ids = [r["id"] for r in rs]
        nxt = db.q1(f"SELECT task_id FROM outcome_choices WHERE parent_id IN ({','.join('?' * len(ids))}) AND "
                    "task_id IS NOT NULL AND task_id<>? ORDER BY id LIMIT 1", (*ids, int(t["id"])))
        if not nxt:
            return ""
        void = [r for r in rs if r["status"] == "void"]
        if not void:
            return WORDS["task_replaced_plain"].format(tid=nxt["task_id"])
        b = db.business(t.get("business_id")) if t.get("business_id") else None
        parts = []
        for r in void:
            f = r["finding"] or {}
            why = (_gone_why(b, [f], [r]) if b else None) or WORDS["gone_audit"]["one"]
            parts.append(WORDS["task_part_one"].format(name=_label(f) or WORDS["again_void_this"], why=why))
        lst = "; ".join(parts)
        gone = WORDS["task_part_gone"].format(list=lst, stop="" if re.search(r"[.!?…][”\"]?$", lst) else ".")
        return WORDS["task_replaced_part"].format(tid=nxt["task_id"], gone=gone)
    if all(_void_by(r) == "rollback" for r in rs):
        return WORDS["task_void_rollback"]
    return _void_note(rs, db.business(t.get("business_id")) if t.get("business_id") else None)


def _void_note(asked: list[dict], b: dict | None = None) -> str:
    why = _gone_why(b, [r["finding"] for r in asked], asked) if b else None
    if why:
        return WORDS["task_void_why"].format(why=why, stop="" if re.search(r"[.!?…][”\"]?$", why) else ".")
    return WORDS["task_void"].format(what=WORDS["task_void_what"]["one" if len(asked) <= 1 else "many"])


def _withdraw(b: dict, asked: list[dict], tids: list[int], why: str) -> None:
    _record_gone(b, asked)
    for r in asked:
        _set(r["id"], status="void")
    _dismiss(tids, _void_note(asked, b))
    for t in tids:
        events.emit("supervisor", WORDS["event_void"].format(tid=t, why=why), business_id=b["id"])
    events.state(b["id"], "tasks")
    events.state(b["id"], "data")



def _chosen(opts: list[dict], answer: str) -> dict | None:
    """The option an answer names: its label as the question shows it (the recommended one with its mark — `_shown`) or without the mark (an agent's typed answer); None when it names none."""
    a = " ".join(str(answer or "").split()).lower()
    for o in opts:
        if a in (" ".join(o["label"].split()).lower(), " ".join(_shown(o).split()).lower()):
            return o
    return None


def _apply(b: dict, rs: list[dict], opt: dict, who: str) -> tuple[str, dict]:
    from . import fit_window, label_policy, labels, p34
    act, arg = opt["action"], opt.get("arg") or {}
    bid = b["id"]
    if act == "keep":
        return WORDS["did_keep"], {}
    if act == "blank":
        ms = list(arg.get("methods") or [])
        label_policy.store_blank(b, sorted({*p34.blank_of(b), *ms}), who, notify=False, stamp=False,
                                 cause=BLANK_CAUSE)
        return WORDS["did_blank"].format(methods=_join(ms)), {"blank": ms}
    if act == "window":
        was = fit_window.of(b)
        menu = arg.get("menu")
        how, st = fit_window.placed(b, menu) if menu else ("missing", None)
        if how == "short":
            return WORDS["did_window_short"].format(menu=menu, n=_exact(st["raw"]), mm=fit_window.MENUS_MIN), {}
        if how == "uncounted":
            return WORDS["did_window_uncounted"].format(menu=menu), {}
        if how == "missing":
            n = min(int(arg["menus"]), int((st or {}).get("total") or arg["menus"]))
            win = {"menus": max(n, fit_window.MENUS_MIN)}
            fit_window.store(b, win, who, notify=False)
            return WORDS["did_window_count"].format(n=_exact(win["menus"]), menu=menu), {"window": win, "was": was}
        win = {"from": p34._anchor(menu), "kept": int(st["menus"])}
        fit_window.store(b, win, who, notify=False)
        return WORDS["did_window"].format(n=_exact(win["kept"]), menu=menu), {"window": win, "was": was}
    if act == "rework":
        why = labels.base_refusal(b, scheduled=False) or labels.gate(b, scheduled=False)
        if why:
            return WORDS["did_rework_refused"].format(why=why), {}
        review = all(str(r["finding_id"]).startswith(REVIEW_PREFIX) for r in rs)
        busy = WORDS["did_rework_busy_review" if review else "did_rework_busy"]
        if labels.active_pass(bid):
            return busy, {}
        rid = labels.queue_pass(b, "audit", member=caller.is_member(who), by=caller.third_person(who),
                                why=_rework_why(rs, b))
        return (WORDS["did_rework"] if rid else busy), ({"pass": rid} if rid else {})
    if act == "undo" and "blank" in arg:
        label_policy.store_blank(b, sorted(set(p34.blank_of(b)) - set(arg["blank"])), who, notify=False,
                                 stamp=False, cause=BLANK_CAUSE)
        return WORDS["did_undo_blank"].format(methods=_join(arg["blank"])), {"unblank": arg["blank"]}
    if act == "undo":
        back = arg.get("window") or {}
        if "from" in p34.norm_window(back):
            got, errs = fit_window.anchored(b, back)
            back = got if not errs and got else back
        fit_window.store(b, back, who, notify=False)
        return WORDS["did_undo_window"].format(window=fit_window._the(arg.get("window") or {})), \
            {"restored": arg.get("window") or {}}
    return WORDS["did_keep"], {}


def _rework_why(rs: list[dict], b: dict | None = None) -> str:
    from . import label_issues
    now_by = {}
    if b is not None:
        try:
            now_by = {x["id"]: x for x in serious_now(b) or []}
        except Exception:
            now_by = {}
    lines = []
    for r in rs:
        f = now_by.get(r["finding_id"]) or r["finding"]
        text = label_issues._safe(outcome_audit.compact_text(f) or r["finding_id"], FINDING_TEXT_MAX)
        fid = str(r["finding_id"])
        lines.append(WORDS["rework_review"].format(seq=fid[len(REVIEW_PREFIX):], text=text)
                     if fid.startswith(REVIEW_PREFIX) else WORDS["rework_audit"].format(text=text))
    return WORDS["rework_why"].format(lines="\n".join(lines))


def _snapshot(b: dict, f: dict) -> dict:
    """The measures a re-review compares with (audit_watch.measures): the finding's methods' deals, comparable deals and own trades compared, the own positions settled, the newer side of the split."""
    from . import audit_watch
    vals = audit_watch.measures(b)
    out = {"own_settled": vals.get("own_settled", 0.0)}
    for k in ("menus_after_split", "labelled_deals"):
        if k in vals:
            out[k] = vals[k]
    for m in _watched(f):
        for name in ("method_deals", "method_comparable", "own_compared"):
            v = audit_watch.value_of(vals, name, m)
            if v is not None:
                out[f"{name}:{m}"] = v
    return out


HELD = ("budget", "resources", "archived")


def _answer_hook(task: dict, answer: str) -> bool:
    if task.get("category") != CATEGORY or task.get("created_by") != "supervisor" or not task.get("business_id"):
        return False
    now = time.time()
    bid = task["business_id"]
    with _lock(bid):
        rs = [_row(r) for r in db.q("SELECT * FROM outcome_choices WHERE task_id=? ORDER BY id", (task.get("id"),))]
        b = db.business(bid)
        rs = [r for r in rs if r["status"] == "asked"]
        if not rs or not b:
            return True
        who = task.get("answered_by") or caller.MEMBER
        opt = _chosen(rs[0]["options"], answer)
        unmatched = opt is None
        if not unmatched and opt["action"] == "rework" and b.get("status") in HELD:
            return False
        opt = opt or {"label": _clip(answer, 200), "action": "keep", "arg": {}}
        from . import label_policy
        before = label_policy.blank(b)
        try:
            did, applied = _apply(b, rs, opt, who)
            if unmatched:
                did = WORDS["did_unmatched"]
        except Exception as e:
            did, applied = WORDS["did_failed"].format(why=f"{type(e).__name__}: {e}"[:200]), {}
            events.emit("error", f"the outcome question's answer could not be applied: {type(e).__name__}: {e}"[:600],
                        business_id=bid)
        b = db.business(bid) or b
        if not unmatched:
            label_policy.stamp_basis(b, answer=True, asked_at=min(float(r["created_at"] or now) for r in rs),
                                     before=before)
        elif _relabel_open(b):
            did = WORDS["did_unmatched_relabel"]
        for r in rs:
            if "unjudged" in (r["finding"] or {}):
                r["finding"] = {k: v for k, v in r["finding"].items() if k != "unjudged"}
                _set(r["id"], finding=r["finding"])
            _set(r["id"], status="answered", answer=str(answer or "")[:300], answered_by=who, answered_at=now,
                 result={"action": opt["action"], "label": opt["label"], "did": did,
                         "applied": _inherit(b, r, applied, opt["action"]),
                         "measures": _snapshot(b, r["finding"]), **({"unmatched": True} if unmatched else {})})
        for r in rs:
            try:
                schedule(b, get(r["id"]), now)
            except Exception as e:
                events.emit("error", f"the re-review of outcome choice #{r['id']} could not be scheduled: "
                                     f"{type(e).__name__}: {e}"[:600], business_id=bid)
    events.emit("supervisor", WORDS["event_answer"].format(tid=task.get("id"), who=who, label=opt["label"], did=did)
                [:1000], business_id=bid)
    events.state(bid, "data")
    events.state(bid, "tasks")
    return True


def register_hooks(hooks: list | None = None) -> None:
    if hooks is None:
        from . import app as _app
        hooks = _app.ANSWER_HOOKS
    if _answer_hook not in hooks:
        hooks.append(_answer_hook)



def _watched(f: dict) -> list[str]:
    from .labels import METHOD_ID
    ms = list(f.get("methods") or [])
    return [m for m in ms if METHOD_ID.match(m or "")][:METHODS_WATCHED]


def _specs(f: dict) -> list[tuple[str, str | None, str]]:
    code = f.get("code")
    if code == "split":
        return [("menus_after_split", None, "x2")]
    if code == "no_writeoffs":
        return [("labelled_deals", None, "x2"), ("own_settled", None, f">={OWN_FIRST}")]
    out = []
    for m in _watched(f):
        out += [("method_comparable", m, "x2"), ("own_compared", m, f">={OWN_FIRST}")]
    return out or [("labelled_deals", None, "x2")]


def _cond(vals: dict, measure: str, scope: str | None, cond: str) -> str | None:
    from . import audit_watch
    v = audit_watch.value_of(vals, measure, scope)
    if cond.startswith("x"):
        if v is None or v <= 0:
            return f">={COMPARABLE_FIRST}" if measure == "method_comparable" else None
        return cond
    n = float(cond[2:])
    if v is not None and v >= n:
        return f"+{int(n)}"
    return cond


def schedule(b: dict, r: dict, now: float | None = None) -> list[int]:
    from . import audit_watch
    now = now or time.time()
    f = r["finding"]
    vals = audit_watch.measures(b)
    k = len((r.get("result") or {}).get("rereviews") or [])
    group = f"choice:{r['id']}:{k}"
    why = _clip(WORDS["why_trigger"].format(finding=_clip(outcome_audit.plain(f) or f.get("id"), 80),
                                            tid=r.get("task_id")),
                audit_watch.WHY_MAX)
    ids: list[int] = []
    own = _specs(f)
    for measure, scope, cond in dict.fromkeys([*own, ("labelled_deals", None, "x2"),
                                               ("own_settled", None, f">={OWN_FIRST}")]):
        if ids and (measure, scope, cond) not in own:
            break
        c = _cond(vals, measure, scope, cond)
        if not c:
            continue
        try:
            t = audit_watch.add(b, measure, scope, c, "rereview", why, audit_watch.APP,
                                backstop_days=audit_watch.BACKSTOP_DAYS if not ids else 0, ref=f"choice:{r['id']}",
                                group=group, now=now)
        except audit_watch.Invalid:
            continue
        ids.append(int(t["id"]))
    res = dict(r.get("result") or {})
    res["triggers"] = [*(res.get("triggers") or []), *ids]
    _set(r["id"], result=res)
    return ids


def material(old: dict, new: dict | None, then: dict, now: dict, back: bool = False) -> list[str]:
    if new is None:
        return [WORDS["m_gone"]]
    out: list[str] = []
    said: set[str] = set()
    if bool(old.get("serious")) != bool(new.get("serious")):
        out.append(WORDS["m_serious"])
    stated = [m for m in new.get("stated") or [] if m not in (old.get("stated") or [])]
    if stated:
        out.append(WORDS["m_stated_back" if back else "m_stated"].format(methods=_join(stated)))
    on, nn = old.get("numbers") or {}, new.get("numbers") or {}
    for k in sorted(set(on) & set(nn)):
        a, z = on[k], nn[k]
        what = NUMBER_WORDS.get(k, k)
        if isinstance(a, bool) or isinstance(z, bool) or a is None or z is None:
            continue
        n0 = len(out)
        if isinstance(a, str) or isinstance(z, str):
            if str(a) != str(z):
                out.append(WORDS["m_number"].format(what=what, old=a, new=z))
        elif isinstance(a, float) or isinstance(z, float):
            if (float(a) <= 1 and float(z) <= 1 and k in ("distance", "share")) or k in RATE_KEYS:
                if abs(float(z) - float(a)) >= SHARE_MOVE - 1e-9:
                    out.append(WORDS["m_number"].format(what=what, old=_pct(a), new=_pct(z)))
            elif float(a) and abs(float(z) - float(a)) / abs(float(a)) >= COUNT_MOVE:
                out.append(WORDS["m_number"].format(what=what, old=_exact(a), new=_exact(z)))
        elif int(a) and abs(int(z) - int(a)) / abs(int(a)) >= COUNT_MOVE:
            out.append(WORDS["m_number"].format(what=what, old=_exact(a), new=_exact(z)))
        if len(out) > n0:
            said.add(k)
    for m in _watched(old):
        mine = old.get("scope") == m
        a, z = float(then.get(f"method_comparable:{m}") or 0), float(now.get(f"method_comparable:{m}") or 0)
        if ((a and z >= 2 * a) or (not a and z >= COMPARABLE_FIRST)) and not (mine and "comparable" in said):
            out.append(WORDS["m_comparable"].format(method=m, old=_exact(a), new=_exact(z)))
        a, z = float(then.get(f"own_compared:{m}") or 0), float(now.get(f"own_compared:{m}") or 0)
        if ((a < OWN_FIRST <= z) or (a >= OWN_FIRST and z >= 2 * a)) and not (mine and "compared" in said):
            out.append(WORDS["m_own"].format(method=m, old=_exact(a), new=_exact(z)))
    if old.get("code") == "no_writeoffs":
        a, z = float(then.get("own_settled") or 0), float(now.get("own_settled") or 0)
        if (a < OWN_FIRST <= z) or (a >= OWN_FIRST and z >= 2 * a):
            out.append(WORDS["m_settled"].format(old=_exact(a), new=_exact(z)))
    return out


def _rr_line(r: dict, line: str, now: float, **extra: Any) -> None:
    res = dict(r.get("result") or {})
    res["rereviews"] = [*(res.get("rereviews") or []), {"at": now, "line": line, **extra}][-REREVIEWS_KEPT:]
    _set(r["id"], result=res)
    r["result"] = res


def rereview(b: dict, ref: str, now: float | None = None) -> str:
    from . import audit_watch
    now = now or time.time()
    cid = str(ref or "").split(":", 1)[1] if str(ref or "").startswith("choice:") else ref
    r = get(cid)
    if not r or r["business_id"] != b.get("id"):
        return WORDS["rr_moot"].format(status="unknown")
    if r["status"] != "answered":
        return WORDS["rr_moot"].format(status=WORDS["status"].get(r["status"], r["status"]))
    b = db.business(b["id"]) or b
    date = _date(now)
    with _lock(b["id"]):
        r = get(r["id"]) or r
        if r["status"] != "answered":
            return WORDS["rr_moot"].format(status=WORDS["status"].get(r["status"], r["status"]))
        fs_now = serious_now(b) if r["finding"].get("code") != "review" else None
        judged, new = current(b, r["finding"], fs_now)
        nj = None if judged else _unjudged(b, r["finding"], fs_now)
        if nj is not None:
            if (r["result"] or {}).get("rereview_due"):
                res = {k: v for k, v in r["result"].items() if k != "rereview_due"}
                _set(r["id"], result=res)
                r["result"] = res
            last = ((r["result"] or {}).get("rereviews") or [{}])[-1]
            was = last.get("unjudged") if isinstance(last.get("unjudged"), dict) else {}
            since = nj["since"] or (was.get("since") if was.get("why") == nj["why"] else None) or now
            stamp = {**nj, "since": since}
            line = WORDS["rr_unjudged"].format(date=date, line=unjudged_line({"unjudged": stamp}))
            if was != stamp:
                _rr_line(r, line, now, material=False, unjudged=stamp)
            schedule(b, r, now)
            return line
        if not judged:
            line = WORDS["rr_older"].format(date=date, days=PENDING_DAYS)
            if not (((r["result"] or {}).get("rereviews") or [{}])[-1]).get("older"):
                _rr_line(r, line, now, material=False, older=True)
            _pend(b, r, now)
            return line
        if (r["result"] or {}).get("rereview_due"):
            res = {k: v for k, v in r["result"].items() if k != "rereview_due"}
            _set(r["id"], result=res)
            r["result"] = res
        why = material(r["finding"], new, (r["result"] or {}).get("measures") or {}, _snapshot(b, r["finding"]))
        if new is None and r["finding"].get("code") == "review":
            why = [_gone_why(b, [r["finding"]]) or WORDS["m_gone"]]
        if why:
            said = "; ".join(why)
            if new is None and not _undo_of(b, r):
                line = WORDS["rr_gone_kept"].format(date=date, why=said)
                _rr_line(r, line, now, material=True)
                return line
            f = new if new is not None else {**r["finding"], "gone": True}
            tid = offer(b, [f], now, parent=r, why=said) or (db.q1(
                "SELECT task_id FROM outcome_choices WHERE business_id=? AND finding_id=? AND status='asked' "
                "ORDER BY id DESC LIMIT 1", (b["id"], f["id"])) or {}).get("task_id")
            line = WORDS["rr_asked"].format(date=date, why=said, tid=tid or "?")
            _rr_line(r, line, now, material=True, task_id=tid)
            return line
        ms = _watched(r["finding"])
        vals = audit_watch.measures(b)
        if ms and r["finding"].get("code") != "split" and \
                not any(audit_watch.value_of(vals, "method_deals", m) for m in ms):
            line = WORDS["rr_unchanged_end"].format(date=date, method=_join(ms))
            _rr_line(r, line, now, material=False)
            return line
        line = WORDS["rr_unchanged"].format(date=date)
        _rr_line(r, line, now, material=False)
        schedule(b, r, now)
        return line


def _pend(b: dict, r: dict, now: float) -> list[int]:
    from . import audit_watch
    res = dict(r.get("result") or {})
    res.setdefault("rereview_due", now)
    _set(r["id"], result=res)
    r["result"] = res
    if _open_triggers(b["id"], r["id"]):
        return []
    why = _clip(WORDS["why_pending"].format(finding=_clip(outcome_audit.plain(r["finding"]) or r["finding"].get("id"),
                                                          80),
                                            tid=r.get("task_id")), audit_watch.WHY_MAX)
    for measure, cond in (("menus", "+1"), ("own_settled", "+1")):
        try:
            t = audit_watch.add(b, measure, None, cond, "rereview", why, audit_watch.APP, backstop_days=PENDING_DAYS,
                                ref=f"choice:{r['id']}", group=f"choice:{r['id']}:pending", now=now)
        except audit_watch.Invalid:
            continue
        res["triggers"] = [*(res.get("triggers") or []), int(t["id"])]
        _set(r["id"], result=res)
        return [int(t["id"])]
    return []


def pending_rereviews(b: dict, now: float | None = None) -> list[str]:
    from . import audit_watch
    now = now or time.time()
    bid = b["id"]
    due = [r for r in rows(bid, "answered") if (r["result"] or {}).get("rereview_due")]
    if not due or serious_now(b) is None:
        return []
    out = []
    for r in due:
        ref = f"choice:{r['id']}"
        opened = _open_triggers(bid, r["id"])
        took = [audit_watch._changed("UPDATE audit_triggers SET status='cancelled', cancelled_at=?, cancelled_by=? "
                                     "WHERE id=? AND status='open'", (now, audit_watch.APP, t["id"])) for t in opened]
        busy = db.q1("SELECT 1 FROM audit_triggers WHERE business_id=? AND ref=? AND status='fired' AND result IS NULL "
                     "LIMIT 1", (bid, ref))
        if any(took) or (not opened and not busy):
            out.append(rereview(b, ref, now))
    return out




def _blank_rows(bid: str, methods: set[str]) -> list[dict]:
    """The latest answered choice of each finding whose answer left one of `methods` blank (its `applied` — an inherited one included)."""
    latest: dict[str, dict] = {}
    for r in rows(bid, "answered"):
        latest[r["finding_id"]] = r
    return [r for r in latest.values()
            if methods & set((((r.get("result") or {}).get("applied") or {}).get("blank")) or [])]


def _named(rs: list[dict], moved: dict) -> bool:
    """Whether any of the choices `rs` names a method the relabel touched (else each carries every moved id)."""
    return any(set(r["finding"].get("methods") or []) & set(moved) for r in rs)


def _relabel_open(b: dict) -> dict | None:
    from . import label_policy, p34
    if not p34.blank_of(b):
        return None
    t = (label_policy.blank_basis(b) or {}).get("told")
    return t if isinstance(t, dict) and t.get("why") and isinstance(t.get("moved"), dict) else None


def _touches(f: dict, rl: dict) -> bool:
    """Whether the finding `f` names a method the relabel `rl` touched (a method left blank it moved) or an id that labels or names that method's rows now."""
    moved = rl.get("moved") or {}
    ids = set(moved) | {str(i) for v in moved.values() for i in (v or [])}
    return bool(ids & {str(m) for m in f.get("methods") or []})


def _relabel_for(rl: dict | None, fs: list[dict]) -> dict | None:
    if not rl or rl.get("fids"):
        return rl
    return {**rl, "fids": [f["id"] for f in fs if f.get("id") and _touches(f, rl)]}


def _carried(f: dict, rl: dict | None, was: dict | None = None, b: dict | None = None) -> dict:
    if not rl or f.get("id") not in set(rl.get("fids") or ()):
        return f
    known: set[str] = set()
    if b is not None:
        f = _offerable(b, f, rl, was)
        known = (_basis_known(b) or set()) - set(_blank_now(b))
    moved = rl.get("moved") or {}
    have = set((was or f).get("methods") or []) | set(f.get("methods") or [])
    mine = [m for m in moved if m in have or not rl.get("named")]
    add = [i for m in mine for i in _method_ids(moved[m]) if i not in (f.get("methods") or []) and i not in known]
    if not add:
        return f
    return {**f, "methods": list(dict.fromkeys([*(f.get("methods") or []), *add])),
            "relabel_ids": list(dict.fromkeys([*(f.get("relabel_ids") or []), *add]))}


def _offerable(b: dict, f: dict, rl: dict, was: dict | None = None) -> dict:
    blank = set(_blank_now(b))
    keep = blank | set((was or {}).get("methods") or [])
    known = _basis_known(b)
    ok = [m for m in f.get("methods") or [] if m in keep or (not rl.get("spread") and known is not None
                                                            and m not in known)]
    return f if ok == list(f.get("methods") or []) else {**f, "methods": ok}


def _blank_now(b: dict) -> list[str]:
    from . import p34
    return list(p34.blank_of(b))


def _basis_known(b: dict) -> set[str] | None:
    """The ids that labelled, or named on the sales tape, any of the history when the member chose (the basis of their answer — outcome_audit.known_ids: one list blanks both) — None without a basis."""
    from . import label_policy
    basis = (label_policy.blank_basis(b) or {}).get("basis")
    return outcome_audit.known_ids(basis) if basis else None


_TELLING = threading.local()


def _tell_first(b: dict, now: float) -> None:
    from . import p34
    if getattr(_TELLING, "on", False) or not p34.blank_of(db.business(b["id"]) or b):
        return
    _TELLING.on = True
    try:
        blank_moves(db.business(b["id"]) or b, now)
    except Exception as e:
        events.emit("error", f"a relabel of a method left blank could not be told: {type(e).__name__}: {e}"[:600],
                    business_id=b["id"])
    finally:
        _TELLING.on = False


def tab_changed(b: dict, told: dict | None, old: list[str], new: list[str], who: str,
                now: float | None = None) -> int | None:
    from . import label_policy
    now = now or time.time()
    bid = b["id"]
    every = rows(bid, "asked")
    fids = set((_relabel_for(told, [r["finding"] for r in every]) or {}).get("fids") or ()) \
        if isinstance(told, dict) and isinstance(told.get("moved"), dict) else set()
    if not fids:
        return None
    asked = [r for r in every if r["finding_id"] in fids]
    st = _task_status(r["task_id"] for r in asked)
    asked = [r for r in asked if st.get(int(r["task_id"] or 0)) == "open"]
    if not asked:
        return None
    fs_now = serious_now(b)
    fs = []
    for r in asked:
        fk = r["finding"]
        drop = set(fk.get("relabel_ids") or ())
        base = {k: v for k, v in fk.items() if k != "relabel_ids"}
        base["methods"] = [m for m in fk.get("methods") or [] if m not in drop]
        judged, f = current(b, base, fs_now)
        fs.append(dict(f) if f is not None else base if not judged else {**base, "gone": True})
    parent = next((p for p in (_answered_parent(r) for r in sorted(asked, key=lambda r: -r["id"])) if p), None)
    nw = label_policy.BLANK_WORDS
    why = WORDS["replaces_tab"].format(who=who, now=_ids_said(new) or nw["nothing"], was=_ids_said(old) or nw["nothing"])
    return offer(db.business(bid) or b, fs, now, parent=parent, bell=False, reask=True, replaces_why=why)


def _reask_blank(b: dict, rs: list[dict], moved: dict[str, list[str]], why: str,
                 now: float, *, spread: bool = False) -> tuple[int | None, int | None]:
    fs_now = serious_now(b)
    fs = []
    rl = {"moved": moved, "named": _named(rs, moved), "fids": [r["finding_id"] for r in rs],
          **({"spread": True} if spread else {})}
    for r in rs:
        judged, new = current(b, r["finding"], fs_now)
        if new is not None:
            f = dict(new)
        elif not judged:
            nj = _unjudged(b, r["finding"], fs_now)
            f = {**(_with_moved(r["finding"], nj) if nj else r["finding"]),
                 **({"unjudged": {**nj, "since": nj["since"] or now}} if nj else {})}
        else:
            f = {**r["finding"], "gone": True}
        fs.append(_carried(f, rl, r["finding"], b))
    parent = max(rs, key=lambda r: r["id"])
    tid = offer(b, fs, now, parent=parent, why=why, bell=False, reask=True)
    held = None if tid else _held(b["id"])
    for r in rs:
        _cancel_triggers(b, r["id"])
        _rr_line(r, WORDS["rr_asked"].format(date=_date(now), why=why, tid=tid or held or "?"), now, material=True,
                 task_id=tid or held)
    return tid, held


def _relabel_asked(bid: str, told: dict) -> bool:
    asked = [r for r in rows(bid, "asked") if r["finding_id"] in set(told.get("fids") or ())]
    st = _task_status(r["task_id"] for r in asked)
    return any(st.get(int(r["task_id"] or 0)) in ("open", "answered") for r in asked)


def _settle_relabel(b: dict, told: dict, blank: list[str], few: tuple[int, int], now: float) -> bool:
    bid = b["id"]
    fids, left, asked = set(told.get("fids") or ()), set(blank), rows(bid, "asked")
    st = _task_status(r["task_id"] for r in asked)
    answered = {r["finding_id"]: r for r in rows(bid, "answered")}
    fs_now = serious_now(b)
    for r in asked:
        first = (r["options"] or [{}])[0]
        res = (answered.get(r["finding_id"]) or {}).get("result")
        if r["finding_id"] not in fids or st.get(int(r["task_id"] or 0)) != "open" or \
                not first.get("recommended") or first.get("action") != "keep" or \
                res is None or res.get("dismissed") or res.get("unmatched"):
            return False
        judged, f = current(b, r["finding"], fs_now)
        f = f if judged else r["finding"]
        if f is not None and not f.get("gone") and not (f.get("methods") and set(f["methods"]) <= left):
            return False
    said = {"n": _exact(few[0]), "base": _exact(few[1])}
    _dismiss(sorted(st), WORDS["task_settled"].format(**said))
    st = _task_status(st)
    shut = [r for r in asked if st.get(int(r["task_id"])) == "dismissed"]
    for r in shut:
        _set(r["id"], status="superseded", result={**(r["result"] or {}), "by": "settled"})
    for p in {r["finding_id"]: answered[r["finding_id"]] for r in shut}.values():
        _rr_line(p, WORDS["rr_settled"].format(date=_date(now), tid=shut[0]["task_id"], **said), now, material=False)
        try:
            if not _open_triggers(bid, p["id"]):
                schedule(b, p, now)
        except Exception as e:
            events.emit("error", f"the re-review of outcome choice #{p['id']} could not be scheduled: "
                                 f"{type(e).__name__}: {e}"[:600], business_id=bid)
    events.state(bid, "tasks")
    events.state(bid, "data")
    return len(shut) == len(asked)


def _held(bid: str) -> int | None:
    asked = rows(bid, "asked")
    st = _task_status(r["task_id"] for r in asked)
    return next((int(r["task_id"]) for r in asked if st.get(int(r["task_id"] or 0)) == "answered"), None)


def _bw() -> dict:
    from . import label_policy
    return label_policy.BLANK_WORDS


def _kind(n: int) -> str:
    return "none" if not n else "one" if n == 1 else "many"


def blank_said(c: dict) -> tuple[str, list[str], dict[str, list[str]], bool]:
    from .label_issues import _safe
    from .labels import METHODS_MAX
    from .profile_child import OTHER
    bw = _bw()
    parts, touched, moved = [], [], {}
    known: list[str] = []
    nw, ns = bw["moved_none_id"], bw["moved_sales_none_id"]
    none_m = none_s = spread = False
    by_class = c.get("by") == "class"
    uw = bw["moved_unit"].get(c.get("unit") or "deals") or bw["moved_unit"]["deals"]

    def offer(m: str, x: dict, ids: list) -> None:
        nonlocal spread
        new = set(x.get("new") or ())
        spread = spread or OTHER in ids
        moved.setdefault(m, []).extend(i for i in _method_ids(ids) if i in new)
        known.extend(i for i in _method_ids(ids) if i not in new and i not in (c.get("blank") or ()))

    for m, x in sorted((c.get("methods") or {}).items()):
        if not outcome_audit._touched(x):
            continue
        touched.append(m)
        head = dict(method=_safe(m, 60), now=_exact(x["now"]), then=_exact(x["then"]), unit=uw["many"])
        if by_class and x["absent"]:
            parts.append(bw["moved_class"].format(**head, ids=_ids_said(x["to"]) or "—"))
            continue
        bits = []
        if x["out"]:
            bits.append(bw["moved_out"].format(n=_exact(x["out"]), ids=_ids_said(x["to"], nw)))
            offer(m, x, x["to"])
        if x.get("maybe_out"):
            bits.append(bw["moved_maybe_out"].format(n=_exact(x["maybe_out"]), ids=_ids_said(x["maybe_to"], nw)))
            spread = spread or OTHER in (x.get("maybe_to") or ())
        if x["in"]:
            bits.append(bw["moved_in"].format(n=f"{_exact(x['in'])} {uw['one' if x['in'] == 1 else 'many']}",
                                              ids=_ids_said(x["from"], nw)))
        if x.get("maybe_in"):
            bits.append(bw["moved_maybe_in"].format(n=_exact(x["maybe_in"]), ids=_ids_said(x["maybe_from"], nw)))
        if x.get("swapped"):
            bits.append(bw["moved_swapped"][_kind(x["swapped"])].format(n=_exact(x["swapped"]),
                                                                        ids=_ids_said(x["with"], nw)))
            offer(m, x, x["with"])
        none_m = none_m or "" in [*(x["to"] if x["out"] else []), *(x.get("with") or [])]
        if x["dropped"]:
            bits.append(bw["moved_dropped"]["one" if x["dropped"] == 1 else "many"].format(n=_exact(x["dropped"])))
        if x["absent"] and not x["out"] and not x["dropped"] and not x.get("maybe_out"):
            bits.append(bw["moved_absent"])
        if x.get("outside"):
            counted = x["out"] or x.get("maybe_out") or x["in"] or x.get("maybe_in") or x["dropped"]
            bits.append(bw["moved_outside"]["more" if counted else "first"].format(n=_exact(x["outside"])))
        parts.append(bw["moved_head"].format(**head) + (": " + "; ".join(bits) if bits else ""))
    for m, x in sorted((c.get("sales") or {}).items()):
        if not (x["out"] or x["in"] or x.get("swapped") or x.get("maybe_out") or x.get("maybe_in")):
            continue
        if m not in touched:
            touched.append(m)
        bits = []
        if x["out"]:
            bits.append(bw["moved_sales_out"].format(n=_exact(x["out"]), ids=_ids_said(x["to"], ns)))
            offer(m, x, x["to"])
        if x.get("maybe_out"):
            bits.append(bw["moved_sales_maybe_out"].format(n=_exact(x["maybe_out"]),
                                                           ids=_ids_said(x["maybe_to"], ns)))
            spread = spread or OTHER in (x.get("maybe_to") or ())
        if x["in"]:
            bits.append(bw["moved_sales_in"][_kind(x["in"])].format(n=_exact(x["in"]), ids=_ids_said(x["from"], ns)))
        if x.get("maybe_in"):
            bits.append(bw["moved_sales_maybe_in"].format(n=_exact(x["maybe_in"]),
                                                          ids=_ids_said(x["maybe_from"], ns)))
        if x.get("swapped"):
            bits.append(bw["moved_sales_swapped"][_kind(x["swapped"])].format(n=_exact(x["swapped"]),
                                                                              ids=_ids_said(x["with"], ns)))
            offer(m, x, x["with"])
        none_s = none_s or "" in [*(x["to"] if x["out"] else []), *(x.get("with") or [])]
        if x.get("outside"):
            counted = x["out"] or x.get("maybe_out") or x["in"] or x.get("maybe_in")
            bits.append(bw["moved_outside"]["more" if counted else "first"].format(n=_exact(x["outside"])))
        parts.append(bw["moved_sales_head"].format(method=_safe(m, 60), now=_exact(x["now"]), then=_exact(x["then"]))
                     + ": " + "; ".join(bits))
    moved = {m: list(dict.fromkeys(ids)) for m, ids in moved.items()}
    every = {i for ids in moved.values() for i in ids}
    if spread or len(set(c.get("blank") or ()) | every) > METHODS_MAX:
        spread, moved = True, {}
    if not touched:
        return "; ".join([bw["moved_back"], bw["moved_limit"]]), [], {}, False
    sent, blanked = int(c.get("sent") or 0), int(c.get("blanked") or 0)
    tail = [bw["moved_sent"][_kind(sent)].format(n=_exact(sent), **uw),
            bw["moved_blanked"][_kind(blanked)].format(n=_exact(blanked), **uw)]
    for k in ("maybe_sent", "maybe_blanked"):
        if int(c.get(k) or 0):
            tail.append(bw[f"moved_{k}"].format(n=_exact(int(c[k])), **uw))
    if any(x.get("swapped") for x in (c.get("methods") or {}).values()):
        tail.append(bw["moved_swap_sent"])
    for k in ("sales_sent", "sales_blanked"):
        if int(c.get(k) or 0):
            tail.append(bw[f"moved_{k}"][_kind(int(c[k]))].format(n=_exact(int(c[k]))))
    for k in ("sales_maybe_sent", "sales_maybe_blanked"):
        if int(c.get(k) or 0):
            tail.append(bw[f"moved_{k}"].format(n=_exact(int(c[k]))))
    if by_class:
        tail.append(bw["moved_class_sent"])
    if none_m and not by_class:
        tail.append(bw["moved_none_sent"])
    if none_s:
        tail.append(bw["moved_sales_none_sent"])
    if spread:
        tail.append(bw["moved_spread"])
    elif (known := list(dict.fromkeys(known))) and not by_class:
        one = len(known) == 1
        tail.append(bw["moved_known"].format(ids=_ids_said(known), them="it" if one else "them",
                                             their="its" if one else "their"))
    if c.get("limited"):
        tail.append(bw["moved_unseen"])
    return "; ".join([*parts, *tail, bw["moved_limit"]]), touched, moved, spread


def blank_moves(b: dict, now: float | None = None) -> list[str]:
    from . import label_policy, p34, profile
    now = now or time.time()
    bid = b["id"]
    if not p34.blank_of(b) or not outcome_audit.profile_current(b):
        return []
    a = profile.audit(bid)
    if not isinstance(a, dict) or a.get("error") or not isinstance(a.get("methods"), dict):
        return []
    bw = label_policy.BLANK_WORDS
    with _lock(bid):
        b = db.business(bid) or b
        if b.get("status") == "archived":
            return []
        blank = p34.blank_of(b)
        row = label_policy.blank_basis(b)
        if not row:
            label_policy.stamp_basis(b, a)
            return []
        win = label_policy.sent_menus(b)
        c = outcome_audit.blank_changes(a, row["basis"], blank, row.get("roll"), window=win)
        if c is None:
            return []
        label_policy.roll_basis(b, outcome_audit.blank_roll(a, row["basis"], blank, row.get("roll"), window=win))
        told = row.get("told")
        if told is None and not c["change"]:
            return []
        why, touched, moved, spread = blank_said(c)
        few = None if spread or any(x["new"] for d in (c["methods"], c["sales"]) for x in d.values()) else \
            outcome_audit.blank_quiet(a, row["basis"], row.get("roll"), c, blank, win)
        was_quiet, settled = bool((told or {}).get("quiet")), False
        if few is not None and told is not None and not was_quiet and _relabel_asked(bid, told):
            settled = not told.get("stay") and _settle_relabel(b, told, blank, few, now)
            few = few if settled else None
        if told is not None and not settled:
            if not (was_quiet and few is None) and \
                    not outcome_audit.told_differs(a, row["basis"], blank, row.get("roll"), told, window=win, c=c):
                if told.get("again") is not None:
                    label_policy.mark_again(b, row.get("told_at"), None)
                return []
            hit = outcome_audit.told_seen(a, row["basis"], blank, row.get("roll"), told, window=win, c=c)
            if hit is not None:
                if told.get("again") != hit.get("at"):
                    label_policy.mark_again(b, row.get("told_at"), hit.get("at"))
                    events.emit("supervisor", bw["event_again"].format(date=_when(hit.get("at") or 0)),
                                business_id=bid)
                return []
        said = outcome_audit.blank_sig(c)
        said_all = said if win is None else \
            outcome_audit.blank_sig(outcome_audit.blank_changes(a, row["basis"], blank, row.get("roll"), window=None))
        seen = [] if settled else (told.get("seen") or []) if was_quiet else \
            label_policy.seen_of(told, row.get("told_at"))
        shut = [*((told or {}).get("shut") or []), *(label_policy.seen_of(told, row.get("told_at")) if settled else [])]
        kept = {"shut": shut[-label_policy.SEEN_MAX:]} if shut else {}
        if few is not None:
            label_policy.mark_told(b, now, said, words={"quiet": True, **kept}, said_all=said_all, seen=seen)
            events.emit("supervisor", bw["event_quiet"].format(n=_exact(few[0]), base=_exact(few[1]),
                                                               moved=_clip(why, QUIET_WHY_MAX)), business_id=bid)
            events.state(bid, "data")
            return []
        rs = _blank_rows(bid, set(touched or blank))
        words = {"why": why, "moved": moved, "named": _named(rs, moved), "fids": [r["finding_id"] for r in rs],
                 **({"spread": True} if spread else {}), **kept}
        if (told or {}).get("stay") or outcome_audit.told_seen(a, row["basis"], blank, row.get("roll"), {"seen": shut},
                                                               window=win, c=c) is not None:
            words["stay"] = True
        label_policy.mark_told(b, now, said, words=words, said_all=said_all, seen=seen)
    tid = held = None
    if rs:
        try:
            tid, held = _reask_blank(b, rs, moved, why, now, spread=spread)
        except Exception as e:
            events.emit("error", f"the re-review of the methods left blank could not ask: {type(e).__name__}: {e}"
                        [:600], business_id=bid)
    if held and not tid:
        with _lock(bid):
            label_policy.mark_told(b, now, said, held=held, words=words, said_all=said_all, seen=seen)
    ask = bw["moved_ask"].format(tid=tid) if tid else bw["moved_ask_held"].format(tid=held) if held else \
        bw["moved_ask_tab"].format(title=bw["title"])
    text = bw["moved_notice"].format(name=b.get("name") or bid, moved=why, ask=ask)
    try:
        db.notify(bid, "warn", text, task_id=tid or held)
    except Exception as e:
        events.emit("error", f"could not notify the member of a relabel of a method left blank: {e}", business_id=bid)
    events.emit("supervisor", bw["event_moved"].format(moved=why)[:1000], business_id=bid)
    events.state(bid, "data")
    return [why]


def _stamp_where(b: dict) -> None:
    from . import profile
    rs = [r for r in rows(b["id"], "answered") if (r["finding"] or {}).get("code") in ("method_failed",
                                                                                         "own_contradicted")
          and r["finding"].get("scope")]
    if not rs or not outcome_audit.profile_current(b):
        return
    a = profile.audit(b["id"])
    for r in rs:
        w = outcome_audit.where_now(a, r["finding"]["scope"], r["finding"].get("where"))
        if w is not None and w != r["finding"].get("where"):
            _set(r["id"], finding={**r["finding"], "where": w})


def _pass(b: dict) -> None:
    try:
        _stamp_where(db.business(b["id"]) or b)
        blank_moves(db.business(b["id"]) or b)
        pending_rereviews(db.business(b["id"]) or b)
        offer(db.business(b["id"]) or b)
    except Exception as e:
        events.emit("error", f"the outcome question could not be offered: {type(e).__name__}: {e}"[:600],
                    business_id=b.get("id"))


def back_due(b: dict, now: float | None = None, fs_now: Any = None) -> dict[str, dict]:
    now = now or time.time()
    fs = serious_now(b) if fs_now is None else fs_now
    if not fs:
        return {}
    bid = b["id"]
    asked = {r["finding_id"] for r in rows(bid, "asked")}
    held = _held(bid)
    out: dict[str, dict] = {}
    for f in fs:
        if f["id"] in asked:
            continue
        last = _row(db.q1("SELECT * FROM outcome_choices WHERE business_id=? AND finding_id=? AND status='answered' "
                          "ORDER BY id DESC LIMIT 1", (bid, f["id"])))
        v = _last_void(bid, f["id"], last)
        if not v:
            continue
        at = float(v.get("updated_at") or 0)
        due = _due(b, f, now)[0]
        later = not due and now - at < QUIET_S and _due(b, f, at + QUIET_S + 1)[0]
        if due or later:
            win = bool(due) and now - at < VOID_BACK_S and tick_asks()
            out[f["id"]] = {"tid": v.get("task_id"), "at": at, "due": due, "held": held,
                            "soon": win and not held, "held_soon": win and bool(held),
                            "later": later, "from": at + QUIET_S}
    return out


ANCHORED = "outcome_window_anchored"
APP_FIX = "the app (correcting how it stored your answer)"
_anchor_pass = False


def anchor_answers(now: float | None = None) -> list[str]:
    global _anchor_pass
    if _anchor_pass or not enabled():
        return []
    now = now or time.time()
    out = []
    for b in db.businesses():
        try:
            line = _anchor_answer(b, now)
        except Exception as e:
            events.emit("error", f"a stored “fit only from menu X on” answer could not be looked at: "
                                 f"{type(e).__name__}: {e}"[:600], business_id=b["id"])
            continue
        if line:
            out.append(line)
    _anchor_pass = True
    return out


def _anchor_answer(b: dict, now: float) -> str | None:
    from . import fit_window, p34
    bid = b["id"]
    meta = b.get("meta") if isinstance(b.get("meta"), dict) else {}
    win = fit_window.of(b)
    if meta.get(ANCHORED) or set(win) != {"menus"}:
        return None
    with _lock(bid):
        b = db.business(bid) or b
        win = fit_window.of(b)
        if set(win) != {"menus"}:
            return None
        rs = sorted((r for r in rows(bid, "answered") if (r.get("result") or {}).get("action") == "window"),
                    key=lambda r: (float(r.get("answered_at") or 0), r["id"]), reverse=True)
        r = rs[0] if rs else None
        ap = ((r or {}).get("result") or {}).get("applied") or {}
        if not r or p34.norm_window(ap.get("window")) != win:
            return None
        opt = next((o for o in r.get("options") or [] if o.get("action") == "window"), None)
        menu = str(((opt or {}).get("arg") or {}).get("menu") or "")
        if not menu:
            return None
        how, _st = fit_window.placed(b, menu)
        if how == "uncounted":
            return None
        new, errs = fit_window.anchored(b, {"from": menu})
        if errs or "from" not in new:
            db.merge_meta(bid, **{ANCHORED: {"at": now, "skipped": (errs or ["not placed"])[0][:300]}})
            events.emit("supervisor", WORDS["event_anchor_skipped"].format(
                tid=r.get("task_id"), menu=menu, n=_exact(win["menus"]), why=(errs or ["?"])[0])[:1000],
                business_id=bid)
            return None
        fit_window.store(b, new, APP_FIX, notify=False)
        did = WORDS["did_window"].format(n=_exact(new["kept"]), menu=menu)
        for x in rows(bid, "answered"):
            xr = x.get("result") or {}
            xa = xr.get("applied") or {}
            if p34.norm_window(xa.get("window")) == win:
                own = x.get("task_id") == r.get("task_id") and xr.get("action") == "window"
                _set(x["id"], result={**xr, **({"did": did} if own else {}), "applied": {**xa, "window": new},
                                      "anchored": {"at": now, "was": win}})
        db.merge_meta(bid, **{ANCHORED: {"at": now, "menu": menu, "was": win, "now": new,
                                         "task": r.get("task_id")}})
    lost = WORDS["anchored_lost"].format(n=_exact(win["menus"]), now=_exact(new["kept"]), menu=menu) \
        if new["kept"] > win["menus"] else ""
    text = WORDS["anchored_notice"].format(name=b.get("name") or bid, menu=menu, tid=r.get("task_id"),
                                           n=_exact(win["menus"]), lost=lost, now=_exact(new["kept"]))
    try:
        db.notify(bid, "info", text)
    except Exception as e:
        events.emit("error", f"could not tell the member of the corrected fit data amount: {e}"[:400], business_id=bid)
    events.emit("supervisor", text[:1000], business_id=bid)
    events.state(bid, "data")
    return text


def tick_asks() -> bool:
    from . import ops
    return os.environ.get("HCB_LABELS", "on") != "off" and enabled() and ops.work_allowed()


_VOID_SEEN: dict[str, float] = {}


def void_back(now: float | None = None) -> list[str]:
    if not enabled():
        return []
    now = now or time.time()
    out = []
    for r in db.q("SELECT DISTINCT business_id FROM outcome_choices WHERE status='void' AND updated_at>=?",
                  (now - VOID_BACK_S,)):
        bid = r["business_id"]
        if now - _VOID_SEEN.get(bid, 0.0) < VOID_CHECK_S:
            continue
        _VOID_SEEN[bid] = now
        b = db.business(bid)
        if not b or b.get("status") == "archived" or _held(bid):
            continue
        try:
            if not any(x["due"] for x in back_due(b, now).values()):
                continue
        except Exception as e:
            events.emit("error", f"a withdrawn outcome question could not be looked at again: {type(e).__name__}: "
                                 f"{e}"[:600], business_id=bid)
            continue
        threading.Thread(target=_offer_back, args=(b, now), daemon=True, name=f"outcome-choice-{bid}").start()
        out.append(bid)
    return out


def _offer_back(b: dict, now: float) -> None:
    try:
        offer(db.business(b["id"]) or b, now=now)
    except Exception as e:
        events.emit("error", f"the outcome question could not be offered: {type(e).__name__}: {e}"[:600],
                    business_id=b.get("id"))


def after_pass(b: dict) -> bool:
    """outcome_audit.after_pass: the serious findings put to the member — off the profile's thread (`outcome-choice-<bid>`: the counts read the tables once)."""
    if not enabled() or not b or not b.get("id"):
        return False
    threading.Thread(target=_pass, args=(b,), daemon=True, name=f"outcome-choice-{b['id']}").start()
    return True


def _cap(s: str) -> str:
    return s[:1].upper() + s[1:]


def _finding_label(f: dict, *, asked: bool = True) -> str:
    if f.get("code") == "review":
        return f"{WORDS_UI['finding_review']}: {_clip(f.get('text'), 160)}"
    u = unjudged_line(f) if asked else ""
    dec = WORDS["finding_declares_rule" if (f.get("declares") or [""])[0] == "rule" else "finding_declares"]
    return _clip(outcome_audit.plain(f) or f.get("id"), 160) + \
        (f" — {dec}" if f.get("declares") else "") + \
        (f" — {u}{_tail(f)}" if u else "")


def asked_findings(bid: str) -> list[dict]:
    rs = [_row(r) for r in db.q("SELECT * FROM outcome_choices WHERE business_id=? AND status='asked' ORDER BY id",
                                (bid,))]
    st = _task_status(r["task_id"] for r in rs)
    return [{**r["finding"], "task_id": r["task_id"]} for r in rs
            if st.get(int(r["task_id"] or 0)) in ("open", "answered") and isinstance(r["finding"], dict)
            and r["finding"].get("id")]


def card(b: dict, now: float | None = None, vals: dict | None = None) -> dict | None:
    from . import audit_watch, labels
    now = now or time.time()
    bid = b["id"]
    rs = [_row(r) for r in db.q("SELECT * FROM outcome_choices WHERE business_id=? ORDER BY id DESC LIMIT 60",
                                (bid,))]
    if not rs:
        return None
    asked = [r for r in rs if r["status"] == "asked"]
    st = _task_status(r["task_id"] for r in asked)
    st_all = _task_status(r["task_id"] for r in rs if r["status"] == "void")
    asked = [r for r in asked if st.get(int(r["task_id"] or 0)) in ("open", "answered")]
    opened = None
    if asked:
        tid = asked[0]["task_id"]
        held = st.get(int(tid or 0)) == "answered"
        opened = {"task_id": tid, "link": f"#/b/{bid}/tasks?q={tid}",
                  "label": WORDS_UI["held" if held else "open"].format(tid=tid), "held": held,
                  "tip": WORDS_UI["open_tip"], "asked": WORDS_UI["asked"].format(ago=labels._ago(asked[0]["created_at"],
                                                                                                now) or "now"),
                  "findings": [_finding_label(r["finding"]) for r in reversed(asked)],
                  "recommended": next((WORDS_UI["recommended"].format(label=o["label"])
                                       for o in asked[0].get("options") or [] if o.get("recommended")), None)}
    vals = vals if vals is not None else audit_watch.measures(b)
    pts = audit_watch._points(bid)
    hist = []
    shown, voids = [], {}
    for r in rs:
        if r["status"] == "answered":
            shown.append(r)
        elif r["status"] == "void" and st_all.get(int(r["task_id"] or 0)) not in ("open", "answered"):
            if r["task_id"] in voids:
                voids[r["task_id"]].append(r)
            else:
                voids[r["task_id"]] = [r]
                shown.append(r)
    back = {}
    if voids:
        try:
            back = back_due(b, now)
        except Exception:
            back = {}
    for r in shown[:HISTORY_SHOWN]:
        if r["status"] == "void":
            grp = voids.get(r["task_id"]) or [r]
            new = (r["result"] or {}).get("replaced_by")
            ago = labels._ago(r["updated_at"], now) or "now"
            many = "_many" if len(grp) > 1 else ""
            bk = [back[x["finding_id"]] for x in grp if x["finding_id"] in back
                  and back[x["finding_id"]]["tid"] == r["task_id"]]
            if _void_by(r) == "rollback":
                answer, result, state = WORDS_UI["withdrawn_rollback"].format(tid=r["task_id"], ago=ago), \
                    WORDS_UI["rollback_result"], "rollback"
            elif (gw := _gone_why(b, [x["finding"] for x in reversed(grp)], grp)) is not None:
                answer, state = WORDS_UI["replaced_gone_why" if new else "withdrawn_why"].format(
                    tid=r["task_id"], new=new, ago=ago, why=gw), "replaced" if new else "withdrawn"
                result = WORDS_UI["withdrawn_result_review"]
            else:
                key = ("replaced_gone" if new else "withdrawn") + many
                answer, state = WORDS_UI[key].format(tid=r["task_id"], new=new, ago=ago), \
                    "replaced" if new else "withdrawn"
                result = WORDS_UI["withdrawn_result"]
            if bk:
                what = WORDS_UI["back_what"]["one" if len(grp) == 1 else "some"].format(n=_exact(len(bk)))
                if state == "withdrawn":
                    answer = WORDS_UI["withdrawn_back" + many].format(tid=r["task_id"], ago=ago)
                answer += WORDS_UI["back_tail"].format(what=what)
                held = next((x["held"] for x in bk if x["due"] and x.get("held")), None)
                soon = any(x.get("held_soon") for x in bk)
                result = WORDS_UI["back_held" if soon else "back_held_next"].format(tid=held) if held else \
                    WORDS_UI["back_due"] if any(x["soon"] for x in bk) else \
                    WORDS_UI["back_next"] if any(x["due"] for x in bk) else \
                    WORDS_UI["back_later"].format(date=_when(min(x["from"] for x in bk)))
                state = "back"
            hist.append({"id": r["id"], "task_id": r["task_id"], "status": state,
                         "finding": "; ".join(_finding_label(x["finding"], asked=False) for x in reversed(grp)),
                         "answer": answer, "result": result, "rereviews": [], "triggers": []})
            continue
        res = r["result"] or {}
        trig = [audit_watch._row_view(t, vals, now, pts) for t in
                db.q("SELECT * FROM audit_triggers WHERE business_id=? AND ref=? ORDER BY id DESC LIMIT 6",
                     (bid, f"choice:{r['id']}"))]
        hist.append({"id": r["id"], "task_id": r["task_id"], "finding": _finding_label(r["finding"], asked=False),
                     "answer": (WORDS_UI["dismissed"].format(
                         how=_cap(WORDS["dismissed_how"].get(res["dismissed"], res["dismissed"])),
                         who=r["answered_by"] or caller.MEMBER, ago=labels._ago(r["answered_at"], now) or "now")
                         if res.get("dismissed") else
                         WORDS_UI["answered"].format(answer=res.get("label") or r["answer"],
                                                     who=r["answered_by"] or caller.MEMBER,
                                                     ago=labels._ago(r["answered_at"], now) or "now")),
                     "result": WORDS_UI["result"].format(did=res.get("did") or "—"),
                     "rereviews": [x.get("line") for x in reversed(res.get("rereviews") or []) if x.get("line")],
                     "triggers": [{k: t.get(k) for k in ("id", "status", "line", "set_label", "projected_label",
                                                         "backstop_label", "state_label")} for t in trig]})
    return {"head": WORDS_UI["head"], "text": WORDS_UI["text"], "open": opened, "history": hist,
            "by_finding": {**_by_finding(rs, st, now), **_back_labels(back)},
            "words": {k: WORDS_UI[k] for k in ("rereviews", "triggers", "none")}}


def _when(ts: float) -> str:
    return time.strftime("%Y-%m-%d %H:%M UTC", time.gmtime(float(ts)))


def _back_labels(back: dict[str, dict]) -> dict[str, str]:
    """{finding id: the line beside it} for a finding withdrawn and found again (`back_due`) — never no word beside a serious finding while its question comes back."""
    return {fid: (WORDS_UI["finding_back_held" if x.get("held_soon") else "finding_back_held_next"].format(
                      tid=x["tid"], held=x["held"]) if x["due"] and x.get("held")
                  else WORDS_UI["finding_back_due"].format(tid=x["tid"]) if x["soon"] else
                  WORDS_UI["finding_back_next"].format(tid=x["tid"]) if x["due"] else
                  WORDS_UI["finding_back_later"].format(tid=x["tid"], date=_when(x["from"])))
            for fid, x in back.items()}


def _by_finding(rs: list[dict], st: dict[int, str], now: float) -> dict[str, str]:
    from . import labels
    out: dict[str, str] = {}
    for r in rs:
        fid = r["finding_id"]
        if fid in out:
            continue
        q = st.get(int(r["task_id"] or 0)) if r["status"] == "asked" else None
        if q in ("open", "answered"):
            out[fid] = WORDS_UI["finding_held" if q == "answered" else "finding_open"].format(tid=r["task_id"])
        elif r["status"] == "answered":
            ago = labels._ago(r["answered_at"], now) or "now"
            how = (r["result"] or {}).get("dismissed")
            out[fid] = (WORDS_UI["finding_dismissed"].format(how=WORDS["dismissed_how"].get(how, how), ago=ago) if how
                        else WORDS_UI["finding_answered"].format(ago=ago, head=WORDS_UI["head"]))
    return out
