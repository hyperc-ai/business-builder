from __future__ import annotations

import contextlib
import datetime as dt
import hashlib
import itertools
import json
import math
import os
import pathlib
import re
import threading
import time
from typing import Any

from fastapi import APIRouter, Body, HTTPException, Request
from fastapi.responses import JSONResponse

from . import db, events

router = APIRouter()

SOURCE = "portfolio_review"
MODES = ("off", "check", "gate")
DEFAULTS = {"portfolio_review": "gate", "portfolio_review_effort": "xhigh", "portfolio_review_model": "",
            "portfolio_review_daily_credits": 1.0}
ENV = "HCB_PORTFOLIO_REVIEW"
EFFORTS = ("low", "medium", "high", "xhigh", "max")
DAILY_RANGE = (0.0, 20.0)
VERDICTS = ("ok", "concerns", "critical")
STRICT = {"ok": 0, "concerns": 1, "critical": 2}
FENCE = "hcb-portfolio-review"
P1_SLACK = 0.10
P1_CRITICAL = 0.5
P6_MIN_ROWS = 30
P6_CONCERN_Q = 0.95
P6_CONCERN_SHARE = 0.10
P6_TAIL_Q = 0.99
P6_BUCKETS = 10
P6_BUCKET_ROWS = 30
P6_SAMPLE_MAX = 200_000
P6_SCAN_ROWS = 10_000_000
P6_BATCH = 65_536
P6_ROWS_SHOWN = 20
P6_EXAMPLES = 5
P6_CACHE = 8
LINES_SHOWN = 60
HISTORY_PORTFOLIOS = 10
REPEAT_PORTFOLIOS = 20
DEADLINE_MAX_S = 600
EXECUTE_RESERVE_S = 900
MODEL_MIN_S = 180
MAX_OUTPUT_TOKENS = 32_000
DOSSIER_MAX = 60_000
DESCRIPTION_MAX = 4_000
REPORT_MAX = 30_000
REVIEWS_DIR = "research/reviews"
BOOT = time.time()
SYNC = False
WEEK_S = 7 * 86400
MONTH_S = 30 * 86400
WEEKLY_FOR_S = 28 * 86400
GATE_REVIEW_S = 600
SWEEP_S = 5
MAX_RESUMES = 2
OVERDUE_GRACE_S = 120
ADOPT_AFTER_S = 60
WAIT_RETRY_S = 120
WAIT_RETRY_MAX_S = 1800
MODEL_TRIES = 3
MODEL_RETRY_PAUSE_S = 5
MODEL_TRY_MIN_S = 60
LLM_SLACK_S = 20
STALL_AFTER_S = 60
LATE_MARK_S = 3600
LOOP_FIXES = 3
KEEP_ROWS = 60
FINDINGS_SHOWN = 8
MEMBER_STOP = "stopped by the member"
EXECUTE_FINDINGS = 5
EXECUTE_WORDS_MAX = 1500
FIX_COMMENTARY_MAX = 3000
FIX_FINDINGS = 12
FIRST_MENU_RULES = (0, 1, 2, 4)
PARTS = ("labelling", "facts", "desc", "model", "cc", "instrument", "costs", "competition", "change", "rework_at")
RESTARTS = ("first", "again", "change")
GATE_STATES = ("reviewing", "held")
RELEASED = ("released", "released_unreviewed", "released_by_member")

WORDS = {
    "verdict": {"ok": "OK", "concerns": "concerns", "critical": "critical", "not_reviewed": "not reviewed"},
    "would": {"held": "the gate would have HELD it", "released": "the gate would have released it"},
    "event": "Portfolio review (shadow) of Menu #{seq}: {verdict} — the app's floor {floor}{model}; {would}. "
             "Nothing was held (check mode).",
    "event_model": ", the model {v}",
    "no_time": "no time left for the model: {left} before the menu's expiry less Execute's reserve",
    "daily": "the daily review credits for this business are used ({spent} of {cap})",
    "no_block": "the model's answer had no ```hcb-portfolio-review``` block",
    "bad_json": "the model's review block is not valid JSON: {err}",
    "bad_verdict": "the model's verdict {v!r} is none of ok, concerns, critical",
    "unsupported": "the model cited no failing check or verified quantity conflict for this fit — counted as concerns",
    "interrupted": "the app restarted while the review ran",
    "settings_agent": "Only the member switches the portfolio review on or raises its credits: {who} may only switch "
                      "it off or lower the credits.",
    "mode_unknown": "portfolio_review: off, check or gate",
    "modes": {"off": "Off", "check": "Check only — nothing held",
              "gate": "Hold the first portfolio and after any significant change; then a check once a week, later "
                      "once a month"},
    "settings_gate_agent": "The portfolio review holds portfolios (gate): only the member lowers it or changes its "
                           "credits — {who} may change neither.",
    "event_gate": "Portfolio review #{rid} of Menu #{seq} before Execute ({why}): {verdict} — the app's floor "
                  "{floor}{model}; {did}.",
    "gate_did": {"held": "the gate HOLDS it — nothing is bought until the robot's fix or the member's Release anyway",
                 "released": "the gate releases it to Execute",
                 "ended": "its hold had already ended ({action}) before the answer — nothing is held",
                 "late_critical": "the review had already ended without the model ({why}) — no robot pays it: a "
                                  "proposal of it is marked; with none yet and its menu still open (gate mode) the "
                                  "gate takes it back and holds it as any critical verdict",
                 "late": "the review had already ended without the model ({why}) — nothing changes for the "
                         "portfolio; one released unreviewed records this answer as its review (the cadence counts "
                         "it)"},
    "report_gate": {"held": "the gate HOLDS it: nothing is bought; the robot is asked to fix it, and the member may "
                            "release it (Release anyway).",
                    "released": "the gate releases it to Execute.",
                    "ended": "its hold had already ended ({action}) before this answer: nothing is held.",
                    "late_critical": "this answer came after the review had ended without the model ({why}): no "
                                     "robot pays the portfolio — a proposal of it is marked critical (the member "
                                     "places it); with none yet and its menu still open, in gate mode, the gate takes "
                                     "it back and holds it as any critical verdict (the hold says what follows).",
                    "late": "this answer came after the review had ended without the model ({why}): nothing "
                            "changes for the portfolio; one released unreviewed records it as its review (the "
                            "cadence counts it)."},
    "due": {"first": "the business's first portfolio under the review's gate",
            "first_again": "no portfolio of this business has passed the review yet",
            "again": "the last review did not pass",
            "unfinished": "the review of this menu's earlier portfolio did not finish",
            "change": "a significant change since the last passing review — {parts}",
            "weekly": "the weekly check",
            "monthly": "the monthly check"},
    "parts": {"labelling": "the labels' code or methods", "facts": "the columns P34 is sent / the outcome policy",
              "desc": "the description P34 reads", "model": "the P34 model", "cc": "a looser confidence",
              "instrument": "the instrument's terms", "costs": "the cost structure",
              "competition": "the competition rule", "change": "a business change", "rework_at": "a Rework"},
    "part_unknown": "{part} (not known for this fit)",
    "not_due": "Portfolio review: not due — next check {date} ({cadence}), or at any significant change",
    "cadence": {"first": "The business's first portfolio is reviewed before it is offered (held if critical).",
                "first_again": "No portfolio of this business has passed the review yet: the next one is reviewed "
                               "before it is offered (held if critical).",
                "again":"The last review did not pass: the next portfolio is reviewed before it is offered.",
                "weekly": "Reviewed once a week (the last {last}); the next check {next}, or at any significant "
                          "change.",
                "monthly": "Reviewed once a month (the last {last}); the next check {next}, or at any significant "
                           "change."},
    "start_event": "Portfolio review #{rid} of Menu #{seq} before Execute — {why}: Execute waits for its verdict",
    "to_fit": "P34's result waits at P34 fit for the portfolio review's verdict",
    "reviewing": "the portfolio review checks P34's portfolio for Menu #{seq} before Execute",
    "held_reason": "held: the portfolio review found Menu #{seq}'s portfolio critical — {summary}",
    "notify_held": ("“{name}”: P34's portfolio for Menu #{seq} ({n} lines, capital {capital}) is held — the portfolio "
                    "review found a critical problem: {summary}. Nothing will be bought. The robot was asked to fix "
                    "it; you can still release it on the Portfolios tab (Release anyway)."),
    "notify_held_run_off": ("“{name}”: P34's portfolio for Menu #{seq} ({n} lines, capital {capital}) is held — the "
                            "portfolio review found a critical problem: {summary}. Nothing will be bought. RUN is off: "
                            "the robot is asked to fix it once RUN is on; you can still release it on the Portfolios "
                            "tab (Release anyway)."),
    "notify_held_member": ("“{name}”: P34's portfolio for Menu #{seq} ({n} lines, capital {capital}) is held — the "
                           "portfolio review found a critical problem: {summary}. Nothing will be bought. The business "
                           "waits for you: the robot's fix waits until you resume it (answer its open question, or "
                           "Resume); you can still release it on the Portfolios tab (Release anyway)."),
    "notify_held_run_off_member": ("“{name}”: P34's portfolio for Menu #{seq} ({n} lines, capital {capital}) is held "
                                   "— the portfolio review found a critical problem: {summary}. Nothing will be "
                                   "bought. RUN is off and the business waits for you: the robot is asked to fix it "
                                   "once RUN is on and you resume it (answer its open question, or Resume); you can "
                                   "still release it on the Portfolios tab (Release anyway)."),
    "notify_held_loop": ("“{name}”: P34's portfolio for Menu #{seq} ({n} lines, capital {capital}) is held — the "
                         "portfolio review found the same critical problem as after the robot's last fix: {summary}. "
                         "Nothing will be bought. It waits for you (the question); you can still release it on the "
                         "Portfolios tab (Release anyway)."),
    "notify_held_fixes": ("“{name}”: P34's portfolio for Menu #{seq} ({n} lines, capital {capital}) is held — the "
                          "portfolio review found it critical again after {fixes} fixes by the robot: {summary}. "
                          "Nothing will be bought. It waits for you (the question); you can still release it on the "
                          "Portfolios tab (Release anyway)."),
    "released_event": "Portfolio review #{rid}: {verdict} — Menu #{seq}'s portfolio goes to Execute",
    "released_mode": "Portfolio review #{rid}: {verdict} — the portfolio review is switched to {mode} now, so nothing "
                     "new is held: Menu #{seq}'s portfolio goes to Execute",
    "waiting_reason": "the portfolio review waits for the review model ({why}) before Menu #{seq}'s portfolio goes to "
                      "Execute",
    "waiting_event": "Portfolio review #{rid} of Menu #{seq} waits for the review model: {why} — it runs as soon as the "
                     "model may be asked (until the menu expires); nothing is proposed or bought before its verdict, "
                     "and the member may release the portfolio meanwhile (Release anyway)",
    "card_waiting": "waiting for the review model: {why}",
    "robots_off": "the robots are switched off in Settings",
    "local_cap": "the daily agent budget set in Settings is used up",
    "no_credential": "there is no review model credential — set a key in Settings (log in with your P34 key, or a "
                     "DeepSeek key), release the portfolio anyway, or switch the portfolio review to Check",
    "review_off": "the portfolio review is switched off (HCB_PORTFOLIO_REVIEW): the app's checks alone",
    "review_lowered": "the portfolio review was switched to {mode} while it waited for the model: the app's checks "
                      "alone",
    "tries": " (the model was asked {n} times)",
    "gate_error": "the gate failed before its verdict ({err}): the portfolio went to Execute unreviewed",
    "stale_cut": "its portfolio was no longer the one to act on (its menu moved on or expired) before the review "
                 "could answer: not reviewed",
    "released_waiting": "the member released it while the review waited for the model ({why}): the app's checks alone",
    "capital_unknown": "not known",
    "ended_event": {"superseded": "Portfolio review #{rid}: Menu #{seq}'s portfolio is no longer the one to act on — "
                                  "{why}; the review's hold ends",
                    "expired": "Portfolio review #{rid}: menu #{seq} expired while the review held its portfolio"},
    "ended_why": {"stage": "the business left P34 fit", "menu": "its menu is no longer the open one",
                  "status": "its menu is {status} now", "fit": "another fit of its menu replaced it",
                  "gone": "the business or the fit is gone", "other": "a newer review holds the business"},
    "expired_held": "menu #{seq} expired while the portfolio review held its portfolio",
    "overdue": "the review ran past its time ({left} over): the app's checks alone",
    "cut": "the app restarted while the review ran ({n} times): the app's checks alone",
    "summary_floor": "the app's checks fail: {checks}",
    "floor_findings": {"P1": "P34's forecasts are above what the lines can earn at the exit's own ask (P1)",
                       "A1": "the history's labels are above the exit's own ask (A1)",
                       "A2": "the history has implausible sales (A2)",
                       "P3": "an order is smaller than the offered minimum (P3)",
                       "P6": "the portfolio has substantial exposure above the historical 99th percentile (P6)"},
    "p6": {
        "name": "outside what P34 learned from",
        "measures": {"ratio": "unit_price ÷ unit_cost", "price": "unit_price",
                     "profit": "forecast profit per unit against rows of similar cost"},
        "which": {"settled": "settled menus", "learned": "settled and unsettled menus"},
        "not_measured": "not measured — {why}",
        "no_request": "the history this fit learned from is not kept any more (its request was pruned, or sent "
                      "before the app kept its requests)",
        "no_columns": "the history this fit learned from has no {cols} column",
        "few": "{n} labelled rows in the {which} this fit learned from — at least {min} are needed",
        "unreadable": "the history this fit learned from could not be read ({err})",
        "no_lines": "no selected line has a unit_price or a unit_cost to compare",
        "not_remeasured": "not re-measured at release",
        "line": "{n99} of {lines} lines ({share}) and {dshare} of the forecast dollars are above the 99th percentile "
                "of the {rows} labelled rows in the {which} P34 learned from on at least one measure; {n95} lines "
                "are above the 95th.",
        "unsupported": "These values are unusual in the measured history. Check for a change in the market or "
                       "in how the data was collected. A percentile alone establishes neither a defect nor a bad trade.",
        "inside": "Every judged line is inside the range of the labelled rows P34 learned from (at or below their "
                  "95th percentile on every measure).",
        "ref": "{measure}: p95 {p95}, p99 {p99} ({n} rows) — {a95} lines above the p95, {a99} above the p99",
        "ref_profit": "{measure}: {k} cost bands ({n} rows; the p99 from {lo} to {hi}) — {a95} lines above their "
                      "band's p95, {a99} above its p99",
        "ref_none": "{measure}: not measured (fewer than {min} reference rows carry it)",
        "example": "{key}: unit_price {price} (p99 {p99}), unit_cost {cost}, unit_price ÷ unit_cost {ratio} (p99 "
                   "{r99}), forecast {unit} per unit (p99 {q99} for rows costing {lo}–{hi})",
        "examples": "Examples: {examples}.",
        "verdict": {"concern": "P6: a concern ({concern} of the lines or of the forecast dollars above the p95, at least)",
                    "ok": "P6 passes"},
        "report": "P6 ({name}): {text}",
    },
    "fix_title": "Portfolio review fix",
    "fix_head": ("PORTFOLIO REVIEW HOLD — Review #{rid} held Menu #{seq}. No purchase has been made. "
                 "Reproduce the measurements and correct verified defects in this business's code or data."),
    "fix_summary": "The review's summary: {summary}",
    "fix_findings": "Its findings (critical first):",
    "fix_finding": "- {id} [{severity}, {area}; checks {checks}] {evidence}{fix}{acceptance}",
    "fix_commentary": "The reviewer's instruction for you:",
    "fix_report": "The whole report: `{file}` — read it first.",
    "fix_report_api": "No report file was written for review #{rid}: the summary and findings above are all of it.",
    "fix_rules_head": "Rules:",
    "fix_rules": (
        "Do NOT propose, pay, place or build a cart for this portfolio (`hcb trade propose` is refused for it).",
        "Fix it in the business's own code and data — the collectors, the build scripts, research/LABELS.md, the "
        "menu tables — never the app.",
        "Rebuild the tables and run `hcb p34 validate`.",
        "Then step the menu back: `hcb menu reassemble --reason \"portfolio review #{rid}: <what you fixed>\"` — "
        "the stage goes back to First menu: rebuild data/current_menu.* from fresh data, `hcb p34 validate`, `hcb "
        "menu ready`; P34 fits the corrected menu, and its portfolio is reviewed again before it is offered.",
        "A finding that is the member's policy (the horizon, the write-off, the budget), or one you cannot fix: "
        "ask the member (`hcb ask \"…\" --context \"…\" --holds robot`), do NOT reassemble, and end with `hcb blocked "
        "--reason need_user --explain \"…\"` — the member's answer brings you back.",
        "Otherwise, once the menu is stepped back: `hcb done --summary \"…\"`."),
    "fix_queued": "Portfolio review #{rid}: the robot is asked to fix what held Menu #{seq}'s portfolio",
    "fix_waits": "Portfolio review #{rid}: the robot's fix waits for the business's robot to be free",
    "fix_waits_run": "Portfolio review #{rid}: RUN is off — the robot is asked to fix it once RUN is on",
    "fix_waits_run_member": "Portfolio review #{rid}: RUN is off and the business waits for you — the robot is asked "
                            "to fix it once RUN is on and you resume it (answer its open question, or Resume)",
    "fix_waits_member": "Portfolio review #{rid}: the business waits for you — the robot's fix waits until you resume "
                        "it (answer its open question, or Resume)",
    "fix_stalled": "the robot's fix for the portfolio review #{rid} ended without stepping Menu #{seq} back — it waits "
                   "for you: let the robot try again (the question — say what to change), or release the portfolio "
                   "on the Portfolios tab (Release anyway)",
    "fix_stalled_question": "the robot's fix for the portfolio review #{rid} ended without stepping Menu #{seq} back — "
                            "it waits for you: answer the robot's question or tell it what to change (it tries "
                            "again), or release the portfolio on the Portfolios tab (Release anyway)",
    "stall_title": "The robot's fix did not step the menu back — the portfolio review still holds the portfolio",
    "stall_body": ("The robot's fix for the portfolio review #{rid} ended without stepping Menu #{seq} back (`hcb menu "
                   "reassemble`): P34's portfolio stays held as critical and nothing will be bought — {summary}\n\n"
                   "Let the robot try again (say what to change, if anything), release this portfolio on the "
                   "Portfolios tab (Release anyway: you place it yourself, no robot pays it), Rework the business, or "
                   "pause."),
    "notify_stalled": ("“{name}”: the robot's fix for P34's portfolio of Menu #{seq} ended without a corrected menu — "
                       "the portfolio stays held and the business waits for you (the question; or Release anyway on "
                       "the Portfolios tab)."),
    "loop_title": "The portfolio review holds the portfolio again after the robot's fix",
    "loop_reason": "the portfolio review found the same critical problem again after the robot's fix — it waits for "
                   "you",
    "loop_reason_fixes": "the portfolio review found the portfolio critical again after {fixes} fixes by the robot — "
                         "it waits for you",
    "loop_body": ("The portfolio review #{rid} held P34's portfolio for Menu #{seq} as critical — the same problem "
                  "as review #{prev} before the robot's fix: {summary}\n\nThe robot is not asked again by itself. "
                  "Let the robot try again (say what to change, if anything), release this portfolio on the "
                  "Portfolios tab (Release anyway: you place it yourself, no robot pays it), Rework the business, or "
                  "pause."),
    "loop_body_fixes": ("The portfolio review #{rid} held P34's portfolio for Menu #{seq} as critical — critical "
                        "again after {fixes} fixes by the robot (reviews #{rows}): {summary}\n\nThe robot is not "
                        "asked again by itself. Let the robot try again (say what to change, if anything), release "
                        "this portfolio on the Portfolios tab (Release anyway: you place it yourself, no robot pays "
                        "it), Rework the business, or pause."),
    "loop_body_carried": ("The portfolio review #{rid} held P34's portfolio for Menu #{seq} as critical — the same "
                          "problem review #{prev} found after the robot's fix, when it waited for you and its menu "
                          "expired unanswered: {summary}\n\nThe robot is not asked again by itself. Let the robot try "
                          "again (say what to change, if anything), release this portfolio on the Portfolios tab "
                          "(Release anyway: you place it yourself, no robot pays it), Rework the business, or "
                          "pause."),
    "loop_options": ["Let the robot try again", "Pause"],
    "first_held_why": "the portfolio review held {held} of the last {n} first menus' portfolios as critical until they "
                      "expired",
    "first_held_title": "The portfolio review keeps holding the first menu's portfolio as critical",
    "first_held_body": ("{held} of the last {n} first menus expired while the portfolio review held their portfolio "
                        "as critical — the latest, review #{rid} of Menu #{seq}: {summary}\n\nThe review: {report}\n\n"
                        "Let the robot fix it (say what to change, if anything): the robot assembles the first menu "
                        "again, told what the review found, and its next portfolio is reviewed before it is offered — "
                        "held again for the same problem, the robot is asked to fix it. Or pause. A portfolio the "
                        "review holds can also be released on the Portfolios tab (Release anyway: you place it "
                        "yourself, no robot pays it)."),
    "first_held_options": ["Let the robot fix it", "Pause"],
    "first_held_fix": ("The member asks you to fix what the portfolio review #{rid} found critical in Menu #{seq}'s "
                       "portfolio (it held it until the menu expired) while you assemble the first menu again — its "
                       "next portfolio is reviewed before it is offered."),
    "continue": "the portfolio review holds this menu's portfolio — no new fit and no Execute: the review's verdict, "
                "the robot's fix or your Release anyway moves it on",
    "handing_on": "this menu's portfolio was released (by its review's verdict or your Release anyway): it is handed "
                  "on to Execute — no new fit",
    "advance_held": "the run ended at P34 fit, but the portfolio review holds Menu #{seq}'s portfolio: Execute waits"
                    "{summary}",
    "advance_unreleased": "the run ended at P34 fit, but the portfolio review #{rid} of Menu #{seq}'s portfolio was "
                          "never released ({what}): no Execute for it{summary}",
    "execute_unreleased": "no Execute run: the portfolio review #{rid} of Menu #{seq}'s portfolio was never released "
                          "({what})",
    "unreleased_what": {"critical": "it found it critical", "unjudged": "its verdict is not in"},
    "advance_never_handed": "the run ended at P34 fit, but the portfolio review #{rid} of Menu #{seq}'s portfolio "
                            "ended without handing it on ({what}): no Execute for it{summary}",
    "execute_never_handed": "no Execute run: the portfolio review #{rid} of Menu #{seq}'s portfolio ended without "
                            "handing it on ({what})",
    "never_handed_what": {"superseded": "its menu moved on before its verdict acted",
                          "expired": "its menu expired before its verdict acted",
                          "held": "it holds it as critical",
                          "reviewing": "its verdict has not acted yet"},
    "advance_ungated": "the run ended at P34 fit, but the portfolio review had not seen Menu #{seq}'s portfolio yet "
                       "(its hand-off was cut): it is reviewed before Execute{summary}",
    "no_refit": "the portfolio review holds Menu #{seq}'s portfolio: no new fit of it",
    "state_review": "the portfolio review holds this menu's portfolio at P34 fit (reviewing, or held as critical) or "
                    "found it critical and never released it — by design: its verdict, the robot's fix or the "
                    "member's Release anyway moves it on; never fix_stage or resume_robot for it",
    "state_review_ungated": "the portfolio review has not seen P34's portfolio at P34 fit yet (its hand-off was cut): "
                            "the state review's own fit check hands it to the review — never fix_stage or resume_robot "
                            "for it",
    "state_review_regated": "handed the selection to the portfolio review, as when a fit finishes",
    "state_review_never_handed": "the portfolio review of this menu's portfolio ended without handing it on (its menu "
                                 "moved on or expired before its verdict acted): it never goes to Execute or past it "
                                 "— the menu's expiry moves the business on; never fix_stage forward for it",
    "state_review_waits": "the portfolio review's gate waits for the member here on purpose (its question: the loop "
                          "guard's, or a robot fix that ended without stepping the menu back) — their answer, Resume "
                          "or Release anyway moves it on; never fix_status for it",
    "release_agent": "Only the member releases a portfolio the portfolio review held: {who} may not.",
    "release_superseded": "This portfolio is no longer held: its menu moved on (another fit, a step back, the stage).",
    "release_expired": "This portfolio's menu expired while it was held: there is nothing to release.",
    "release_reviewing": "The review is still running: its verdict comes within minutes.",
    "release_acting": "The review's verdict is in ({verdict}): it acts as soon as the robot's run ends — release the "
                      "portfolio then, if it holds it.",
    "release_passed": {"ok": "The portfolio review passed this portfolio: it is not held — it moves on to Execute when "
                             "the business can.",
                       "concerns": "The portfolio review found concerns, nothing critical: it is not held — it moves "
                                   "on to Execute when the business can.",
                       "not_reviewed": "The app's checks did not find this portfolio critical (the review model did "
                                       "not judge it): it is not held — it moves on to Execute when the business can.",
                       "lowered": "The portfolio review found this portfolio critical after you lowered the review "
                                  "from gate: it is not held — it moves on to Execute when the business can."},
    "release_passed_now": {"status": " Now the business is {status}.",
                           "instrument": " Now the robot waits for your decision about the business's instrument.",
                           "acting": " Now it waits for the robot's run or decision to end."},
    "release_not_held": {"released": "This portfolio's review released it to Execute already: there is nothing to "
                                     "release.",
                         "released_unreviewed": "This portfolio went to Execute already on the app's own checks (the "
                                                "review model had not judged it then): there is nothing to release.",
                         "released_by_member": "This portfolio was released already (Release anyway): it went to "
                                               "Execute.",
                         "held": "This review no longer holds the business's portfolio: there is nothing to release.",
                         "late": "The review model found this portfolio critical only after it went to Execute "
                                 "unreviewed, and it was not held again (something of it was proposed, the mode was "
                                 "lowered, or its menu ended or moved on): there is nothing to release — no robot pays "
                                 "it.",
                         "": "This review holds nothing: there is nothing to release."},
    "release_held_now": "This portfolio is held now: the review found it critical meanwhile — read the review, then "
                        "Release anyway if you still want it.",
    "release_judged_since": "The review model has judged this portfolio since: it is critical — read the review, then "
                            "Release anyway if you still want it.",
    "release_waiting_since": "This portfolio's review waits for the review model now: it is not held — read the card "
                             "again, then release it if you still want it.",
    "release_floor_critical": "The app's own checks now find this portfolio critical: it is held — read the review, "
                              "then Release anyway if you still want it.",
    "waiting_floor_critical": "the app's checks found it critical while the review waited for the model ({why}): "
                              "the app's checks alone",
    "fix_question_released": "(the member released the portfolio — Release anyway)",
    "release_paused": "The business is {status}: switch it on first, then release the portfolio.",
    "release_waits": "The business is {status}: release the portfolio once it runs again.",
    "release_instrument": "The robot is stopped until you decide about the business's instrument (its question): "
                          "answer it first, then release the portfolio.",
    "stale_page": "This page is older than the app: reload it, then change the portfolio review.",
    "release_words": "Released: Menu #{seq}'s portfolio goes to Execute — you place it yourself; no robot pays it.",
    "notify_released": ("“{name}”: P34's portfolio for Menu #{seq} was released by you against a critical review — "
                        "the member places it; no robot pays it."),
    "fix_stopped": "the member released the held portfolio (Release anyway)",
    "fix_move_released": "The member released this portfolio (Release anyway): it goes to Execute as it is and your "
                         "fix run is stopped — the menu stays as it is. End your run.",
    "released_by_event": "Portfolio review #{rid}: {who} released Menu #{seq}'s portfolio against a critical review "
                         "— the member places it; no robot pays it",
    "release_words_waiting": "Released: Menu #{seq}'s portfolio goes to Execute without the review model's verdict.",
    "notify_released_waiting": ("“{name}”: P34's portfolio for Menu #{seq} was released by you before the portfolio "
                                "review's model could judge it — it goes to Execute."),
    "released_by_waiting_event": "Portfolio review #{rid}: {who} released Menu #{seq}'s portfolio while the review "
                                 "waited for the model ({why})",
    "propose_reviewing": "The portfolio review is checking P34's portfolio (review #{rid}) before Execute: do not "
                         "propose it in this run — end now with `hcb done --summary \"…\"`. Its verdict starts "
                         "Execute's own run, which proposes it (or you are asked to fix it).",
    "propose_waits": "P34's result for Menu #{seq} is handed on when this run ends; the portfolio review may check it "
                     "before it is offered. Do not propose it in this run — end it with `hcb done --summary \"…\"`.",
    "propose_ungated": "P34's portfolio for Menu #{seq} has not been reviewed yet: the portfolio review checks it "
                       "before it is offered (its hand-off was cut — it is taken up when this run ends, or by the "
                       "state review). Do not propose it in this run — end it with `hcb done --summary \"…\"`.",
    "propose_held": "The portfolio review held this portfolio as critical (review #{rid}): never propose it — fix what "
                    "it found (the review's fix run), or the member releases it.",
    "propose_critical": "The portfolio review found this portfolio critical (review #{rid}) and it was never "
                        "released: never propose it.",
    "checklist_held": "Menu #{seq}'s portfolio is held by the portfolio review: no checklist item for it.",
    "checklist_critical": "Portfolio #{tid} was released by the member against a critical portfolio review: the "
                          "member places it — no checklist item for it from a robot.",
    "ready_member": " — released by you against a critical portfolio review: you place it yourself; no robot pays it",
    "pay_refusal": "the member released this portfolio against a critical portfolio review: the member pays it — "
                   "never pay, never commit",
    "pay_refused_why": "the portfolio review found it critical — you place and pay it yourself",
    "late_event": "Portfolio review #{rid}: the review model found Menu #{seq}'s portfolio critical after it was "
                  "released unreviewed — {summary}. Nothing of it is paid by a robot; the member places it if they "
                  "want it (the report: {file}).",
    "late_event_menu": "Portfolio review #{rid}: the review model found Menu #{seq}'s portfolio critical after it was "
                       "released unreviewed — {summary}. Its menu ended or moved on before anything of it was "
                       "proposed: nothing of it was proposed or bought, nothing is left to place (the report: {file}).",
    "late_event_held": "Portfolio review #{rid}: the review model found Menu #{seq}'s portfolio critical after it was "
                       "released unreviewed, before anything of it was proposed — {summary}. The gate takes it back "
                       "to hold it as any critical verdict (the report: {file}).",
    "held_again": "the portfolio review's model found the portfolio critical after it went to Execute unreviewed: "
                  "held again",
    "held_again_stopped": "the portfolio review's model found the portfolio critical after it went to Execute "
                          "unreviewed: held again, its Execute run stopped",
    "late_why": "{why} — the review model's {verdict} answer came after that",
    "late_event_ended": "Portfolio review #{rid}: the review model found Menu #{seq}'s portfolio critical after its "
                        "hold had ended ({action}) — {summary}. Nothing is held; it was never released (the report: "
                        "{file}).",
    "notify_late": ("“{name}”: the review model found Menu #{seq}'s portfolio critical after it was released "
                    "unreviewed — {summary}. Nothing of it is paid by a robot; you place it if you want it."),
    "notify_late_menu": ("“{name}”: the review model found Menu #{seq}'s portfolio critical after it was released "
                         "unreviewed — {summary}. Its menu ended or moved on before anything of it was proposed: "
                         "nothing of it was proposed or bought — nothing to place or release."),
    "pay_refusal_late": "the portfolio review's model found this portfolio critical after it was released unreviewed: "
                        "the member pays it — never pay, never commit",
    "checklist_late": "Portfolio #{tid} was found critical by the portfolio review's model after it was released "
                      "unreviewed: the member places it — no checklist item for it from a robot.",
    "ready_late": " — the portfolio review's model found it critical after it was released unreviewed: you place it "
                  "yourself; no robot pays it",
    "execute_late": ("The portfolio review (#{rid}) found this portfolio CRITICAL after it was released unreviewed: "
                     "{summary}\nPropose it as usual, but NEVER pay, commit or build a paid cart yourself — the member "
                     "places it."),
    "execute_concerns": "The portfolio review (#{rid}) found concerns: {summary}",
    "execute_concerns_tail": ("Say in the proposal's note that the review found concerns; the member reads them in "
                             "the review report."),
    "execute_member": ("The portfolio review (#{rid}) found this portfolio CRITICAL: {summary}\nThe member released it "
                       "against a critical review: propose it as usual, but NEVER pay, commit or build a paid cart "
                       "yourself — the member places it."),
    "execute_finding": "- {id} [{severity}, {area}] {evidence}{fix}",
    "card_release_why": {"reviewing": "the review is still running",
                         "acting": "the verdict is in ({verdict}) — it acts as soon as the robot's run ends",
                         "paused": "the business is {status} — switch it on first",
                         "waits": "the business is {status} — release it once it runs again",
                         "passed": "the business is {status} — it goes to Execute once it runs again",
                         "instrument": "the robot waits for your decision about its instrument — answer it first"},
    "empty_held": {"held": {"label": "P34's portfolio is held by the portfolio review",
                            "text": "The review found it critical: nothing is proposed or bought until a corrected "
                                    "menu's portfolio passes the review, or you release it (below)."},
                   "reviewing": {"label": "P34's portfolio is reviewed before Execute",
                                 "text": "Nothing is proposed or bought before the review's verdict (below)."},
                   "passed": {"label": "P34's portfolio is not held by the portfolio review",
                              "text": "The review's verdict is in (below): it moves on to Execute when the business "
                                      "can."},
                   "waiting": {"label": "P34's portfolio waits for the portfolio review",
                               "text": "Nothing is proposed or bought before the review's verdict, or until you "
                                       "release it (below)."}},
    "plaus_settled": " (settled menus only: {u} labelled rows of unsettled menus — sent, and left out by P34{until} — "
                     "are not counted)",
    "plaus_settled_rows": " (settled menus only: {r} rows of unsettled menus, none of them labelled — sent, and left "
                          "out by P34{until} — are not counted)",
    "plaus_pending": ("not judged yet: the labels P34 learns (the settled menus) are counted with the next history "
                      "profile, which splits settled and unsettled menus; until then A1–A3 raise nothing"),
    "plaus_failed": ("not judged: counting the labels P34 learns (the settled menus) failed in the last history "
                     "profile; A1–A3 raise nothing until a profile counts them"),
    "plaus_learned": " (every menu counted: P34 learns the unsettled ones as open outcomes; the oldest stays unsettled "
                     "{until})",
    "unsettled_fact": ("{menus} menus of the history are unsettled by their latest T (above −{h}; the app's count): "
                       "{deals} deals, {labelled} of them labelled — sent, and still unsettled{until}. {checks}"),
    "unsettled_fact_learned": ("{menus} menus of the history are unsettled by their latest T (above −{h}; the app's "
                               "count): {deals} deals, {labelled} of them labelled — P34 learns unsettled menus as "
                               "open outcomes, so every check counts them; the oldest stays unsettled {until}."),
    "unsettled_fact_pending": ("Which menus are unsettled (T above −{h}: P34 leaves them out until they are written "
                               "off) is counted again with the next history profile. {checks}"),
    "checks_settled": "The label checks (A1–A3) count the settled menus only; the audit's other facts count every "
                      "deal sent.",
    "checks_pending": "The label checks (A1–A3) wait for that split; the audit's other facts count every deal sent.",
    "checks_whole": "The audit's facts count every deal sent.",
    "fact_unsettled": "Unsettled menus",
}

db.register_schema("""
CREATE TABLE IF NOT EXISTS portfolio_reviews (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  business_id TEXT NOT NULL,
  menu_id TEXT,
  menu_seq INTEGER,
  fit_id TEXT,
  mode TEXT NOT NULL,
  status TEXT NOT NULL,
  verdict TEXT,
  floor TEXT,
  model_verdict TEXT,
  why TEXT NOT NULL DEFAULT '',
  checks TEXT NOT NULL DEFAULT '{}',
  answer TEXT NOT NULL DEFAULT '{}',
  report TEXT NOT NULL DEFAULT '',
  file TEXT NOT NULL DEFAULT '',
  model TEXT NOT NULL DEFAULT '',
  effort TEXT NOT NULL DEFAULT '',
  tokens_in INTEGER NOT NULL DEFAULT 0,
  tokens_cached INTEGER NOT NULL DEFAULT 0,
  tokens_out INTEGER NOT NULL DEFAULT 0,
  cost REAL NOT NULL DEFAULT 0,
  started_at REAL NOT NULL,
  ended_at REAL,
  deadline REAL,
  action TEXT NOT NULL DEFAULT '',
  would TEXT NOT NULL DEFAULT '',
  meta TEXT NOT NULL DEFAULT '{}'
);
CREATE INDEX IF NOT EXISTS portfolio_reviews_business ON portfolio_reviews(business_id, id);
CREATE UNIQUE INDEX IF NOT EXISTS portfolio_reviews_fit ON portfolio_reviews(fit_id) WHERE fit_id IS NOT NULL;


CREATE INDEX IF NOT EXISTS portfolio_reviews_acting ON portfolio_reviews(action, id) WHERE mode='gate';


CREATE INDEX IF NOT EXISTS portfolio_reviews_late ON portfolio_reviews(json_extract(meta, '$.late_at')) WHERE
  mode='gate' AND json_valid(meta) AND json_extract(meta, '$.late_verdict')='critical';
""")
from . import workflow_schema

if "portfolio_reviews" not in workflow_schema.BUSINESS_TABLES:
    workflow_schema.BUSINESS_TABLES = (*workflow_schema.BUSINESS_TABLES, "portfolio_reviews")

_lock = threading.Lock()
_active: set[str] = set()



def setting(k: str) -> Any:
    return db.get_setting(k, DEFAULTS[k])


def mode() -> str:
    m = str(setting("portfolio_review") or "off")
    return m if m in MODES else "off"


LOWERED_AT = "portfolio_review_lowered_at"

CRITICAL_AT = "'$.critical_at', COALESCE(CASE WHEN json_valid(meta) THEN json_extract(meta, '$.critical_at') END, ?)"


def _lowered(r: dict | None) -> bool:
    try:
        return bool(r) and r.get("verdict") == "critical" and mode() != "gate" and \
            float(_meta(r).get("critical_at") or 0) > float(db.get_setting(LOWERED_AT, 0) or 0)
    except Exception:
        return False


def enabled() -> bool:
    return os.environ.get(ENV, "on").strip().lower() not in ("off", "0", "no")



def after_handoff(b: dict, f: dict, m: dict | None) -> int | None:
    try:
        if not enabled() or mode() != "check" or not f or not f.get("id"):
            return None
        from . import p34
        if not p34.selection(f)["n_selected"]:
            return None
        return start(b, f, m, mode="check")
    except Exception as e:
        try:
            events.emit("error", f"the portfolio review could not start: {type(e).__name__}: {e}"[:400],
                        business_id=(b or {}).get("id"))
        except Exception:
            pass
        return None


def start(b: dict, f: dict, m: dict | None, *, mode: str = "check", wait: bool = False) -> int | None:
    bid = b["id"]
    _interrupted(bid)
    if db.q1("SELECT id FROM portfolio_reviews WHERE fit_id=?", (f["id"],)):
        return None
    with _lock:
        if bid in _active:
            return None
        _active.add(bid)
    try:
        now = time.time()
        rid = db.insert("portfolio_reviews", {
            "business_id": bid, "menu_id": (m or {}).get("id"), "menu_seq": _int((m or {}).get("seq")),
            "fit_id": f["id"], "mode": mode, "status": "running", "started_at": now,
            "deadline": deadline(m, now), "meta": db.jdump({"boot": BOOT})})
    except Exception:
        with _lock:
            _active.discard(bid)
        raise
    if wait or SYNC:
        _run(rid)
    else:
        threading.Thread(target=_run, args=(rid,), daemon=True, name=f"portfolio-review-{rid}").start()
    return rid


def deadline(m: dict | None, now: float) -> float:
    end = now + DEADLINE_MAX_S
    exp = _num((m or {}).get("expires_at"))
    if exp:
        end = min(end, exp - EXECUTE_RESERVE_S)
    return end


def _interrupted(bid: str) -> None:
    """A check review `running` from before this process started was cut by a restart: interrupted (check mode: nothing waited on it)."""
    for r in db.q("SELECT id, meta FROM portfolio_reviews WHERE business_id=? AND status='running' AND mode!='gate'",
                  (bid,)):
        if (db.jload(r["meta"], {}) or {}).get("boot") != BOOT:
            db.x("UPDATE portfolio_reviews SET status='interrupted', ended_at=?, why=? WHERE id=?",
                 (time.time(), WORDS["interrupted"], r["id"]))


def _run(rid: int) -> None:
    r = db.q1("SELECT * FROM portfolio_reviews WHERE id=?", (rid,))
    bid = r["business_id"]
    gated = r["mode"] == "gate"
    try:
        _review(r)
    except Exception as e:
        why = f"{type(e).__name__}: {e}"[:500]
        if gated:
            _finalize_floor(rid, "failed", why)
        else:
            db.x("UPDATE portfolio_reviews SET status='failed', ended_at=?, why=? WHERE id=?",
                 (time.time(), why, rid))
        events.emit("error", f"the portfolio review #{rid} failed: {type(e).__name__}: {e}"[:400], business_id=bid)
    finally:
        if not gated:
            with _lock:
                _active.discard(bid)
        if gated:
            _told(bid)
        else:
            try:
                events.state(bid, "portfolio_review")
            except Exception:
                pass


def _review(r: dict) -> None:
    from . import menus
    rid, bid = r["id"], r["business_id"]
    b = db.business(bid)
    f = db.q1("SELECT * FROM fits WHERE id=?", (r["fit_id"],))
    m = menus.get(r["menu_id"]) if r["menu_id"] else None
    if not b or not f:
        raise LookupError("the business or the fit is gone")
    automatic = _meta(r).get("kind") == "selection_checks"
    ck = _js(r.get("checks")) if automatic else checks(b, f, m)
    floor = ck["floor"]
    dossier = dossier_md(b, f, m, ck)
    model_v, answer, why, usage, report_md = None, {}, "", {}, ""
    model, effort, tries = "", "", 0
    gated = r["mode"] == "gate"
    left = (r["deadline"] or 0) - time.time()
    spent, cap = spent_today(bid), float(setting("portfolio_review_daily_credits") or 0)
    if automatic:
        why = "The app's selection checks found a critical issue between scheduled model reviews."
    elif left < MODEL_MIN_S and not gated:
        why = WORDS["no_time"].format(left=_dur(max(0.0, left)))
    elif (cap <= 0 or spent >= cap) and not gated:
        why = WORDS["daily"].format(spent=f"{spent:.2f}", cap=f"{cap:.2f}")
    elif gated:
        usage = {"in": 0, "cached": 0, "out": 0}
        got = _ask_gate(b, dossier, r, ck, usage)
        tries, out = got["tries"], got["out"]
        if out:
            model, effort, report_md = out["model"], out["effort"] or "", out["text"]
        model_v, answer, why = got["v"]
        if got["refused"] and model_v is None:
            words, e = got["refused"]
            why = _refusal_words(e)
            if floor != "critical":
                _wait_model(r, ck, floor, words, e)
                return
        if model_v is None and floor != "critical":
            cur = _get(rid)
            if not cur or cur["action"] in ("superseded", "expired"):
                if cur:
                    _finalize_idle(rid, WORDS["stale_cut"])
                return
        if tries > 1 and model_v is None:
            why += WORDS["tries"].format(n=tries)
    else:
        tries, usage = 1, {"in": 0, "cached": 0, "out": 0}
        try:
            out = _ask_model(b, dossier, timeout=max(60.0, left))
            model, effort, report_md = out["model"], out["effort"] or "", out["text"]
            for k in usage:
                usage[k] += int((out.get("usage") or {}).get(k) or 0)
            model_v, answer, why = validate(report_md, ck, dossier)
        except Exception as e:
            why = _refusal_words(e)
    final = stricter(floor, model_v) if model_v else floor
    would = "held" if final == "critical" else "released"
    cost = _cost_since(bid, r["started_at"]) if (model or gated) and not automatic else 0.0
    now = time.time()
    said = _gate_said(_get(rid), final) if gated else None
    rep = report(b, m, r, ck, final, floor, model_v, why, report_md, model, effort, usage, cost, now, said=said)
    path = _write(b, m, r, rep)
    cols = (final, floor, model_v, why, db.jdump(ck), db.jdump(answer), rep[:REPORT_MAX], path or "", model, effort,
            int(usage.get("in") or 0), int(usage.get("cached") or 0), int(usage.get("out") or 0), round(cost, 6), now,
            would)
    sets = ("status='done', verdict=?, floor=?, model_verdict=?, why=?, checks=?, answer=?, report=?, file=?, model=?, "
            "effort=?, tokens_in=?, tokens_cached=?, tokens_out=?, cost=?, ended_at=?, would=?")
    if gated:
        from . import codex_runner
        meta = _meta(db.q1("SELECT meta FROM portfolio_reviews WHERE id=?", (rid,)) or {})
        if final == "critical":
            meta["fingerprint"] = fingerprint(ck, answer, meta)
        meta["model_tries"] = tries
        with db._write_lock:
            won = codex_runner.claim(f"UPDATE portfolio_reviews SET {sets}, meta=json_set(?, {CRITICAL_AT}) WHERE id=? "
                                     "AND status='running'", (*cols, db.jdump(meta),
                                                              time.time() if final == "critical" else None, rid))
        if not won and model_v is not None:
            meta = _meta(db.q1("SELECT meta FROM portfolio_reviews WHERE id=?", (rid,)) or {})
            meta["model_tries"] = tries
            if final == "critical":
                meta["fingerprint"] = fingerprint(ck, answer, meta)
            with db._write_lock:
                won = codex_runner.claim(f"UPDATE portfolio_reviews SET {sets}, meta=json_set(?, {CRITICAL_AT}) WHERE "
                                         "id=? AND action='reviewing' AND model_verdict IS NULL" +
                                         ("" if final == "critical" else " AND verdict IS NOT 'critical'"),
                                         (*cols, db.jdump(meta), time.time() if final == "critical" else None,
                                          rid))
        now_said = _gate_said(_get(rid), final, late=not won)
        if now_said != said:
            said = now_said
            rep = report(b, m, r, ck, final, floor, model_v, why, report_md, model, effort, usage, cost, now,
                         said=said)
            path = _write(b, m, r, rep) or path
            if won:
                db.x("UPDATE portfolio_reviews SET report=?, file=? WHERE id=?", (rep[:REPORT_MAX], path or "", rid))
        if not won:
            if final == "critical":
                _late_critical(rid, b, answer, ck, path, rep,
                               used={"model": model, "effort": effort, "usage": usage, "cost": cost})
            elif model_v is not None:
                _late_pass(rid, sets, [*cols[:6], rep[:REPORT_MAX], path or "", *cols[8:]])
            return
    else:
        db.x(f"UPDATE portfolio_reviews SET {sets}, action='released' WHERE id=?", (*cols, rid))
    seq = r["menu_seq"] if r["menu_seq"] is not None else "?"
    said_model = (WORDS["event_model"].format(v=WORDS["verdict"][model_v]) if model_v else
                  f" (not reviewed by the model: {why})" if why else "")
    if gated:
        text = WORDS["event_gate"].format(rid=rid, seq=seq, why=_meta(r).get("due_words") or "due",
                                          verdict=WORDS["verdict"][final], floor=WORDS["verdict"][floor],
                                          model=said_model, did=_gate_words("gate_did", said))
    else:
        text = WORDS["event"].format(seq=seq, verdict=WORDS["verdict"][final], floor=WORDS["verdict"][floor],
                                     model=said_model, would=WORDS["would"][would])
    events.emit("supervisor", text, business_id=bid,
                data={"portfolio_review": rid, "verdict": final, "floor": floor, "model": model_v, "would": would,
                      "file": path, "mode": r["mode"]})


def _try_timeout(r: dict) -> float:
    return (float(r.get("deadline") or 0) + OVERDUE_GRACE_S - LLM_SLACK_S - time.time()) / 2


def _ask_gate(b: dict, dossier: str, r: dict, ck: dict, usage: dict) -> dict:
    """A gate review's model tries — OVERLAPPING, NEVER DISCARDED (H2: MODEL_TRIES in all)."""
    import queue
    import threading as threads
    rid, bid = r["id"], r["business_id"]
    end = float(r.get("deadline") or 0) + OVERDUE_GRACE_S - LLM_SLACK_S
    q: queue.Queue = queue.Queue()
    got: dict = {"out": None, "v": (None, {}, ""), "tries": 0, "refused": None}
    live, nxt, stop = 0, 0.0, False
    hard = 0.0
    halts: list = []

    def call(n: int, timeout: float, halt: Any) -> None:
        box: dict = {"n": n}
        try:
            box["out"] = _ask_model(b, dossier, timeout=timeout, stop=halt.is_set)
        except BaseException as e:
            box["err"] = e
        q.put(box)

    def take(box: dict) -> None:
        out = box.get("out") or {}
        for k in usage:
            usage[k] += int((out.get("usage") or {}).get(k) or 0)

    def done() -> dict:
        for h in halts:
            h.set()
        return got

    while True:
        now = time.time()
        more = not stop and got["refused"] is None and \
            (not got["tries"] or (got["tries"] < MODEL_TRIES and end - now >= MODEL_TRY_MIN_S))
        if more and now >= nxt:
            cur = _get(rid) if got["tries"] else None
            if got["tries"] and (not cur or cur["action"] != "reviewing"):
                stop = more = False
            else:
                got["tries"] += 1
                halts.append(threads.Event())
                tmo = max(float(MODEL_TRY_MIN_S), end - now)
                hard = max(hard, now + 2 * tmo + float(SWEEP_S))
                threads.Thread(target=call, args=(got["tries"], tmo, halts[-1]),
                               daemon=True, name=f"portfolio-review-{rid}-try{got['tries']}").start()
                live += 1
                nxt = now + max(0.0, _try_timeout(r))
                continue
        if not live and not more:
            return done()
        try:
            box = q.get(timeout=max(0.01, min(float(SWEEP_S), nxt - now if more else float(SWEEP_S))))
        except queue.Empty:
            if live and time.time() > hard:
                return done()
            continue
        live -= 1
        take(box)
        if "err" in box:
            e = box["err"]
            words = _model_refused(bid, e) if isinstance(e, Exception) else None
            if words:
                got["refused"] = (words, e)
            else:
                got["v"] = (None, {}, _refusal_words(e) if isinstance(e, Exception) else repr(e))
                nxt = min(nxt, time.time() + float(MODEL_RETRY_PAUSE_S))
            continue
        got["out"] = box["out"]
        got["v"] = validate(box["out"].get("text") or "", ck, dossier)
        if got["v"][0] is not None:
            while True:
                try:
                    take(q.get_nowait())
                except queue.Empty:
                    return done()
        nxt = min(nxt, time.time() + float(MODEL_RETRY_PAUSE_S))


def _gate_said(cur: dict | None, final: str, *, late: bool | None = None) -> tuple[str, dict]:
    cur = cur or {}
    if cur.get("action") in ("superseded", "expired"):
        return "ended", {"action": cur["action"]}
    if late if late is not None else cur.get("status") != "running":
        why = " ".join(str(cur.get("why") or cur.get("action") or "").split())[:300]
        return ("late_critical" if final == "critical" else "late"), {"why": why}
    return ("held" if final == "critical" else "released"), {}


def _gate_words(table: str, said: tuple[str, dict]) -> str:
    return WORDS[table][said[0]].format(**said[1])


def _late_critical(rid: int, b: dict, answer: dict, ck: dict, path: str | None, rep: str = "",
                   used: dict | None = None) -> None:
    bid = b["id"]
    try:
        summary = _summary({"answer": answer, "checks": ck, "verdict": "critical"}, 300)
        u = used or {}
        cols: dict[str, Any] = {"answer": db.jdump(answer), "report": (rep or "")[:REPORT_MAX], "file": path or ""}
        if u.get("model"):
            us = u.get("usage") or {}
            cols.update(model=u["model"], effort=u.get("effort") or "", tokens_in=int(us.get("in") or 0),
                        tokens_cached=int(us.get("cached") or 0), tokens_out=int(us.get("out") or 0),
                        cost=round(float(u.get("cost") or 0), 6))
        why: str | None = None
        with db._write_lock:
            conn = db.connect()
            try:
                x = _get(rid)
                won = bool(x) and x["verdict"] != "critical"
                if won:
                    cols["why"] = WORDS["late_why"].format(why=x["why"] or WORDS["verdict"]["not_reviewed"],
                                                           verdict=WORDS["verdict"]["critical"])
                    won = conn.execute(
                        f"UPDATE portfolio_reviews SET {', '.join(k + '=?' for k in cols)}, meta=json_set(CASE WHEN "
                        "json_valid(meta) THEN meta ELSE '{}' END, '$.late_verdict', 'critical', '$.late_file', ?, "
                        "'$.late_at', ?, '$.late_summary', ?) WHERE id=? AND (NOT json_valid(meta) OR "
                        "json_extract(meta, '$.late_verdict') IS NULL)",
                        (*cols.values(), path or "", time.time(), summary, rid)).rowcount > 0
                if won:
                    conn.execute(*_mark_late(rid, x))
                    why = _again_claim(conn, x, ck, answer) if x["action"] in RELEASED else "ended"
                conn.commit()
            except BaseException:
                conn.rollback()
                raise
        if won:
            _late_after(bid, rid, why)
    except Exception as e:
        _error(bid, f"review #{rid}'s late critical verdict", e)


def _late_pass(rid: int, sets: str, cols: list) -> None:
    x: dict = {}
    try:
        from . import codex_runner
        x = _get(rid) or {}
        note = ("json_set(CASE WHEN json_valid(meta) THEN meta ELSE '{}' END, '$.late_verdict', ?, '$.late_file', ?, "
                "'$.late_at', ?)", (cols[0], cols[7], time.time()))
        once = "(NOT json_valid(meta) OR json_extract(meta, '$.late_verdict') IS NULL)"
        ended = ("action IN ('superseded','expired') AND status IN ('interrupted','failed') AND verdict IN "
                 "('ok','concerns')")
        if x.get("action") == "released_unreviewed" or (
                x.get("action") in ("superseded", "expired") and x.get("status") in ("interrupted", "failed") and
                x.get("verdict") in ("ok", "concerns")):
            cols[3] = WORDS["late_why"].format(why=x["why"] or WORDS["verdict"]["not_reviewed"],
                                               verdict=WORDS["verdict"][cols[2]])
            with db._write_lock:
                codex_runner.claim(f"UPDATE portfolio_reviews SET {sets}, meta={note[0]} WHERE id=? AND "
                                   f"(action='released_unreviewed' OR ({ended})) AND model_verdict IS NULL AND {once}",
                                   (*cols, *note[1], rid))
        elif x.get("action") in ("superseded", "expired"):
            codex_runner.claim(f"UPDATE portfolio_reviews SET meta={note[0]} WHERE id=? AND {once}",
                               (*note[1], rid))
    except Exception as e:
        _error(x.get("business_id"), f"review #{rid}'s late answer", e)


def _mark_late(rid: int, r: dict) -> tuple[str, tuple]:
    """The UPDATE that marks review `r`'s proposals not placed yet {critical, late} (_of: its portfolio's; never one marked critical already) — (sql, args)."""
    from . import portfolio
    marks = ",".join("?" * len(portfolio.READY))
    of, args = _of(r)
    return (f"UPDATE trades SET meta=json_set(CASE WHEN json_valid(meta) THEN meta ELSE '{{}}' END, '$.review', "
            f"json(?)), updated_at=? WHERE business_id=? AND status IN ({marks}) AND {of} AND NOT (json_valid(meta) "
            "AND json_extract(meta, '$.review.verdict') IS 'critical')",
            (db.jdump({"id": rid, "verdict": "critical", "late": True}), time.time(), r["business_id"],
             *portfolio.READY, *args))


def _late(r: dict | None) -> bool:
    """The review's model found the portfolio critical after the review had ended without it (_late_critical), and it was not held again for it (taken back, the row is critical)."""
    return bool(r) and r.get("verdict") != "critical" and _meta(r).get("late_verdict") == "critical"


def _counted(r: dict | None) -> bool:
    return _meta(r).get("kept_expiries") is not None


def _of(r: dict) -> tuple[str, tuple]:
    bid = r["business_id"]
    return ("(fit_id=? OR (created_at>=? AND NOT EXISTS (SELECT 1 FROM portfolio_reviews n WHERE n.business_id=? AND "
            "n.mode='gate' AND n.id>? AND n.started_at<=trades.created_at) AND (menu_id=? OR menu_id IN (SELECT id "
            "FROM menus WHERE business_id=? AND seq<?) OR (menu_id IS NULL AND (fit_id IS NULL OR fit_id NOT IN "
            "(SELECT id FROM fits WHERE business_id=?)))))) AND NOT (json_valid(meta) AND json_extract(meta, "
            "'$.test') IS 1)", (r.get("fit_id"), float(r.get("started_at") or 0), bid, int(r.get("id") or 0),
                                r.get("menu_id"), bid, r.get("menu_seq"), bid))


def _proposed(bid: str, r: dict) -> bool:
    """Something of review `r`'s portfolio was proposed (a trade row of it: _of)."""
    of, args = _of(r)
    return bool(db.q1(f"SELECT 1 FROM trades WHERE business_id=? AND {of} LIMIT 1", (bid, *args)))


def _again_why(b: dict | None, r: dict, *, claimed: bool = False) -> str | None:
    from . import menus
    if mode() != "gate":
        return "mode"
    if not claimed and r["action"] != "released_unreviewed":
        return "member"
    bid = r["business_id"]
    if _proposed(bid, r):
        return "proposed"
    g = _gate(b) or {}
    if g.get("state") and g.get("review") == r["id"]:
        return "own"
    m = menus.current(bid)
    exp = _num((m or {}).get("expires_at"))
    if not m or str(m["id"]) != str(r["menu_id"]) or m["status"] != "fitted" or m.get("fit_id") != r["fit_id"] or \
            (exp and exp <= time.time()):
        return "menu"
    if not b or b.get("stage") != "execute":
        return "stage"
    return "gate" if g.get("state") else None


def _again_claim(conn: Any, x: dict, ck: dict | None, answer: dict | None) -> str | None:
    why = _again_why(db.business(x["business_id"]), x)
    expr = "CASE WHEN json_valid(meta) THEN meta ELSE '{}' END"
    if why is None:
        conn.execute("UPDATE portfolio_reviews SET action='reviewing', verdict='critical', model_verdict='critical', "
                     f"meta=json_remove(json_set({expr}, '$.fingerprint', ?, '$.again', ?, {CRITICAL_AT}), "
                     "'$.again_owed') WHERE id=? AND action='released_unreviewed'",
                     (fingerprint(ck, answer, _meta(x)), time.time(), time.time(), x["id"]))
    elif why == "own":
        conn.execute(f"UPDATE portfolio_reviews SET meta=json_set({expr}, '$.again_owed', ?) WHERE id=?",
                     (time.time(), x["id"]))
    return why


def _again_owed(bid: str, rid: Any) -> None:
    try:
        if not rid or not _meta(_get(rid)).get("again_owed"):
            return
        g = _gate(db.business(bid)) or {}
        if g.get("state") and g.get("review") == rid:
            return
        why: str | None = "-"
        with db._write_lock:
            conn = db.connect()
            try:
                x = _get(rid)
                if x and _meta(x).get("again_owed"):
                    conn.execute("UPDATE portfolio_reviews SET meta=json_remove(meta, '$.again_owed') WHERE id=?",
                                 (rid,))
                    why = _again_claim(conn, x, _js(x.get("checks")), _js(x.get("answer")))
                conn.commit()
            except BaseException:
                conn.rollback()
                raise
        if why != "-":
            _late_after(bid, rid, why)
    except Exception as e:
        _error(bid, f"review #{rid}'s late critical verdict after its hand-off", e)


def _late_after(bid: str, rid: Any, why: str | None) -> None:
    r, b = _get(rid), db.business(bid)
    if r and b:
        _say_late(b, r, why)
    if why is None:
        try:
            act(rid)
        except Exception as e:
            _error(bid, f"the hold of review #{rid}'s portfolio again", e)
    _told(bid)
    events.state(bid, "trades")


def _say_late(b: dict, r: dict, why: str | None) -> None:
    if why == "own":
        return
    bid, meta = b["id"], _meta(r)
    seq, summary, file = _seq(r), meta.get("late_summary") or _summary(r, 300), meta.get("late_file") or "—"
    key = {None: "late_event_held", "ended": "late_event_ended", "menu": "late_event_menu"}.get(why, "late_event")
    events.emit("supervisor", WORDS[key].format(rid=r["id"], seq=seq, summary=summary, file=file, action=r["action"]),
                business_id=bid, data={"portfolio_review": r["id"], "late_verdict": "critical",
                                       "file": meta.get("late_file") or None, "level": "warn", "why": why})
    if why not in (None, "ended"):
        db.notify(bid, "warn", WORDS["notify_late_menu" if why == "menu" else "notify_late"].format(
            name=b["name"], seq=seq, summary=summary))


_AGAIN = threading.RLock()


def _hold_again(b: dict, r: dict) -> str | None:
    from . import codex_runner, orchestrator
    bid, rid = b["id"], r["id"]
    with _AGAIN:
        r = _get(rid)
        if not r or r["action"] != "reviewing":
            return "nothing"
        b = db.business(bid) or b
        g = _gate(b) or {}
        if g.get("state") in GATE_STATES and g.get("review") == rid:
            return None
        meta = _meta(r)
        if (_cut_again(b) or {}).get("id") != rid:
            why = _again_why(b, r, claimed=True)
            if why == "own":
                return "wait"
            if why:
                if codex_runner.claim("UPDATE portfolio_reviews SET action='released_unreviewed', verdict=floor, "
                                      "model_verdict=NULL WHERE id=? AND action='reviewing'", (rid,)):
                    db.x(*_mark_late(rid, r))
                    _say_late(b, _get(rid) or r, why)
                    _told(bid)
                    events.state(bid, "trades")
                return "released_unreviewed"
            if b["status"] not in ("running", "needs_user") or orchestrator.deciding(bid) or _instrument_stop(b):
                return "wait"
            stopped = False
            for _ in range(3):
                runs = orchestrator.active_runs(bid, ("main",))
                if not runs:
                    break
                for x in runs:
                    stopped = codex_runner.stop_if_active(x["id"], WORDS["held_again"]) or stopped
            _end_execute_park(bid, float(meta.get("act_at") or 0) - 1, r)
            kept = _int(meta.get("kept_expiries"))
            if kept and kept > int(((db.business(bid) or b).get("meta") or {}).get("first_menu_expiries") or 0):
                db.merge_meta(bid, first_menu_expiries=kept)
            orchestrator.set_stage(bid, "fit", WORDS["held_again_stopped" if stopped else "held_again"],
                                   fit_id=r["fit_id"])
        with db._write_lock:
            if (_gate(db.business(bid)) or {}).get("review") != rid:
                db.merge_meta(bid, portfolio_gate={
                    "state": "reviewing", "review": rid, "fit": r["fit_id"], "menu": r["menu_id"],
                    "seq": r["menu_seq"], "at": time.time(), "kind": meta.get("kind"), "fix_pending": False,
                    "fix_run": None, "loop": False})
    return None


def _end_execute_park(bid: str, since: float, r: dict | None = None) -> None:
    try:
        from . import checklist_tidy, codex_runner, orchestrator
        last, cur = orchestrator.last_main(bid), db.business(bid)
        if not last or not cur or last.get("stage") != "execute" or float(last.get("created_at") or 0) < since:
            last = None
        lm = _js((last or {}).get("meta"))
        if last and (lm.get("agent_problem") or lm.get("plan_error") or (last.get("status") == "failed" and
                                                                        not last.get("started_at"))):
            last = None
        member = bool(last and last.get("status") == "stopped" and last.get("error") == MEMBER_STOP)
        until = float(last.get("ended_at") or 0) if member else float("inf")
        keep = (orchestrator.open_main_question(bid) or {}).get("id") if member else None
        local = tuple(orchestrator.LOCAL_QUESTION_CATEGORIES)
        if codex_runner.claim(
                "UPDATE tasks SET status='dismissed', answer=COALESCE(answer, ?), updated_at=? WHERE business_id=? AND "
                "list='question' AND status='open' AND id!=? AND (run_id IN (SELECT id FROM runs WHERE business_id=? "
                "AND kind='main' AND stage='execute' AND created_at>=?) OR (? AND run_id IS NULL AND "
                "created_by='supervisor' AND created_at>=? AND created_at<? AND COALESCE(ref,'')='' AND "
                f"COALESCE(category,'') NOT IN ({','.join('?' for _ in local)})))",
                (WORDS["held_again"], time.time(), bid, keep if keep is not None else -1, bid, since,
                 1 if last else 0, since, until, *local)):
            events.state(bid, "tasks")
        if r:
            writers = checklist_tidy.ROBOT_WRITERS
            own = [x["id"] for x in db.q("SELECT id FROM trades WHERE business_id=? AND created_at>=?", (bid, since))]
            items = [t["id"] for t in db.q(
                "SELECT id, title, ref, category FROM tasks WHERE business_id=? AND list='checklist' AND "
                "status='open' AND COALESCE(vault_name,'')='' AND "
                f"created_at>=? AND created_by IN ({','.join('?' * len(writers))}) AND (ref=? OR "
                "(COALESCE(ref,'')='' AND run_id IN (SELECT id FROM runs WHERE business_id=? AND kind='main' AND "
                "stage='execute' AND created_at>=?)))", (bid, since, *writers, f"menu:{r.get('menu_id')}", bid, since))
                if not _kept_item(t, _seq(r), own)]
            if items:
                db.x(f"UPDATE tasks SET status='dismissed', answer=COALESCE(answer, ?), updated_at=? WHERE "
                     f"status='open' AND id IN ({','.join('?' * len(items))})",
                     (WORDS["checklist_held"].format(seq=_seq(r)), time.time(), *items))
                events.state(bid, "checklist")
        with db._write_lock:
            dp = ((db.business(bid) or {}).get("meta") or {}).get("decision_pending")
            if dp and (db.q1("SELECT stage FROM runs WHERE id=?", (dp,)) or {}).get("stage") == "execute":
                db.merge_meta(bid, decision_pending=None)
        cur = db.business(bid) or cur
        if not last or not cur:
            return
        if until == float("inf") and cur["status"] == "needs_user" and not _stop_words(cur) and \
                float((cur.get("meta") or {}).get("status_at") or 0) >= float(last.get("created_at") or 0):
            orchestrator.set_status(bid, "running")
    except Exception as e:
        _error(bid, "putting the Execute run's wait away", e)


_VENUE = r"(?:(?=[\w.]*[A-Z])[\w.]+|[a-z]+\.(?:com|fun|io|net|org))"
_VENUES = rf"{_VENUE}(?:\s+{_VENUE}){{0,2}}"
_ACCOUNT_ITEM = re.compile(
    rf"^\s*(?i:create|open|register|sign\s*up(?:\s+for)?|set\s*up|verify)\s+(?i:a|an|your|the)?\s*(?:{_VENUES}\s+)?"
    rf"(?i:seller\s+|buyer\s+|trading\s+|developer\s+|business\s+)?(?i:account|profile|identity(?:\s+\(KYC\))?|KYC|"
    rf"two-factor\s+login|2FA|e-?mail(?:\s+address)?|phone(?:\s+number)?)(?:\s+(?i:on|at)\s+{_VENUES})?\s*\.?\s*$"
    rf"|^\s*(?i:register|sign\s*up)\s+(?i:on|at|with)\s+{_VENUES}\s*\.?\s*$")
_PAYOUT_WORD = r"(?i:pay-?outs?|refunds?|winnings|proceeds|withdrawals?|redemptions?)"
_PAYOUT_ITEM = re.compile(
    rf"^\s*(?i:request|withdraw|redeem|cash\s*-?out|claim|collect)\s+(?:"
    rf"(?i:the|your|a)?\s*(?:{_VENUES}\s+)?{_PAYOUT_WORD}\s+(?i:for|of|from)\s+(?i:portfolio)\s*#\s*(?P<a>\d{{1,9}})"
    rf"|(?i:portfolio)\s*#\s*(?P<b>\d{{1,9}})(?:'s|’s)?(?:\s+{_PAYOUT_WORD})?)"
    rf"(?:\s+(?i:on|at|from)\s+{_VENUES})?\s*\.?\s*$")


def _kept_item(t: dict, seq: Any, own: Any = ()) -> bool:
    try:
        title = str(t.get("title") or "")
        if t.get("ref") or len(title) > 200:
            return False
        if t.get("category") == "registration" and _ACCOUNT_ITEM.match(title):
            return True
        m = _PAYOUT_ITEM.match(title)
        return bool(m) and int(m.group("a") or m.group("b")) not in {int(x) for x in own}
    except Exception:
        return False


def _cut_again(b: dict | None) -> dict | None:
    if not b or b.get("stage") != "fit" or (_gate(b) or {}).get("state"):
        return None
    step = ((b.get("meta") or {}).get("stage_history") or [None])[-1] or {}
    if step.get("from") != "execute" or step.get("to") != "fit" or not step.get("fit_id") or \
            step.get("why") not in (WORDS["held_again"][:200], WORDS["held_again_stopped"][:200]):
        return None
    r = _gate_row(step["fit_id"])
    again = _num(_meta(r).get("again"))
    return r if r and r["action"] == "reviewing" and again and float(step.get("at") or 0) >= again else None


def _finalize_floor(rid: int, status: str, why: str, *, quiet: bool = False, ck: dict | None = None,
                    only_waiting: bool = False) -> bool:
    from . import codex_runner, menus
    r = _get(rid)
    if not r or r["status"] != "running":
        return False
    floor = None
    if isinstance(ck, dict):
        floor = ck.get("floor")
    else:
        ck = {}
        try:
            b = db.business(r["business_id"])
            f = db.q1("SELECT * FROM fits WHERE id=?", (r["fit_id"],)) if r["fit_id"] else None
            if b and f:
                ck = checks(b, f, menus.get(r["menu_id"]) if r["menu_id"] else None)
                floor = ck.get("floor")
        except Exception as e:
            ck = {"error": f"{type(e).__name__}: {e}"[:300]}
    meta = _meta(r)
    if floor == "critical":
        meta["fingerprint"] = fingerprint(ck, {}, meta)
    would = "held" if floor == "critical" else "released"
    more = " AND json_valid(meta) AND json_extract(meta, '$.waiting') IS NOT NULL" if only_waiting else ""
    with db._write_lock:
        won = codex_runner.claim("UPDATE portfolio_reviews SET status=?, verdict=?, floor=?, why=?, checks=?, "
                                 f"ended_at=?, would=?, meta=json_set(?, {CRITICAL_AT}) WHERE id=? AND "
                                 f"status='running'{more}",
                                 (status, floor, floor, why[:500], db.jdump(ck), time.time(), would, db.jdump(meta),
                                  time.time() if floor == "critical" else None, rid))
    if not won:
        return False
    if not quiet:
        v = WORDS["verdict"].get(floor or "not_reviewed", floor)
        events.emit("supervisor", WORDS["event_gate"].format(
            rid=rid, seq=r["menu_seq"] if r["menu_seq"] is not None else "?", why=meta.get("due_words") or "due",
            verdict=v, floor=v, model=f" (not reviewed by the model: {why})", did=WORDS["gate_did"][would]),
            business_id=r["business_id"], data={"portfolio_review": rid, "verdict": floor, "floor": floor,
                                                "model": None, "would": would, "mode": "gate", "status": status})
    _told(r["business_id"])
    return True



def _wait_words(e: Exception) -> str:
    from . import llm
    if isinstance(e, (llm.Paced, llm.BudgetExhausted, llm.PlanRequired)):
        return _refusal_words(e)
    s = " ".join(str(e).split())
    return WORDS["robots_off"] if s == "Robots are switched off in Settings" else s[:400]


def _model_blocked(bid: str) -> str | None:
    from . import llm
    try:
        llm.check_robot_limits(bid, member=llm._initiator(SOURCE, None, None) != "robot")
    except Exception as e:
        return _wait_words(e)
    try:
        if not llm.endpoint()[1]:
            return WORDS["no_credential"]
    except Exception:
        pass
    try:
        if llm.local_cap_reached():
            return WORDS["local_cap"]
    except Exception:
        pass
    return None


def _model_refused(bid: str, e: Exception) -> str | None:
    from . import llm
    if isinstance(e, (llm.Paced, llm.BudgetExhausted, llm.PlanRequired)):
        return _wait_words(e)
    if isinstance(e, llm.LLMError):
        return _model_blocked(bid)
    return None


def _wait_model(r: dict, ck: dict, floor: str, words: str, e: Exception) -> None:
    from . import codex_runner
    rid, bid, now = r["id"], r["business_id"], time.time()
    cur = db.q1("SELECT meta FROM portfolio_reviews WHERE id=?", (rid,)) or {}
    meta = _meta(cur)
    first = not meta.get("waiting_since")
    resume = _num(getattr(e, "resume_at", None)) or 0.0
    hub = _model_blocked(bid) is None
    prev = _num(meta.get("wait_s"))
    step = min(float(WAIT_RETRY_MAX_S), 2 * prev) if hub and prev else float(WAIT_RETRY_S)
    meta.update(waiting=words, waiting_since=meta.get("waiting_since") or now, retry_at=max(now + step, resume))
    if hub:
        meta["wait_s"] = step
    else:
        meta.pop("wait_s", None)
    if not codex_runner.claim("UPDATE portfolio_reviews SET floor=?, checks=?, why=?, deadline=?, meta=? WHERE id=? "
                              "AND status='running' AND action='reviewing' AND meta=?",
                              (floor, db.jdump(ck), words[:500], now + GATE_REVIEW_S, db.jdump(meta), rid,
                               cur.get("meta"))):
        x = _get(rid)
        if x and x["status"] == "running" and x["action"] in ("superseded", "expired"):
            _finalize_idle(rid, WORDS["stale_cut"])
        return
    seq = r["menu_seq"] if r["menu_seq"] is not None else "?"
    if first:
        events.emit("supervisor", WORDS["waiting_event"].format(rid=rid, seq=seq, why=words), business_id=bid,
                    data={"portfolio_review": rid, "waiting": words})
    g = _gate(db.business(bid))
    if g and g.get("state") == "reviewing" and g.get("review") in (None, rid) and g.get("fit") == r["fit_id"]:
        _reason(bid, WORDS["waiting_reason"].format(why=words, seq=seq))
    _told(bid)



def _now() -> float:
    """The gate's clock — the cadence (due, cadence) and the gate rows' started_at; tests travel in time by replacing it."""
    return time.time()


def _js(v: Any) -> dict:
    """A JSON column (or its value) as a dict — {} when it is none."""
    v = db.jload(v, {}) if isinstance(v, str) else v
    return v if isinstance(v, dict) else {}


def _meta(r: dict | None) -> dict:
    return dict(_js((r or {}).get("meta")))


def _sha16(x: Any) -> str:
    return hashlib.sha256(json.dumps(x, sort_keys=True, default=str).encode()).hexdigest()[:16]


def _get(rid: Any) -> dict | None:
    try:
        return db.q1("SELECT * FROM portfolio_reviews WHERE id=?", (int(rid),)) if rid is not None else None
    except (TypeError, ValueError):
        return None


def _gate_row(fid: Any) -> dict | None:
    return db.q1("SELECT * FROM portfolio_reviews WHERE fit_id=? AND mode='gate'", (str(fid),)) if fid else None


def _error(bid: str | None, what: str, e: Exception) -> None:
    try:
        events.emit("error", f"the portfolio review's gate — {what}: {type(e).__name__}: {e}"[:400], business_id=bid)
    except Exception:
        pass


def _date(ts: Any) -> str:
    x = _num(ts)
    if not x:
        return "—"
    d = dt.datetime.fromtimestamp(x, dt.timezone.utc)
    return f"{d.day} {d.strftime('%b %Y')}"


def _seq(r: dict | None, g: dict | None = None) -> Any:
    s = (r or {}).get("menu_seq")
    if s is None:
        s = (g or {}).get("seq")
    return s if s is not None else "?"



def basis(b: dict, f: dict) -> dict:
    bid = b["id"]
    parts: dict[str, Any] = {}
    req = _js(f.get("request")) if (f or {}).get("request") is not None else None

    def need(v: Any) -> Any:
        if v is None:
            raise LookupError("unknown")
        return v

    def part(k: str, fn: Any) -> None:
        try:
            parts[k] = fn()
        except Exception:
            parts[k] = None

    ctx = (req or {}).get("context") if isinstance((req or {}).get("context"), dict) else {}
    kept = ctx.get("replaced") if ctx.get("role") == "build" and ctx.get("fallback") else \
        ctx.get("id") if ctx.get("role") == "reuse" else None

    def built_on() -> dict | None:
        from . import deep_step, p34_context

        def up(c: Any) -> Any:
            return ((p34_context.get(str(c)) or {}).get("meta") or {}).get("replaced") if c else None
        if not ((ctx.get("role") == "build" and ctx.get("fallback")) or up(kept)):
            return deep_step.fit_history(f)
        cid = kept
        for _ in range(8):
            if not cid:
                return None
            meta = (p34_context.get(str(cid)) or {}).get("meta") or {}
            if not meta.get("replaced"):
                return deep_step.context_history(str(cid))
            if deep_step._hist(meta.get("history")):
                return meta["history"]
            cid = meta["replaced"]
        return None

    hist = None
    try:
        hist = built_on() if f else None
    except Exception:
        hist = None
    part("labelling", lambda: str(need((hist or {}).get("labelling"))))
    part("facts", lambda: str(need((hist or {}).get("facts"))))
    part("desc", lambda: str(need((req or {}).get("description_sig"))))

    def answered() -> tuple[list[str], list[str], list[int | None]]:
        from . import p34
        if not f.get("id"):
            return [], [], []
        e = p34._end(f)
        sts = [s for s in p34._steps(e.get("steps")) if str(s.get("state") or "") == p34.STEP_ANSWERED]
        if any(s.get("update") is not None for s in sts):
            sts = [s for s in sts if s.get("update") is not None]
        done = [p34._step_name(s) for s in sts]
        instant = {n for n, x in p34._models(e.get("models")).items() if x.get("instant")}
        return done, [x for x in done if x not in instant], [_int(s.get("update")) for s in sts]

    def model() -> str:
        asked = str(need(req).get("model") or "default")
        try:
            scored = answered()[1]
        except Exception:
            scored = []
        return f"{asked}/{scored[-1]}" if scored else asked

    def steps() -> dict:
        asked = str(need(req).get("model") or "default")
        done, scored, nums = answered()
        row = db.q1("SELECT CASE WHEN json_valid(result) THEN json_extract(result, '$.updates') END u FROM fits "
                    "WHERE id=?", (f["id"],)) if f.get("id") else None
        ups = db.jload(row["u"], None) if row and isinstance(row["u"], str) else None
        if isinstance(ups, list) and all(isinstance(u, dict) for u in ups):
            if any(n is not None for n in nums):
                by = {_int(u.get("update")): int(_num(u.get("new_trades")) or 0) for u in ups}
                return {asked: [s for s, n in zip(done, nums) if by.get(n, 0) > 0]}
            if len(ups) == len(done):
                return {asked: [s for s, u in zip(done, ups) if int(_num(u.get("new_trades")) or 0) > 0]}
        return {asked: scored}

    def cc() -> float:
        r = need(req)
        if r.get("confidence_correction") is not None:
            return float(r["confidence_correction"])
        from . import p34_context, risk
        cid = kept
        for _ in range(8):
            if not cid:
                return float(risk.cc_own())
            row = p34_context.get(str(cid))
            known, built = p34_context.built_cc(row)
            if not known:
                raise LookupError("the context's correction is not known")
            if built is not None:
                return float(built)
            rm = (row or {}).get("meta") or {}
            if "cc_applied" in rm:
                return float(rm["cc_applied"]) if rm["cc_applied"] is not None else float(risk.cc_own())
            cid = rm.get("replaced")
        raise LookupError("the context's correction is not known")

    part("model", model)
    part("cc", cc)
    part("steps", steps)

    def inst() -> str:
        from . import exit_policy, instrument, line_items
        v = instrument.sensed_version(bid) or {}
        return _sha16({"route": v.get("route"), "params": v.get("params") or {},
                       "exit": exit_policy.without_revision(v.get("exit_policy") or {}),
                       "lines": line_items.fingerprint(v.get("line_items") or {})})

    def costs() -> str:
        from . import cost_structure
        rows = (cost_structure.current(bid) or {}).get("rows") or []
        return _sha16(sorted((str(x.get("component")), str(x.get("value")), str(x.get("kind") or ""))
                             for x in rows if isinstance(x, dict)))

    def comp() -> str:
        from . import competition
        return str(competition.fingerprint(competition.current(db.business(bid) or b)))

    def change() -> int:
        r = db.q1("SELECT MAX(id) n FROM business_changes WHERE business_id=? AND status IN ('running','done')", (bid,))
        return int((r or {}).get("n") or 0)

    def rework() -> float:
        from . import business_change
        meta = (db.business(bid) or b).get("meta") or {}
        at = [float(s.get("at") or 0) for s in meta.get("stage_history") or []
              if isinstance(s, dict) and s.get("to") == "discover" and s.get("from") not in (None, "", "define")
              and not str(s.get("why") or "").startswith(business_change.WHY_PREFIX)]
        return float(max([*at, float(meta.get("reworked_at") or 0)]))

    part("instrument", inst)
    part("costs", costs)
    part("competition", comp)
    part("change", change)
    part("rework_at", rework)
    return {"v": 1, "parts": parts, "fp": _sha16(parts)}


def changed(old_parts: dict | None, new_parts: dict | None, *, models_passed: set | None = None) -> list[str]:
    old, new = old_parts or {}, new_parts or {}
    passed = {str(x) for x in (models_passed or set()) if x is not None}
    out = []
    for k in PARTS:
        n, o = new.get(k), old.get(k)
        if n is None:
            out.append(k)
        elif k == "model":
            if str(n) not in passed:
                out.append(k)
        elif k == "cc":
            on, nn = _num(o), _num(n)
            if on is None or (nn is not None and nn < on - 1e-9):
                out.append(k)
        elif k == "rework_at":
            if (_num(n) or 0.0) > (_num(o) or 0.0) + 1e-6:
                out.append(k)
        elif n != o:
            out.append(k)
    return out


def change_words(names: list[str], new_parts: dict | None = None) -> str:
    new = new_parts or {}
    return "; ".join(WORDS["part_unknown"].format(part=WORDS["parts"].get(k, k)) if k in new and new[k] is None
                     else WORDS["parts"].get(k, k) for k in names)



def _passed(r: dict) -> bool:
    return r.get("status") == "done" and r.get("verdict") in ("ok", "concerns") and r.get("model_verdict") is not None


def _judged(r: dict | None) -> str:
    v = (r or {}).get("verdict")
    return "critical" if v == "critical" else v if v in VERDICTS and (r or {}).get("model_verdict") else \
        "not_reviewed"


def _verdict_rows(bid: str) -> list[dict]:
    """The business's gate rows with a verdict (done, failed, interrupted), newest first — the cadence's only source (a check row never counts)."""
    return db.q("SELECT id, status, verdict, model_verdict, started_at, action, meta FROM portfolio_reviews WHERE "
                "business_id=? AND mode='gate' AND status IN ('done','failed','interrupted') AND NOT (verdict IS NULL "
                "AND action IN ('superseded','expired')) ORDER BY id DESC LIMIT ?", (bid, KEEP_ROWS))


def _cadence_start(streak: list[dict]) -> dict:
    for i, r in enumerate(streak):
        k = _meta(r).get("kind")
        if k in RESTARTS and (k != "again" or i == len(streak) - 1):
            return r
    return streak[-1]


def due(b: dict, f: dict, now: float | None = None) -> dict | None:
    now = _now() if now is None else float(now)
    new = basis(b, f)
    rows = _verdict_rows(b["id"])
    if not rows or not any(_passed(r) for r in rows):
        return {"kind": "first", "words": WORDS["due"]["first_again" if rows else "first"], "basis": new}
    if not _passed(rows[0]):
        return {"kind": "again", "words": WORDS["due"]["again"], "basis": new}
    streak = list(itertools.takewhile(_passed, rows))
    old = (_meta(rows[0]).get("basis") or {}).get("parts") or {}
    np = new["parts"]

    def same(p: dict) -> bool:
        for k in PARTS:
            if k in ("model", "cc"):
                continue
            if k == "rework_at":
                if (_num(p.get(k)) or 0.0) < (_num(np.get(k)) or 0.0) - 1e-6:
                    return False
            elif p.get(k) != np.get(k):
                return False
        return True

    on = [p for p in (((_meta(r).get("basis") or {}).get("parts") or {}) for r in streak) if same(p)]
    models = {p.get("model") for p in on} | {old.get("model")}
    ref = old
    mine = [_num(p.get("cc")) for p in on if np.get("model") is not None and p.get("model") == np.get("model")]
    if mine:
        known = [c for c in mine if c is not None]
        ref = {**old, "cc": min(known) if known else None}
    names = changed(ref, np, models_passed=models - {None})
    for asked, mine_steps in (np.get("steps") if isinstance(np.get("steps"), dict) else {}).items():
        had = [set(map(str, p["steps"][asked])) for p in on
               if isinstance(p.get("steps"), dict) and isinstance(p["steps"].get(asked), list)]
        if had and set(map(str, mine_steps or [])) - set().union(*had) and "model" not in names:
            names = [k for k in PARTS if k in names or k == "model"]
    if names:
        return {"kind": "change", "words": WORDS["due"]["change"].format(parts=change_words(names, new["parts"])),
                "basis": new, "changed": names}
    start = _cadence_start(streak)
    interval = WEEK_S if now - float(start["started_at"] or 0) < WEEKLY_FOR_S else MONTH_S
    if now - float(rows[0]["started_at"] or 0) >= interval:
        kind = "weekly" if interval == WEEK_S else "monthly"
        return {"kind": kind, "words": WORDS["due"][kind], "basis": new}
    if f.get("menu_id") and db.q1("SELECT 1 FROM portfolio_reviews WHERE business_id=? AND mode='gate' AND "
                                  "status='running' AND menu_id=? AND fit_id!=? LIMIT 1",
                                  (b["id"], str(f["menu_id"]), str(f.get("id")))):
        return {"kind": "unfinished", "words": WORDS["due"]["unfinished"], "basis": new}
    return None


def cadence(bid: str, now: float | None = None) -> dict:
    try:
        now = _now() if now is None else float(now)
        rows = _verdict_rows(bid)
        last = float(rows[0]["started_at"]) if rows else None
        if not rows or not any(_passed(r) for r in rows):
            return {"state": "first", "last_review_at": last, "next_due_at": None,
                    "words": WORDS["cadence"]["first_again" if rows else "first"]}
        if not _passed(rows[0]):
            return {"state": "again", "last_review_at": last, "next_due_at": None, "words": WORDS["cadence"]["again"]}
        start = float(_cadence_start(list(itertools.takewhile(_passed, rows)))["started_at"] or 0)
        nxt, state = last + WEEK_S, "weekly"
        if max(now, nxt) - start >= WEEKLY_FOR_S:
            nxt, state = last + MONTH_S, "monthly"
        return {"state": state, "last_review_at": last, "next_due_at": nxt,
                "words": WORDS["cadence"][state].format(last=_date(last), next=_date(nxt))}
    except Exception as e:
        _error(bid, "its cadence", e)
        return {"state": "first", "last_review_at": None, "next_due_at": None, "words": WORDS["cadence"]["first"]}



def _gate(b: dict | None) -> dict | None:
    g = ((b or {}).get("meta") or {}).get("portfolio_gate")
    return g if isinstance(g, dict) else None


def _new_gate(bid: str, g: dict) -> None:
    with db._write_lock:
        db.merge_meta(bid, portfolio_gate=g)


def _set_gate(bid: str, **kw: Any) -> bool:
    """Update the business's gate (under the write lock, as senior._set_prefit) — False when there is none."""
    with db._write_lock:
        g = _gate(db.business(bid))
        if not g:
            return False
        db.merge_meta(bid, portfolio_gate={**g, **kw})
        return True


def _clear_gate(bid: str, g: dict | None = None) -> bool:
    """The gate ends (None) — only `g`'s (the same fit), never a newer one."""
    with db._write_lock:
        cur = _gate(db.business(bid))
        if not cur or (g is not None and cur.get("fit") != g.get("fit")):
            return False
        db.merge_meta(bid, portfolio_gate=None)
        return True


def _claim(rid: Any, new: str, olds: tuple, *, where: str = "", **kv: Any) -> bool:
    from . import codex_runner
    expr = "CASE WHEN json_valid(meta) THEN meta ELSE '{}' END"
    args: list[Any] = []
    for k, v in {"act_at": time.time(), **kv}.items():
        expr = f"json_set({expr}, '$.{k}', ?)"
        args.append(v)
    marks = ",".join("?" for _ in olds)
    more = f" AND ({where})" if where else ""
    return codex_runner.claim(f"UPDATE portfolio_reviews SET action=?, meta={expr} WHERE id=? AND action IN ({marks})"
                              f"{more}", (new, *args, int(rid), *olds))


def _reason(bid: str, text: str) -> None:
    """The business's status reason while the gate holds it — only over `running` (never a pause or a question) — kept in the gate so that only this reason is cleared later."""
    try:
        from . import orchestrator
        b = db.business(bid)
        if b and b["status"] == "running":
            orchestrator.set_status(bid, "running", text)
        _set_gate(bid, reason=text)
    except Exception as e:
        _error(bid, "its status reason", e)


def _reason_clear(bid: str, g: dict | None) -> None:
    try:
        from . import orchestrator
        b = db.business(bid)
        text = (g or {}).get("reason")
        if b and text and b["status"] == "running" and \
                b["status_reason"] == orchestrator.reason_words(orchestrator._reason_safe(text)):
            orchestrator.set_status(bid, "running", "")
    except Exception as e:
        _error(bid, "clearing its status reason", e)


def _dismiss_loop(bid: str) -> None:
    try:
        from . import codex_runner
        if codex_runner.claim("UPDATE tasks SET status='dismissed', updated_at=? WHERE business_id=? AND "
                              "list='question' AND status='open' AND title IN (?, ?)",
                              (db.now(), bid, WORDS["loop_title"], WORDS["stall_title"])):
            events.state(bid, "tasks")
    except Exception as e:
        _error(bid, "putting its question away", e)


def _waits_on(b: dict | None, g: dict | None) -> bool:
    from . import orchestrator
    text = (g or {}).get("wait")
    return bool(b and text and b["status"] == "needs_user"
                and b["status_reason"] == orchestrator.reason_words(orchestrator._reason_safe(text)))


def waits(b: dict | None) -> bool:
    try:
        g = _gate(b)
        return bool(g and g.get("state") in GATE_STATES and _waits_on(b, g))
    except Exception:
        return False


def _paused_wait(b: dict | None, g: dict | None) -> str | None:
    from . import orchestrator
    st = (b or {}).get("status")
    text = (g or {}).get("wait")
    if st not in ("budget", "resources") or not text:
        return None
    m = (b or {}).get("meta") or {}
    if m.get(f"status_before_{st}") == "needs_user" and \
            m.get(f"status_reason_before_{st}") == orchestrator.reason_words(orchestrator._reason_safe(text)):
        return st
    return None


def _instrument_stop(b: dict | None) -> bool:
    try:
        from . import instrument
        return bool(b) and instrument.stopped_now(b) and instrument._stop_brief(b)
    except Exception as e:
        _error((b or {}).get("id"), "reading its instrument's stop", e)
        return False


def _stop_words(b: dict | None) -> str | None:
    try:
        from . import instrument
        if not b or not _instrument_stop({**b, "status": "needs_user"}):
            return None
        return instrument.WORDS["stop_reason"].format(short=(instrument.current(b["id"]) or {}).get("shortname")
                                                      or "?")
    except Exception as e:
        _error((b or {}).get("id"), "reading its instrument's stop", e)
        return None


def _lift_wait(bid: str, g: dict | None, *, also: bool = False) -> None:
    from . import orchestrator
    with db._write_lock:
        cur = db.business(bid)
        st = _paused_wait(cur, g)
        if st:
            stop = _stop_words(cur)
            said = orchestrator.reason_words(orchestrator._reason_safe(stop)) if stop else ""
            db.merge_meta(bid, **{f"status_before_{st}": "needs_user" if stop else "running",
                                  f"status_reason_before_{st}": said})
            return
    if cur and cur["status"] == "needs_user" and (also or _waits_on(cur, g)):
        stop = _stop_words(cur)
        if stop:
            orchestrator.set_status(bid, "needs_user", stop)
        else:
            orchestrator.set_status(bid, "running")


def _end_wait(bid: str, g: dict | None) -> None:
    try:
        cur = db.business(bid)
        if not cur:
            return
        ng = _gate(cur)
        if ng and ng.get("state") in GATE_STATES:
            return
        if (g or {}).get("loop") or (g or {}).get("wait") or (g or {}).get("stalled"):
            _dismiss_loop(bid)
        _lift_wait(bid, g)
    except Exception as e:
        _error(bid, "ending its wait for the member", e)


def _told(bid: str) -> None:
    for what in ("portfolio_review", "portfolios"):
        try:
            events.state(bid, what)
        except Exception:
            pass


def _stale(b: dict, g: dict) -> tuple[str, str] | None:
    from . import menus
    w = WORDS["ended_why"]
    if b.get("stage") != "fit":
        return "superseded", w["stage"]
    m = menus.current(b["id"])
    if not m or m["id"] != g.get("menu"):
        old = menus.get(g.get("menu")) if g.get("menu") else None
        return ("expired", "") if old and old["status"] == "expired" else ("superseded", w["menu"])
    if m["status"] != "fitted":
        return "superseded", w["status"].format(status=m["status"])
    if m.get("fit_id") != g.get("fit"):
        return "superseded", w["fit"]
    exp = _num(m.get("expires_at"))
    if exp and exp <= time.time():
        return "expired", ""
    return None


def _idle(r: dict | None) -> bool:
    """A gate review `running` that no thread of this process runs: one waiting for the model (meta.waiting), or one a restart cut (meta.boot not this process's)."""
    meta = _meta(r)
    return bool(r) and r.get("status") == "running" and (bool(meta.get("waiting")) or meta.get("boot") != BOOT)


def _end(b: dict, g: dict, end: str, why: str) -> None:
    bid = b["id"]
    own = _get(g.get("review")) if g.get("review") else None
    if g.get("state") == "handing_off" or (own and own["action"] in RELEASED):
        return
    rows = [r for r in (own, _gate_row(g.get("fit"))) if r]
    won = False
    for r in {r["id"]: r for r in rows}.values():
        if _claim(r["id"], end, ("reviewing", "held")):
            won = True
            if _idle(r):
                _finalize_idle(r["id"], WORDS["stale_cut"])
            if _meta(r).get("late_verdict") == "critical":
                db.x(*_mark_late(r["id"], r))
    cleared = _clear_gate(bid, g)
    _reason_clear(bid, g)
    _end_wait(bid, g)
    if won or cleared:
        events.emit("supervisor", WORDS["ended_event"][end].format(rid=g.get("review") or "?",
                                                                  seq=_seq(rows[0] if rows else None, g), why=why),
                    business_id=bid, data={"portfolio_review": g.get("review"), "ended": end})
        _told(bid)


def holds(b: dict, *, settle: bool = True) -> bool:
    bid = (b or {}).get("id")
    try:
        if not bid:
            return False
        cur = db.business(bid) or b
        g = _gate(cur)
        if not g or g.get("state") not in GATE_STATES:
            return bool(_cut_again(cur))
        stale = _stale(cur, g)
        if stale is None:
            return True
        if settle:
            _end(cur, g, *stale)
        return False
    except Exception as e:
        _error(bid, "whether it holds a portfolio", e)
        return False


def owns_selection(b: dict) -> bool:
    """Read-only exclusion for competing writers, including both sides of the review."""
    if (_gate(b) or {}).get("state") == "handing_off" or holds(b, settle=False):
        return True
    if b.get("stage") != "fit" or not enabled() or mode() != "gate":
        return False
    from . import attempts, menus
    m = menus.current(b["id"])
    if not m or m["status"] not in ("fitting", "fitted") or (m.get("expires_at") and m["expires_at"] <= time.time()):
        return False
    return bool((attempts._selection(m.get("fit_id")) or {}).get("n_selected"))


def _unreleased(r: dict | None) -> bool:
    return bool(r) and r.get("mode") == "gate" and r.get("action") not in RELEASED and \
        (r.get("verdict") == "critical" or r.get("verdict") is None)


def _menu_row(bid: str, mid: Any) -> dict | None:
    """Menu `mid`'s newest gate review (a proposal or an item that names another fit of the menu — or none — still lands on it: menus.link_trade)."""
    if not mid:
        return None
    r = db.q1("SELECT * FROM portfolio_reviews WHERE business_id=? AND menu_id=? ORDER BY id DESC LIMIT 1",
              (bid, str(mid)))
    if not r or r["mode"] != "gate":
        return None
    from . import menus, p34
    cf = (menus.get(str(mid)) or {}).get("fit_id")
    if cf and cf != r["fit_id"] and _gate_row(cf) is None:
        fr = db.q1("SELECT status, handled_at, result FROM fits WHERE id=?", (cf,))
        if fr and fr["status"] == "done" and fr["handled_at"] and \
                float(fr["handled_at"]) > float(r["started_at"] or 0) and p34.selection(fr)["n_selected"] > 0:
            return None
    return r


def _stage_fit_id(b: dict) -> str | None:
    from . import orchestrator
    if b.get("stage") == "fit":
        return (orchestrator.stage_fit(b, with_result=False) or {}).get("id")
    if b.get("stage") == "execute":
        m = orchestrator._cycle_menu(b)
        f = db.q1("SELECT id FROM fits WHERE business_id=? AND menu_id=? AND status='done' ORDER BY submitted_at DESC "
                  "LIMIT 1", (b["id"], m["id"])) if m else orchestrator.latest_fit(b["id"], status="done",
                                                                                  with_result=False)
        return (f or {}).get("id")
    return None


def unreleased(b: dict, fit_id: Any = None) -> dict | None:
    bid = (b or {}).get("id")
    try:
        if not bid:
            return None
        fid = fit_id or _stage_fit_id(db.business(bid) or b)
        r = _gate_row(fid)
        return r if _unreleased(r) else None
    except Exception as e:
        _error(bid, "whether the stage's fit was released", e)
        return None


def unreleased_words(r: dict) -> str:
    return WORDS["unreleased_what"]["critical" if r.get("verdict") == "critical" else "unjudged"]


def held_menu(b: dict, menu_id: Any) -> bool:
    try:
        if not menu_id:
            return False
        if holds(b) and (_gate(db.business(b["id"])) or {}).get("menu") == str(menu_id):
            return True
        from . import menus
        m = menus.get(str(menu_id))
        if not m or m["business_id"] != b["id"] or m["status"] in ("assembling", "ready", "fitting"):
            return False
        ug = ungated(b)
        if ug and str(ug.get("menu_id")) == str(m["id"]) and due(db.business(b["id"]) or b, ug) is not None:
            return True
        return _unreleased(_gate_row(m.get("fit_id")))
    except Exception:
        return False


def never_handed_on(b: dict, fit_id: Any = None) -> dict | None:
    bid = (b or {}).get("id")
    try:
        if not bid:
            return None
        fid = fit_id or _stage_fit_id(db.business(bid) or b)
        r = _gate_row(fid)
        return r if r and r["action"] not in RELEASED else None
    except Exception as e:
        _error(bid, "whether the stage's fit was handed on", e)
        return None


def never_handed_words(r: dict) -> str:
    return WORDS["never_handed_what"].get(r.get("action") or "", WORDS["never_handed_what"]["reviewing"])


def ungated(b: dict) -> dict | None:
    bid = (b or {}).get("id")
    try:
        if not bid or not enabled() or mode() != "gate":
            return None
        from . import menus, orchestrator, p34
        cur = db.business(bid) or b
        if cur.get("stage") != "fit":
            return None
        sf = orchestrator.stage_fit(cur, with_result=False)
        if not sf or sf.get("status") != "done" or not sf.get("handled_at"):
            return None
        g = _gate(cur)
        if g and g.get("fit") == sf["id"]:
            return None
        m = menus.current(bid)
        exp = _num((m or {}).get("expires_at"))
        if not m or m["id"] != sf.get("menu_id") or m["status"] != "fitted" or m.get("fit_id") != sf["id"] or \
                (exp and exp <= time.time()):
            return None
        if db.q1("SELECT 1 FROM portfolio_reviews WHERE fit_id=? LIMIT 1", (sf["id"],)):
            return None
        f = db.q1("SELECT * FROM fits WHERE id=?", (sf["id"],))
        return f if f and p34.selection(f)["n_selected"] else None
    except Exception as e:
        _error(bid, "whether P34's selection was gated", e)
        return None


def _take(f: dict) -> float | None:
    from . import codex_runner
    at = time.time()
    return at if codex_runner.claim("UPDATE fits SET handled_at=? WHERE id=? AND handled_at=?",
                                    (at, f["id"], f.get("handled_at"))) else None


def regate(b: dict, f: dict) -> str | None:
    from . import menus, orchestrator
    at = _take(f)
    if at is None:
        return None
    bid = b["id"]
    m = menus.get(f["menu_id"]) if f.get("menu_id") else None
    said = gate(db.business(bid) or b, {**f, "handled_at": at}, m)
    if said == "release":
        orchestrator.handoff_selection(db.business(bid) or b, f, m)
    return said



def _ensure_fit_stage(b: dict, f: dict) -> dict:
    if b.get("stage") != "fit":
        from . import orchestrator
        orchestrator.set_stage(b["id"], "fit", WORDS["to_fit"], fit_id=f["id"])
        b = db.business(b["id"]) or b
    return b


def gate(b: dict, f: dict, m: dict | None, *, wait: bool = False) -> str:
    bid = (b or {}).get("id")
    try:
        if not bid or not f or not f.get("id"):
            return "release"
        if f.get("handled_at") and enabled() and mode() == "gate" and _take(f) is None:
            return "reviewing"
        cur = db.business(bid) or b
        if (_gate(cur) or {}).get("fit") not in (None, f["id"]):
            holds(cur)
        kept = _gate_row(f["id"])
        if kept and kept["action"] not in RELEASED:
            return _again(db.business(bid) or b, f, m, kept, wait=wait)
        if not enabled() or mode() != "gate":
            return "release"
        from . import p34
        if not p34.selection(f)["n_selected"]:
            return "release"
        row = db.q1("SELECT * FROM portfolio_reviews WHERE fit_id=?", (f["id"],))
        if row:
            return _again(db.business(bid) or b, f, m, row, wait=wait)
        now = _now()
        d = due(b, f, now)
        if d is None:
            ck = checks(b, f, m)
            if ck.get("floor") == "critical":
                return _open(db.business(bid) or b, f, m, {"kind": "selection_checks", "checks": ck,
                             "words": "the selection failed " + ", ".join(ck["failing"])}, wait=wait)
            c = cadence(bid, now)
            events.emit("supervisor", WORDS["not_due"].format(date=_date(c.get("next_due_at")), cadence=c["state"]),
                        business_id=bid, data={"portfolio_review": None, "cadence": c["state"],
                                               "next_due_at": c.get("next_due_at")})
            return "release"
        return _open(db.business(bid) or b, f, m, d, wait=wait)
    except Exception as e:
        _error(bid, "the hand-off could not be gated: the portfolio goes to Execute", e)
        try:
            g = _gate(db.business(bid)) if bid else None
            if g and g.get("fit") == (f or {}).get("id"):
                _clear_gate(bid, g)
                _reason_clear(bid, g)
            r = _gate_row((f or {}).get("id"))
            kept = int(((db.business(bid) or {}).get("meta") or {}).get("first_menu_expiries") or 0)
            if r and _claim(r["id"], "released_unreviewed", ("reviewing",), kept_expiries=kept):
                _finalize_idle(r["id"], WORDS["gate_error"].format(err=f"{type(e).__name__}: {e}"[:300]))
        except Exception:
            pass
        return "release"


def _again(b: dict, f: dict, m: dict | None, row: dict, *, wait: bool = False) -> str:
    if row["mode"] != "gate" or row["action"] in RELEASED:
        return "release"
    bid = b["id"]
    b = _ensure_fit_stage(b, f)
    mid = (m or {}).get("id") or row["menu_id"] or f.get("menu_id")
    meta = _meta(row)
    g = {"state": "held" if row["action"] == "held" else "reviewing", "review": row["id"], "fit": f["id"],
         "menu": mid, "seq": row["menu_seq"], "at": time.time(), "kind": meta.get("kind"), "fix_pending": False,
         "fix_run": meta.get("fix_run"), "loop": False}
    old = _gate(db.business(bid)) or {}
    if row["action"] == "held" and old.get("fit") == f["id"] and old.get("review") == row["id"]:
        g.update({k: old[k] for k in ("loop", "wait", "stalled", "held_at", "fingerprint", "fix_pending", "notified",
                                      "tell", "fix_pending_at", "fix_steer", "fix_said", "fix_words") if k in old})
    _new_gate(bid, g)
    if row["action"] == "held":
        _reason(bid, WORDS["held_reason"].format(seq=_seq(row), summary=_summary(row, 200)))
        _told(bid)
        return "reviewing"
    if row["action"] != "reviewing" and not _claim(row["id"], "reviewing", (row["action"],)):
        _clear_gate(bid, g)
        return "release"
    _reason(bid, WORDS["reviewing"].format(seq=_seq(row)))
    if row["status"] != "running":
        act(row["id"])
    _told(bid)
    return "reviewing"


def _open(b: dict, f: dict, m: dict | None, d: dict, *, wait: bool = False) -> str:
    bid = b["id"]
    b = _ensure_fit_stage(b, f)
    mid = (m or {}).get("id") or f.get("menu_id")
    seq = _int((m or {}).get("seq"))
    g = {"state": "reviewing", "review": None, "fit": f["id"], "menu": mid, "seq": seq, "at": time.time(),
         "kind": d["kind"], "fix_pending": False, "fix_run": None, "loop": False}
    _new_gate(bid, g)
    now = _now()
    try:
        rid = db.insert("portfolio_reviews", {
            "business_id": bid, "menu_id": mid, "menu_seq": seq, "fit_id": f["id"], "mode": "gate",
            "status": "running", "started_at": now, "deadline": time.time() + GATE_REVIEW_S, "action": "reviewing",
            **({"checks": db.jdump(d["checks"])} if d.get("checks") else {}),
            "meta": db.jdump({"boot": BOOT, "kind": d["kind"], "due_words": d["words"], "basis": d.get("basis"),
                              "resumes": 0})})
    except Exception:
        row = _gate_row(f["id"])
        if not row:
            raise
        _set_gate(bid, review=row["id"])
        return "reviewing"
    _set_gate(bid, review=rid)
    _reason(bid, WORDS["reviewing"].format(seq=seq if seq is not None else "?"))
    events.emit("supervisor", WORDS["start_event"].format(rid=rid, seq=seq if seq is not None else "?",
                                                          why=d["words"]),
                business_id=bid, data={"portfolio_review": rid, "kind": d["kind"], "changed": d.get("changed")})
    _told(bid)
    if wait or SYNC:
        _run(rid)
        act(rid)
    else:
        threading.Thread(target=_run, args=(rid,), daemon=True, name=f"portfolio-review-{rid}").start()
    return "reviewing"



def _busy(b: dict) -> bool:
    from . import orchestrator
    return b["status"] in orchestrator.HELD or bool(orchestrator.main_active(b["id"])) or \
        orchestrator.deciding(b["id"]) or orchestrator.instrument_stopped(b)


def _lines_capital(r: dict) -> tuple[int, float | None, float | None]:
    ck = _js(r.get("checks"))
    n = _int(ck.get("n_selected"))
    forecast = _num(ck.get("forecast")) if ck.get("forecast") is not None else None
    capital = _num(ck.get("capital"))
    if n is None or forecast is None or capital is None:
        try:
            from . import menus, p34
            f = db.q1("SELECT * FROM fits WHERE id=?", (r.get("fit_id"),)) if r.get("fit_id") else None
            if f:
                sel = p34.selection(f)
                n = int(sel.get("n_selected") or 0) if n is None else n
                if forecast is None:
                    forecast = _num(sel.get("predicted_profit_sum"))
                if capital is None and "capital" not in ck:
                    bid = r.get("business_id") or f.get("business_id")
                    mid = r.get("menu_id") or f.get("menu_id")
                    capital = portfolio_capital(db.business(bid) if bid else None, f,
                                                menus.get(mid) if mid else None)
        except Exception as e:
            _error(r.get("business_id"), "the portfolio's lines and capital", e)
    return int(n or 0), capital, forecast


def act(rid: Any) -> str:
    """THE actor of a gate review's verdict — the sweep's, the inline verdict's (SYNC), gate()'s for a fit handed on again; idempotent (the row's `action` claimed from 'reviewing')."""
    from . import menus, orchestrator
    r = _get(rid)
    if not r or r["mode"] != "gate" or r["action"] != "reviewing" or r["status"] == "running":
        return "nothing"
    rid, bid = r["id"], r["business_id"]
    b = db.business(bid)
    if not b:
        _claim(rid, "superseded", ("reviewing",))
        return "superseded"
    if _meta(r).get("again"):
        said = _hold_again(b, r)
        if said:
            return said
        b = db.business(bid) or b
    g = _gate(b)
    if not g or g.get("state") not in GATE_STATES:
        g = {"state": "reviewing", "review": rid, "fit": r["fit_id"], "menu": r["menu_id"], "seq": r["menu_seq"],
             "at": time.time(), "kind": _meta(r).get("kind"), "fix_pending": False, "fix_run": None, "loop": False}
        if _stale(b, g) is None:
            _new_gate(bid, g)
    elif g.get("fit") != r["fit_id"] or g.get("review") not in (None, rid):
        if _claim(rid, "superseded", ("reviewing",)):
            events.emit("supervisor", WORDS["ended_event"]["superseded"].format(
                rid=rid, seq=_seq(r), why=WORDS["ended_why"]["other"]), business_id=bid)
            _told(bid)
        return "superseded"
    elif g.get("review") is None:
        _set_gate(bid, review=rid)
        g = {**g, "review": rid}
    stale = _stale(b, g)
    if stale:
        if stale[0] == "expired" and _expire_gate_menu(bid, b):
            b = db.business(bid) or b
        _end(b, g, *stale)
        if _claim(rid, stale[0], ("reviewing",)):
            _told(bid)
        return stale[0]
    if _busy(b):
        return "wait"
    f = db.q1("SELECT * FROM fits WHERE id=?", (r["fit_id"],))
    m = menus.get(r["menu_id"]) if r["menu_id"] else None
    seq = _seq(r, g)
    lowered = _lowered(r)
    if r["verdict"] != "critical" or lowered:
        action = "released" if r["model_verdict"] else "released_unreviewed"
        kept = {"kept_expiries": int(b["meta"].get("first_menu_expiries") or 0)} \
            if action == "released_unreviewed" else {}
        where = " AND ".join(([] if lowered else ["verdict IS NOT 'critical'"]) +
                             (["model_verdict IS NULL"] if action == "released_unreviewed" else []))
        if not _claim(rid, action, ("reviewing",), where=where, **kept, **({"lowered": mode()} if lowered else {})):
            return "nothing"
        _set_gate(bid, state="handing_off", review=rid)
        _reason_clear(bid, g)
        verdict = WORDS["verdict"].get(r["verdict"] or "not_reviewed", r["verdict"]) + \
            ("" if r["model_verdict"] else f" ({WORDS['verdict']['not_reviewed']})")
        events.emit("supervisor", (WORDS["released_mode"].format(rid=rid, seq=seq, verdict=verdict, mode=mode())
                                   if lowered else WORDS["released_event"].format(rid=rid, seq=seq, verdict=verdict)),
                    business_id=bid, data={"portfolio_review": rid, "action": action, "mode": mode()})
        _told(bid)
        orchestrator.handoff_selection(db.business(bid) or b, f or {"id": r["fit_id"]}, m)
        _clear_gate(bid, g)
        _told(bid)
        _again_owed(bid, rid)
        return action
    if not _claim(rid, "held", ("reviewing",), held_at=time.time()):
        return "nothing"
    mark = _held_mark(bid, r, b)
    wait = mark["wait"]
    _set_gate(bid, state="held", review=rid, held_at=time.time(), notified=False, **mark)
    _reason(bid, WORDS["held_reason"].format(seq=seq, summary=_summary(r, 200)))
    _tell_held(bid, r)
    if not wait:
        queue_fix(db.business(bid) or b, _get(rid) or r)
    _told(bid)
    return "held"


_ACTED = ("(action IN ('held','released_by_member') OR (json_valid(meta) AND json_extract(meta, '$.held_at') IS NOT "
          "NULL) OR (verdict IS NOT NULL AND action IN ('released','released_unreviewed')))")


def _held_mark(bid: str, r: dict, b: dict) -> dict:
    """What a hold does and says (the gate's fields: fingerprint, loop, wait, fix_pending/_at, tell) — act()'s and the sweep's take-up of a hold a restart cut after its claim: the same decision either way."""
    from . import flags
    meta = _meta(r)
    rid, seq = r["id"], _seq(r, _gate(db.business(bid)))
    fp = meta.get("fingerprint") or fingerprint(_js(r.get("checks")), _js(r.get("answer")), meta)
    rework = _num(((meta.get("basis") or {}).get("parts") or {}).get("rework_at")) or 0.0
    prev = db.q1("SELECT id, business_id, verdict, action, started_at, meta FROM portfolio_reviews WHERE business_id=? "
                 f"AND mode='gate' AND id<? AND started_at>? AND {_ACTED} ORDER BY id DESC LIMIT 1", (bid, rid, rework))
    asked = bool(prev and db.q1("SELECT 1 FROM portfolio_reviews WHERE business_id=? AND mode='gate' AND id>=? AND "
                                "id<? AND json_valid(meta) AND json_extract(meta, '$.retry_asked') LIMIT 1",
                                (bid, prev["id"], rid)))
    same = bool(fp and prev and _meta(prev).get("fingerprint") == fp) and not asked
    carried = same and _unanswered_loop(prev)
    loop = same and (carried or _fixed_hold(bid, prev, r))
    streak = [] if loop or asked else _fixed_streak(bid, r)
    summary = _summary(r)
    if streak:
        wait = WORDS["loop_reason_fixes"].format(fixes=len(streak))
    elif loop:
        wait = WORDS["loop_reason"]
    else:
        wait = None
    n, capital, _fc = _lines_capital(r)
    cur = db.business(bid) or b
    run_off = cur["stage"] in flags.RUN_STAGES and not flags.run_on(cur)
    key = "notify_held_fixes" if streak else "notify_held_loop" if loop else \
        ("notify_held_run_off_member" if cur["status"] == "needs_user" else "notify_held_run_off") if run_off else \
        "notify_held_member" if cur["status"] == "needs_user" else \
        "notify_held"
    note = WORDS[key].format(name=b["name"], seq=seq, n=n, capital=_capital_words(capital), summary=summary,
                             fixes=len(streak))
    body = None
    if streak:
        body = WORDS["loop_body_fixes"].format(rid=rid, seq=seq, fixes=len(streak), summary=summary,
                                               rows=", #".join(str(x) for x in reversed(streak)))
    elif loop:
        body = WORDS["loop_body_carried" if carried else "loop_body"].format(rid=rid, seq=seq, prev=prev["id"],
                                                                             summary=summary)
    _claim_meta(rid, loop=bool(wait))
    now = time.time()
    return {"fingerprint": fp, "loop": bool(wait), "wait": wait, "fix_pending": not wait,
            "fix_pending_at": None if wait else now, "fix_steer": None, "tell": {"note": note, "body": body}}


def _unanswered_loop(row: dict | None) -> bool:
    meta = _meta(row)
    if not (row and meta.get("loop") and row.get("action") == "expired") or meta.get("retry_asked"):
        return False
    return not db.q1("SELECT 1 FROM tasks WHERE business_id=? AND list='question' AND title=? AND status='answered' "
                     "AND created_at>=? AND created_at<=? AND LOWER(TRIM(COALESCE(answer,''))) NOT LIKE 'pause%' "
                     "LIMIT 1", (row.get("business_id"), WORDS["loop_title"], float(row.get("started_at") or 0),
                                 float(meta.get("act_at") or time.time())))


def _capital_words(v: Any) -> str:
    return WORDS["capital_unknown"] if _num(v) is None else _money(v)


def _tell_held(bid: str, r: dict) -> None:
    from . import orchestrator
    b = db.business(bid)
    g = _gate(b) or {}
    if not b or g.get("state") != "held":
        return
    tell = g.get("tell") if isinstance(g.get("tell"), dict) else {}
    note = tell.get("note")
    if not note:
        n, capital, _fc = _lines_capital(r)
        note = WORDS["notify_held"].format(name=b["name"], seq=_seq(r, g), n=n, capital=_capital_words(capital),
                                           summary=_summary(r))
    db.notify(bid, "warn", note)
    if g.get("wait"):
        if b["status"] not in orchestrator.HELD:
            orchestrator.set_status(bid, "needs_user", g["wait"])
        orchestrator.ask_own(bid, WORDS["loop_title"], body=tell.get("body") or _summary(r),
                             options=list(WORDS["loop_options"]))
    _set_gate(bid, notified=True, tell=None)


def _fix_ran(run: dict | None) -> bool:
    if not run or run.get("status") not in ("done", "failed") or not run.get("started_at"):
        return False
    if run.get("signal"):
        return True
    meta = _js(run.get("meta"))
    return not any(meta.get(k) for k in ("upstream_error", "budget_error", "plan_error", "paced_error",
                                         "model_refused", "agent_problem"))


def _is_fix(run: dict | None, rid: Any) -> bool:
    """`run` is a fix run of review `rid` (_fix_runs' rule: its mark, or the fix's title or a continuation of it)."""
    if not run:
        return False
    title = str(run.get("title") or "")
    return _js(run.get("meta")).get("portfolio_fix") == rid or title == WORDS["fix_title"] or \
        title.startswith(WORDS["fix_title"] + " · ")


def _fix_park(b: dict | None, rid: Any, g: dict | None) -> dict | None:
    try:
        from . import orchestrator
        if not b or b.get("status") != "needs_user":
            return None
        last = orchestrator.last_main(b["id"])
        made = float((last or {}).get("created_at") or 0)
        since = float((g or {}).get("held_at") or (g or {}).get("at") or 0) - 1
        if last and last.get("status") not in ("queued", "running") and made >= since and \
                float((b.get("meta") or {}).get("status_at") or 0) >= made and _fix_line(b["id"], last, rid, since):
            return last
        return None
    except Exception as e:
        _error((b or {}).get("id"), "reading the fix robot's park", e)
        return None


def _fix_line(bid: str, run: dict, rid: Any, since: float) -> bool:
    from . import senior

    def called(x: dict) -> bool:
        return bool(senior.fix_of(x)) or " · after the senior fix" in str(x.get("title") or "")
    if _is_fix(run, rid):
        return True
    if not called(run):
        return False
    for x in db.q("SELECT id, title, meta FROM runs WHERE business_id=? AND kind='main' AND id!=? AND created_at>=? "
                  "AND created_at<=? ORDER BY created_at DESC LIMIT 8",
                  (bid, run["id"], float(since), float(run.get("created_at") or 0))):
        if _is_fix(x, rid):
            return True
        if not called(x):
            return False
    return False


def _fix_runs(bid: str, rid: Any, since: float, until: float) -> list[dict]:
    return db.q("SELECT id, status, signal, meta, created_at, started_at FROM runs WHERE business_id=? AND kind='main' "
                "AND created_at>=? AND created_at<=? AND (title=? OR title LIKE ? OR CASE WHEN json_valid(meta) THEN "
                "json_extract(meta, '$.portfolio_fix') END = ?) ORDER BY created_at DESC",
                (bid, float(since), float(until), WORDS["fix_title"], WORDS["fix_title"] + " · %", int(rid or 0)))


def _fixed_hold(bid: str, row: dict | None, nxt: dict) -> bool:
    if not row or row.get("verdict") != "critical" or row.get("action") == "released_by_member":
        return False
    return any(_fix_ran(x) for x in _fix_runs(bid, row.get("id"), float(row.get("started_at") or 0) - 1,
                                              float(nxt.get("started_at") or time.time())))


def _fixed_streak(bid: str, r: dict) -> list[int]:
    rework = _num(((_meta(r).get("basis") or {}).get("parts") or {}).get("rework_at")) or 0.0
    rows = db.q("SELECT id, business_id, verdict, action, started_at, meta FROM portfolio_reviews WHERE business_id=? "
                f"AND mode='gate' AND id<? AND started_at>? AND {_ACTED} ORDER BY id DESC LIMIT ?",
                (bid, r["id"], rework, LOOP_FIXES * 3))
    nxt, streak = r, []
    for x in rows:
        if _fixed_hold(bid, x, nxt):
            streak.append(x["id"])
            nxt = x
            if len(streak) >= LOOP_FIXES:
                return streak
        elif not _unanswered_loop(x):
            return []
    return []


def fingerprint(ck: dict | None, answer: dict | None, meta: dict | None) -> str:
    ids = {str(c).upper() for c in (ck or {}).get("failing") or []}
    for x in _findings_of(answer):
        if str(x.get("severity") or "").lower() == "critical":
            ids |= {c.upper() for c in _checks_of(x.get("checks"))}
    return _sha16({"checks": sorted(ids),
                   "labelling": (((meta or {}).get("basis") or {}).get("parts") or {}).get("labelling")})



def _summary(r: dict | None, limit: int = 600) -> str:
    """The review's summary — the model's, else the app's failing checks in words, else the verdict."""
    r = r or {}
    s = " ".join(str(_js(r.get("answer")).get("summary") or "").split())
    if not s:
        fl = _js(r.get("checks")).get("failing") or []
        s = (WORDS["summary_floor"].format(checks="; ".join(WORDS["floor_findings"].get(c, c) for c in fl)) if fl
             else WORDS["verdict"].get(r.get("verdict") or "not_reviewed", str(r.get("verdict")))
             + (f" ({r['why']})" if r.get("why") else ""))
    return s if len(s) <= limit else s[:limit - 1].rstrip() + "…"


def _floor_evidence(ck: dict, c: str) -> str:
    if c == "P3":
        return ", ".join(f"{x['key']} selects {x['qty']:g} below the offered minimum {x['minimum']:g}"
                         for x in ((ck.get("p3") or {}).get("below_minimum") or [])[:LINES_SHOWN])
    if c == "P1":
        p = ck.get("p1") or {}
        excess = [f"{r['key']} forecast {r['forecast']} exceeds {r['ceiling']}" for r in p.get("rows") or []
                  if r.get("over")]
        if excess:
            return ", ".join(excess[:5])
        return f"{p.get('over')} of {p.get('lines')} measured lines above qty × (ask − cost − fees). " + _ceiling_words(p)
    code = {"A1": "ceiling_breach", "A2": "sale_outlier"}.get(c)
    for x in (ck.get("p4") or {}).get("findings") or []:
        if isinstance(x, dict) and x.get("code") == code:
            return str(x.get("text") or "")[:600]
    return WORDS["floor_findings"].get(c, c)


def _findings_of(ans: Any) -> list[dict]:
    fs = ans.get("findings") if isinstance(ans, dict) else None
    return [x for x in fs if isinstance(x, dict)] if isinstance(fs, list) else []


def _checks_of(c: Any) -> list[str]:
    if isinstance(c, str):
        return [c]
    if not isinstance(c, list):
        return []
    return [str(y) for y in c if isinstance(y, (str, int, float)) and not isinstance(y, bool)]


def _floor_fix(c: str) -> dict:
    """Correct a measured contradiction on this selection."""
    if c == "P3":
        return {"fix": "Verify the applicable minimum and units against the source for the selected offer.",
                "acceptance": "Each proposed order meets the confirmed minimum or is withheld as infeasible."}
    if c == "P1":
        return {"fix": "Verify the selected quantity, fees and exit rule against the original quote.",
                "acceptance": "Recompute the ceiling for that quantity and identify the source of the excess."}
    return {"fix": "Reproduce flagged outcomes from the original observations and the declared pricing rule.",
            "acceptance": "Reconcile quantities, timing, gross receipts and costs. Preserve unconfirmed outcomes."}


def _findings(r: dict | None, n: int = FINDINGS_SHOWN) -> list[dict]:
    out = []
    for x in _findings_of(_js((r or {}).get("answer"))):
        out.append({"id": str(x.get("id") or ""), "area": str(x.get("area") or ""),
                    "severity": str(x.get("severity") or "").lower(),
                    "checks": _checks_of(x.get("checks"))[:8],
                    "evidence": str(x.get("evidence") or "")[:600], "fix": str(x.get("fix") or "")[:400],
                    "acceptance": str(x.get("acceptance") or "")[:300]})
    rank = {"critical": 0, "concern": 1, "concerns": 1, "note": 2}
    out.sort(key=lambda x: rank.get(x["severity"], 3))
    judged = any(x["severity"] == "critical" for x in out)
    ck = _js((r or {}).get("checks"))
    floor = [] if judged else [c for c in ck.get("failing") or [] if c in ("P1", "P3")]
    if floor:
        out = [{"id": c, "area": "the app's checks", "severity": "critical", "checks": [c],
                "evidence": _floor_evidence(ck, c), **_floor_fix(c)} for c in floor] + out
    return out[:n]


def fix_prompt(row: dict, b: dict, steer: str | None = None) -> str:
    from . import prompts
    parts = [prompts.read_first("memory/MEMORY.md", "business_description.md"), "",
             WORDS["fix_head"].format(rid=row["id"], seq=_seq(row))] + _fix_context(row)
    return "\n".join(parts) + "\n" + (prompts._steer(steer) if steer else "")


def switch_fix(b: dict, run: dict | None) -> tuple[str, dict] | None:
    try:
        g = _gate(db.business(b["id"]) or b) or {}
        row = _get(g.get("review")) if g.get("state") == "held" else None
        if not row or not _is_fix(run, row["id"]):
            return None
        return fix_prompt(row, b, g.get("fix_words")), {"portfolio_fix": row["id"]}
    except Exception as e:
        _error((b or {}).get("id"), "the fix carried to the new agent", e)
        return None


def _fix_context(row: dict, rules: tuple = tuple(range(6))) -> list[str]:
    """Build repair authority from this fit's measurements, including on retries of older reviews."""
    rid = row["id"]
    ck = _js(row.get("checks"))
    parts = ["", f"Review #{rid}, fit {row.get('fit_id') or 'unknown'}. Recheck the cited facts on this input.",
             "Correct only a reproduced error. Keep the member's approved rules, thresholds and risk settings. "
             "Escalate policy choices or an unexplained hold to the member. Never invent fills, losses, owners, "
             "observed-sale quotas or exclusions to pass a check.",
             "A later disappearance of the original or a buyer-equivalent listing can itself support a simulated "
             "resale. Preserve same-venue openings. An unplaced proposal has no realized result. A repeated key "
             "alone warrants no ban. Check actual orders and inventory before treating it as a duplicate."]
    failures = [c for c in ck.get("failing") or [] if c in ("P1", "P3")]
    for finding in _findings_of(_js(row.get("answer"))):
        if str(finding.get("severity") or "").lower() == "critical":
            failures.extend(_grounded(finding, ck))
    for c in dict.fromkeys(failures):
        action = _floor_fix(c)
        parts.append(WORDS["fix_finding"].format(
            id=c, severity="critical", area="the app's checks", checks=c,
            evidence=_floor_evidence(ck, c), fix=" — fix: " + action["fix"],
            acceptance=" — acceptance: " + action["acceptance"]))
    if not failures:
        parts.append("No actionable measurement is available. Verify the facts before making any change.")
    parts += ["", "\n".join([WORDS["fix_rules_head"]] + [f"{i}. {WORDS['fix_rules'][k].format(rid=rid)}"
                                                         for i, k in enumerate(rules, 1)])]
    return parts


def _fix_run_since(bid: str, since: float, skip: tuple = ()) -> str | None:
    for r in db.q("SELECT id FROM runs WHERE business_id=? AND kind='main' AND title=? AND created_at>=? "
                  "ORDER BY created_at DESC LIMIT 5", (bid, WORDS["fix_title"], float(since or 0))):
        if r["id"] not in skip:
            return r["id"]
    return None


def _pending(steer: str | None = None, g: dict | None = None) -> dict:
    return {"fix_pending": True, "fix_pending_at": time.time(),
            "fix_steer": steer if steer else (g or {}).get("fix_steer"), "stalled": None}


def _fix_answer(bid: str, g: dict) -> str | None:
    try:
        fr = db.q1("SELECT created_at FROM runs WHERE id=?", (g["fix_run"],)) if g.get("fix_run") else None
        since = float((fr or {}).get("created_at") or g.get("held_at") or 0)
        t = db.q1("SELECT answer FROM tasks WHERE business_id=? AND list='question' AND status='answered' AND title IN "
                  "(?, ?) AND updated_at>=? AND LOWER(TRIM(COALESCE(answer,''))) NOT LIKE 'pause%' AND "
                  f"LOWER(TRIM(COALESCE(answer,''))) NOT IN ({','.join('?' * len(WORDS['loop_options']))}) "
                  "ORDER BY updated_at DESC LIMIT 1",
                  (bid, WORDS["loop_title"], WORDS["stall_title"], since,
                   *[x.lower() for x in WORDS["loop_options"]]))
        return (str((t or {}).get("answer") or "").strip()) or None
    except Exception as e:
        _error(bid, "the member's answer for the fix", e)
        return None


def queue_fix(b: dict, row: dict, steer: str | None = None) -> str | None:
    bid = b["id"]
    try:
        from . import flags, orchestrator
        cur = db.business(bid) or b
        off = cur["stage"] in flags.RUN_STAGES and not flags.run_on(cur)
        if off or cur["status"] == "needs_user":
            g = _gate(cur) or {}
            _set_gate(bid, fix_said=True, **_pending(steer, g))
            if not g.get("fix_said"):
                events.emit("supervisor", WORDS[("fix_waits_run_member" if cur["status"] == "needs_user" else
                                   "fix_waits_run") if off else "fix_waits_member"].format(rid=row["id"]),
                            business_id=bid)
            return None
        run_id, created = orchestrator._queue_main(cur, fix_prompt(row, b, steer),
                                                   title=WORDS["fix_title"], meta={"portfolio_fix": row["id"]})
        if not created and _is_fix(db.q1("SELECT title, meta FROM runs WHERE id=?", (run_id,)) if run_id else None,
                                   row["id"]):
            return run_id
        if not created:
            g = _gate(db.business(bid)) or {}
            _set_gate(bid, fix_said=True, **_pending(steer, g))
            if not g.get("fix_said"):
                events.emit("supervisor", WORDS["fix_waits"].format(rid=row["id"]), business_id=bid)
            return None
        _set_gate(bid, fix_pending=False, fix_said=False, fix_run=run_id, fix_pending_at=None, fix_steer=None,
                  stalled=None, fix_words=steer or _fix_answer(bid, _gate(cur) or {}))
        _claim_meta(row["id"], fix_run=run_id)
        events.emit("supervisor", WORDS["fix_queued"].format(rid=row["id"], seq=_seq(row)), business_id=bid,
                    run_id=run_id, data={"portfolio_review": row["id"]})
        return run_id
    except Exception as e:
        _error(bid, "queueing the robot's fix", e)
        _set_gate(bid, **_pending(steer, _gate(db.business(bid))))
        return None


def _claim_meta(rid: Any, **kv: Any) -> None:
    """Stamp keys into a row's meta (one UPDATE, the action untouched)."""
    expr = "CASE WHEN json_valid(meta) THEN meta ELSE '{}' END"
    args: list[Any] = []
    for k, v in kv.items():
        expr = f"json_set({expr}, '$.{k}', ?)"
        args.append(v)
    db.x(f"UPDATE portfolio_reviews SET meta={expr} WHERE id=?", (*args, int(rid)))


def on_continue(b: dict, steer: str | None = None, who: str = "") -> bool:
    bid = (b or {}).get("id")
    try:
        from . import orchestrator
        cur = db.business(bid) or b
        g = _gate(cur)
        if not g or g.get("state") not in GATE_STATES:
            return bool(_cut_again(cur))
        if g["state"] == "reviewing":
            return True
        row = _get(g.get("review")) or _gate_row(g.get("fit"))
        if g.get("loop") or g.get("wait") or g.get("stalled"):
            _set_gate(bid, loop=False, wait=None)
            _dismiss_loop(bid)
            if row and _meta(row).get("loop"):
                _claim_meta(row["id"], loop=False)
        if cur["status"] == "running" and g.get("reason"):
            _reason(bid, g["reason"])
        active = orchestrator.main_active(bid)
        if row and not active:
            queue_fix(db.business(bid) or cur, row, steer or g.get("fix_steer"))
        elif row and not _is_fix(active, row["id"]):
            _set_gate(bid, **_pending(steer, g))
        _told(bid)
        return True
    except Exception as e:
        _error(bid, "going on while it holds", e)
        return False


def stale_fix(b: dict | None, run: dict | None) -> bool:
    try:
        if not b or not run:
            return False
        cur = db.business(b["id"]) or b
        if run.get("stage") and run.get("stage") != cur.get("stage"):
            return True
        rid = _js(run.get("meta")).get("portfolio_fix")
        if not rid:
            return False
        g = _gate(cur)
        return not g or g.get("review") != rid or not holds(cur)
    except Exception as e:
        _error((b or {}).get("id"), "whether its stopped run is still worth resuming", e)
        return False


def released_fix(run: dict | None) -> bool:
    try:
        if not run:
            return False
        rid = _js(run.get("meta")).get("portfolio_fix")
        if rid and (_get(rid) or {}).get("action") == "released_by_member":
            return True
        bid = run.get("business_id")
        r = db.q1("SELECT * FROM portfolio_reviews WHERE business_id=? AND mode='gate' ORDER BY id DESC LIMIT 1",
                  (bid,)) if bid else None
        if not r or r.get("action") != "released_by_member" or (run.get("kind") or "main") != "main":
            return False
        meta = _meta(r)
        since = float(meta.get("held_at") or r.get("started_at") or 0) - 1
        if not since <= float(run.get("created_at") or 0) <= float(meta.get("released_at") or time.time()):
            return False
        left = bool(run.get("stage")) and run.get("stage") != (db.business(bid) or {}).get("stage")
        return left or _fix_line(bid, run, r["id"], since)
    except Exception as e:
        _error((run or {}).get("business_id"), "whether its fix's hold was released", e)
        return False


FIX_MOVES = ("menu_reassemble", "menu_no_trade", "menu_fail")


def command_refusal(cmd: str, body: dict, ctx: dict) -> str | None:
    if cmd not in FIX_MOVES or not ctx.get("run_id"):
        return None
    try:
        run = db.q1("SELECT * FROM runs WHERE id=?", (ctx["run_id"],))
    except Exception as e:
        _error(ctx.get("business_id"), "reading the robot's run", e)
        return None
    return WORDS["fix_move_released"] if released_fix(run) else None


GATE_REASONS = tuple(WORDS[k].split("{", 1)[0] for k in ("reviewing", "held_reason", "waiting_reason"))


def restored_reason(bid: str, status: str, saved: str) -> str:
    try:
        if status != "running" or not saved or not str(saved).startswith(GATE_REASONS):
            return saved
        from . import orchestrator
        b = db.business(bid)
        g = _gate(b)
        if g and g.get("reason") and holds(b, settle=False):
            return orchestrator.reason_words(orchestrator._reason_safe(g["reason"]))
        return ""
    except Exception as e:
        _error(bid, "the status reason its pause brings back", e)
        return saved



def sweep() -> None:
    global _swept_boot
    if _swept_boot != BOOT:
        try:
            _end_leftovers()
            _swept_boot = BOOT
        except Exception as e:
            _error(None, "the sweep's leftovers of an earlier run", e)
    try:
        rows = db.q("SELECT id, business_id, fit_id, menu_id, menu_seq, mode, status, deadline, action, meta FROM "
                    "portfolio_reviews WHERE mode='gate' AND action='reviewing' ORDER BY id")
    except Exception as e:
        _error(None, "the sweep", e)
        return
    for r in rows:
        try:
            _sweep_row(r)
        except Exception as e:
            _error(r["business_id"], f"review #{r['id']}", e)
    try:
        from . import codex_runner
        for r in db.q("SELECT id, business_id, fit_id, menu_id, menu_seq, started_at, meta FROM portfolio_reviews "
                      "WHERE mode='gate' AND json_valid(meta) AND json_extract(meta, '$.late_verdict')='critical' AND "
                      "json_extract(meta, '$.late_at')>=?", (time.time() - LATE_MARK_S,)):
            if codex_runner.claim(*_mark_late(r["id"], r)):
                events.state(r["business_id"], "trades")
            if _meta(r).get("again_owed"):
                _again_owed(r["business_id"], r["id"])
    except Exception as e:
        _error(None, "the sweep's late marks", e)
    try:
        gates = db.q("SELECT id FROM businesses WHERE status!='archived' AND CASE WHEN json_valid(meta) THEN "
                     "json_extract(meta, '$.portfolio_gate.state') END IS NOT NULL")
    except Exception as e:
        _error(None, "the sweep's gates", e)
        return
    for x in gates:
        try:
            _sweep_gate(x["id"])
        except Exception as e:
            _error(x["id"], "the sweep of its gate", e)


_swept_boot: float | None = None


def _end_leftovers() -> None:
    now = time.time()
    for r in db.q("SELECT id, meta FROM portfolio_reviews WHERE mode!='gate' AND status='running'"):
        if _meta(r).get("boot") != BOOT:
            db.x("UPDATE portfolio_reviews SET status='interrupted', ended_at=?, why=? WHERE id=? AND status='running'",
                 (now, WORDS["interrupted"], r["id"]))
    for r in db.q("SELECT id, meta FROM portfolio_reviews WHERE mode='gate' AND action IN ('superseded','expired') "
                  "AND status='running'"):
        if _meta(r).get("boot") != BOOT:
            _finalize_idle(r["id"], WORDS["stale_cut"])


def _no_rerun(r: dict) -> str | None:
    b = db.business(r["business_id"])
    if not b:
        return "stale"
    g = _gate(b)
    if g and g.get("state") in GATE_STATES:
        if g.get("fit") != r["fit_id"] or g.get("review") not in (None, r["id"]):
            return "stale"
    else:
        g = {"fit": r["fit_id"], "menu": r["menu_id"]}
    if _stale(b, g) is not None:
        return "stale"
    return "archived" if b["status"] == "archived" else None


def _finalize_idle(rid: int, why: str) -> bool:
    from . import codex_runner
    if not codex_runner.claim("UPDATE portfolio_reviews SET status='interrupted', ended_at=?, why=? WHERE id=? AND "
                              "status='running'", (time.time(), why[:500], int(rid))):
        return False
    r = _get(rid) or {}
    try:
        events.state(r.get("business_id"), "portfolio_review")
    except Exception:
        pass
    return True


def _sweep_row(r: dict) -> None:
    from . import codex_runner
    rid, meta, now = r["id"], _meta(r), time.time()
    if r["status"] == "running" and (meta.get("waiting") or meta.get("boot") != BOOT):
        no = _no_rerun(r)
        if no == "stale":
            _expire_gate_menu(r["business_id"], db.business(r["business_id"]))
            _finalize_idle(rid, WORDS["stale_cut"])
            act(rid)
            return
        if no == "archived":
            return
        if not enabled() or mode() != "gate":
            _finalize_floor(rid, "interrupted", WORDS["review_off"] if not enabled() else
                            WORDS["review_lowered"].format(mode=mode()))
            act(rid)
            return
    if r["status"] == "running":
        if meta.get("waiting"):
            if now < float(meta.get("retry_at") or 0) or _model_blocked(r["business_id"]):
                return
            from . import orchestrator
            if (db.business(r["business_id"]) or {}).get("status") in orchestrator.HELD:
                return
            new = {k: v for k, v in meta.items() if k not in ("waiting", "retry_at")}
            new.update(boot=BOOT, rerun_at=now)
            if not codex_runner.claim("UPDATE portfolio_reviews SET meta=?, deadline=? WHERE id=? AND status='running' "
                                      "AND action='reviewing' AND meta=?",
                                      (db.jdump(new), now + GATE_REVIEW_S, rid, r["meta"])):
                return
            g = _gate(db.business(r["business_id"])) or {}
            if g.get("review") == rid and g.get("state") == "reviewing":
                _reason(r["business_id"], WORDS["reviewing"].format(seq=_seq(r, g)))
            _told(r["business_id"])
            if not SYNC:
                threading.Thread(target=_run, args=(rid,), daemon=True, name=f"portfolio-review-{rid}").start()
                return
            _run(rid)
        elif meta.get("boot") != BOOT:
            n = int(meta.get("resumes") or 0)
            if n >= MAX_RESUMES:
                _finalize_floor(rid, "interrupted", WORDS["cut"].format(n=n + 1))
            else:
                new = {**meta, "boot": BOOT, "resumes": n + 1, "resumed_at": now}
                if not codex_runner.claim("UPDATE portfolio_reviews SET meta=?, deadline=? WHERE id=? AND "
                                          "status='running' AND meta=?",
                                          (db.jdump(new), now + GATE_REVIEW_S, rid, r["meta"])):
                    return
                events.emit("supervisor", f"Portfolio review #{rid}: {WORDS['interrupted']} — it runs again "
                                          f"({n + 1} of {MAX_RESUMES})", business_id=r["business_id"])
                if not SYNC:
                    threading.Thread(target=_run, args=(rid,), daemon=True, name=f"portfolio-review-{rid}").start()
                    return
                _run(rid)
        elif now > float(r["deadline"] or 0) + OVERDUE_GRACE_S:
            _finalize_floor(rid, "interrupted", WORDS["overdue"].format(left=_dur(now - float(r["deadline"] or 0))))
        else:
            return
    _expire_gate_menu(r["business_id"], db.business(r["business_id"]))
    act(rid)


def hand_on(b: dict | None) -> bool:
    bid = (b or {}).get("id")
    handing = False
    try:
        cur = db.business(bid) if bid else None
        g = _gate(cur) or {}
        own = (_get(g.get("review")) if g.get("review") else _gate_row(g.get("fit"))) if g.get("state") else None
        handing = g.get("state") == "handing_off" or (g.get("state") in GATE_STATES and bool(own) and
                                                      own["action"] in RELEASED and own["fit_id"] == g.get("fit"))
        if handing:
            _finish_handoff(bid, cur, g, own)
            if own:
                _again_owed(bid, own["id"])
        return handing
    except Exception as e:
        _error(bid, "the hand-off of its released portfolio", e)
        return handing


def _sweep_gate(bid: str) -> None:
    from . import flags, menus, orchestrator
    b = db.business(bid)
    if not b or hand_on(b):
        return
    if _expire_gate_menu(bid, b):
        b = db.business(bid)
        if not b:
            return
    if not holds(b):
        return
    b = db.business(bid) or b
    g = _gate(b) or {}
    r = _get(g.get("review")) if g.get("review") else _gate_row(g.get("fit"))
    old = time.time() - float(g.get("at") or 0) > ADOPT_AFTER_S
    if not r:
        if old and not g.get("review"):
            f = db.q1("SELECT * FROM fits WHERE id=?", (g.get("fit"),))
            if f and not db.q1("SELECT 1 FROM portfolio_reviews WHERE fit_id=?", (f["id"],)):
                if not enabled() or mode() != "gate":
                    if _clear_gate(bid, g):
                        _reason_clear(bid, g)
                        orchestrator.handoff_selection(db.business(bid) or b, f, menus.get(g.get("menu")))
                        _told(bid)
                    return
                kind = g.get("kind") if g.get("kind") in WORDS["due"] else "first"
                d = {"kind": kind, "words": WORDS["due"][kind].format(parts="—"), "basis": basis(b, f)}
                _open(b, f, menus.get(g.get("menu")), d)
        return
    if r["mode"] != "gate" or r["fit_id"] != g.get("fit"):
        return
    if g.get("review") != r["id"]:
        _set_gate(bid, review=r["id"])
        g = {**g, "review": r["id"]}
    a = r["action"]
    cut = time.time() - float(_meta(r).get("act_at") or 0) > ADOPT_AFTER_S
    if a in ("superseded", "expired"):
        _clear_gate(bid, g)
        _reason_clear(bid, g)
        _end_wait(bid, g)
        return
    if a == "held" and g.get("state") != "held" and cut:
        _set_gate(bid, state="held", held_at=time.time(), notified=False, **_held_mark(bid, r, b))
        _reason(bid, WORDS["held_reason"].format(seq=_seq(r, g), summary=_summary(r, 200)))
        g = _gate(db.business(bid)) or g
    if a == "held" and g.get("state") == "held" and g.get("notified") is False:
        if not cut:
            return
        _tell_held(bid, r)
        g = _gate(db.business(bid)) or g
    if a == "held" and g.get("state") == "held" and g.get("fix_pending") and not g.get("loop"):
        b = db.business(bid) or b
        if b["status"] == "running" and flags.run_on(b) and not _busy(b) and \
                not (b.get("meta") or {}).get("upstream_retry_at"):
            since = g.get("fix_pending_at")
            since = float(since) if since is not None else float(g.get("held_at") or g.get("at") or 0) - 1
            done = _fix_run_since(bid, since, skip=(g.get("fix_run"), g.get("stalled")))
            if done:
                _set_gate(bid, fix_pending=False, fix_said=False, fix_run=done, fix_pending_at=None, fix_steer=None,
                          fix_words=None)
                _claim_meta(r["id"], fix_run=done)
            else:
                queue_fix(b, r, g.get("fix_steer"))
            _told(bid)
        return
    if a == "held" and g.get("state") == "held" and not g.get("loop") and g.get("fix_run"):
        _stall(bid, b, r, g)


def _stall(bid: str, b: dict, r: dict, g: dict) -> None:
    from . import flags, orchestrator
    fx = db.q1("SELECT created_at FROM runs WHERE id=?", (g["fix_run"],))
    if not fx:
        return
    nw = db.q1("SELECT id, status, signal, meta, started_at, ended_at FROM runs WHERE business_id=? AND kind='main' "
               "AND created_at>=? ORDER BY created_at DESC, rowid DESC LIMIT 1", (bid, float(fx["created_at"] or 0)))
    if not nw or g.get("stalled") == nw["id"] or nw["status"] not in ("done", "failed", "interrupted"):
        return
    if nw["status"] == "failed" and not _fix_ran(nw):
        return

    def free() -> dict | None:
        x = db.business(bid)
        new = db.q1("SELECT id FROM runs WHERE business_id=? AND kind='main' AND created_at>=? ORDER BY created_at "
                    "DESC, rowid DESC LIMIT 1", (bid, float(fx["created_at"] or 0)))
        ok = x and x["status"] == "running" and flags.run_on(x) and not _busy(x) and \
            not (x.get("meta") or {}).get("upstream_retry_at") and (new or {}).get("id") == nw["id"]
        return x if ok else None
    if time.time() - float(nw["ended_at"] or 0) <= STALL_AFTER_S:
        return
    b = free() or {}
    if not b:
        return
    seq = _seq(r, g)
    asked = orchestrator.run_question(bid, nw["id"]) or orchestrator.run_question(bid, g["fix_run"])
    text = WORDS["fix_stalled_question" if asked else "fix_stalled"].format(rid=r["id"], seq=seq)
    with db._write_lock:
        cur = _gate(db.business(bid)) or {}
        if cur.get("state") != "held" or cur.get("review") != r["id"] or \
                (_get(r["id"]) or {}).get("action") != "held" or not free():
            return
        _set_gate(bid, stalled=nw["id"], wait=text)
        orchestrator.set_status(bid, "needs_user", text)
        orchestrator.ask_own(bid, WORDS["stall_title"], body=WORDS["stall_body"].format(rid=r["id"], seq=seq,
                                                                                        summary=_summary(r)),
                             options=list(WORDS["loop_options"]))
        q = db.q1("SELECT id FROM tasks WHERE business_id=? AND list='question' AND status='open' AND title=? "
                  "ORDER BY id DESC LIMIT 1", (bid, WORDS["stall_title"]))
        db.notify(bid, "warn", WORDS["notify_stalled"].format(name=b["name"], seq=seq), task_id=(q or {}).get("id"))
    _told(bid)


def _expire_gate_menu(bid: str, b: dict | None) -> bool:
    from . import menus, orchestrator
    g = _gate(b) or {}
    m = menus.get(g.get("menu")) if b and g.get("menu") and g.get("state") in GATE_STATES else None
    exp = _num((m or {}).get("expires_at"))
    if not (m and b.get("stage") == "fit" and m["status"] in menus.OPEN and exp and exp <= time.time()):
        return False
    if menus.expire_due(time.time(), business_id=bid) and \
            (db.business(bid) or b)["status"] not in orchestrator.HELD and not orchestrator.main_active(bid) and \
            not orchestrator.deciding(bid):
        orchestrator._menu_gone_at_fit(db.business(bid) or b)
    return True


def _finish_handoff(bid: str, b: dict, g: dict, r: dict | None) -> None:
    from . import menus, orchestrator
    if not r or r["action"] not in RELEASED or r["fit_id"] != g.get("fit"):
        _clear_gate(bid, g)
        return
    if time.time() - float(_meta(r).get("act_at") or 0) <= ADOPT_AFTER_S:
        return
    f = db.q1("SELECT * FROM fits WHERE id=?", (r["fit_id"],))
    m = menus.get(r["menu_id"]) if r["menu_id"] else None
    by_member = r["action"] == "released_by_member"
    if by_member and _idle(r):
        try:
            with release_check(r):
                ck = checks(b, f, m) if f else None
        except Exception:
            ck = None
        why = _meta(r).get("waiting") or WORDS["verdict"]["not_reviewed"]
        if (ck or {}).get("floor") == "critical":
            if _claim(r["id"], "reviewing", ("released_by_member",), where="status='running'") and \
                    _finalize_floor(r["id"], "interrupted", WORDS["waiting_floor_critical"].format(why=why), ck=ck):
                act(r["id"])
            return
        _finalize_floor(r["id"], "interrupted", WORDS["released_waiting"].format(why=why), quiet=True, ck=ck)
        r = _get(r["id"]) or r
    if _stale(b, g) is not None:
        _clear_gate(bid, g)
        _reason_clear(bid, g)
        _end_wait(bid, g)
        _told(bid)
        return
    if by_member and b["status"] not in orchestrator.HELD:
        _release_cleanup(bid, r, g)
        b = db.business(bid) or b
    if _busy(b):
        return
    if g.get("retried"):
        _clear_gate(bid, g)
        _error(bid, f"the hand-off of review #{r['id']}'s portfolio was cut twice — the gate ends",
               RuntimeError("the business stays at P34 fit with the portfolio released"))
        return
    _set_gate(bid, state="handing_off", review=r["id"], retried=True)
    _reason_clear(bid, g)
    critical = r["verdict"] == "critical"
    orchestrator.handoff_selection(db.business(bid) or b, f or {"id": r["fit_id"]}, m,
                                   released_critical=by_member and critical, counted=by_member and _counted(r))
    _clear_gate(bid, g)
    if by_member:
        _tell_released(bid, r["id"], (db.business(bid) or b)["name"], _seq(r, g), critical)
    _told(bid)



def expired_words(b: dict, m: dict | None) -> str | None:
    try:
        if not b or not m or not m.get("id"):
            return None
        bid = b["id"]
        cur = db.business(bid) or b
        g = _gate(cur)
        if g and g.get("menu") == m["id"] and g.get("state") in GATE_STATES:
            _end(cur, g, "expired", "")
        elif not db.q1("SELECT 1 FROM portfolio_reviews WHERE business_id=? AND menu_id=? AND mode='gate' AND "
                       "action IN ('held','reviewing','expired') LIMIT 1", (bid, m["id"])):
            return None
        return WORDS["expired_held"].format(seq=m.get("seq", "?"))
    except Exception as e:
        _error((b or {}).get("id"), "the words of a held menu's expiry", e)
        return None


def first_menu_question(b: dict, m: dict | None, n: int) -> tuple[str, str, str, list] | None:
    try:
        if not b or not m or not m.get("id"):
            return None
        r = db.q1("SELECT * FROM portfolio_reviews WHERE business_id=? AND menu_id=? AND mode='gate' ORDER BY id DESC "
                  "LIMIT 1", (b["id"], m["id"]))
        if not r or r.get("verdict") != "critical":
            return None
        held = db.q1("SELECT COUNT(*) AS n FROM (SELECT id FROM menus WHERE business_id=? AND (status='expired' OR id=?) "
                     "ORDER BY seq DESC LIMIT ?) x WHERE (SELECT verdict FROM portfolio_reviews p WHERE p.menu_id=x.id "
                     "AND p.mode='gate' ORDER BY p.id DESC LIMIT 1)='critical'", (b["id"], m["id"], max(1, int(n))))
        held = max(1, int((held or {}).get("n") or 0))
        report = r["file"] if r.get("file") else f"/api/portfolio-review/{r['id']}"
        body = WORDS["first_held_body"].format(held=held, n=n, rid=r["id"], seq=_seq(r, {"seq": m.get("seq")}),
                                               report=report, summary=_summary(r))
        return (WORDS["first_held_why"].format(held=held, n=n), WORDS["first_held_title"], body,
                list(WORDS["first_held_options"]))
    except Exception as e:
        _error((b or {}).get("id"), "the held first menu's question", e)
        return None


def first_menu_steer(b: dict | None, steer: str | None) -> str | None:
    try:
        if not b:
            return steer
        from . import answer_router, codex_runner, flags
        r = db.q1("SELECT * FROM portfolio_reviews WHERE business_id=? AND mode='gate' ORDER BY id DESC LIMIT 1",
                  (b["id"],))
        if not r or r.get("verdict") != "critical":
            return steer
        cur = db.business(b["id"]) or b
        hist = (cur.get("meta") or {}).get("stage_history") or []
        entry = float((hist[-1] or {}).get("at") or 0) if hist and cur.get("stage") == "assemble" else None
        meta = _meta(r)
        if not steer:
            if meta.get("retry_owed"):
                if entry is None or abs(entry - (_num(meta.get("retry_at")) or -1.0)) > 0.01:
                    return steer
                won = codex_runner.claim(
                    "UPDATE portfolio_reviews SET meta=json_set(meta, '$.retry_owed', 0) WHERE id=? AND "
                    "json_valid(meta) AND json_extract(meta, '$.retry_owed')", (r["id"],))
            else:
                held = _num(meta.get("held_at")) or _num(r.get("started_at")) or 0.0
                won = entry is not None and not meta.get("retry_asked") and bool(db.q1(
                    "SELECT 1 FROM tasks WHERE business_id=? AND list='question' AND status='answered' AND title=? "
                    "AND updated_at>=? AND updated_at>=? AND LOWER(TRIM(COALESCE(answer,''))) NOT LIKE 'pause%' "
                    "LIMIT 1", (b["id"], WORDS["first_held_title"], held, entry))) and codex_runner.claim(
                    "UPDATE portfolio_reviews SET meta=json_set(meta, '$.retry_asked', 1) WHERE id=? AND "
                    "json_valid(meta) AND NOT COALESCE(json_extract(meta, '$.retry_asked'), 0)", (r["id"],))
            if not won:
                return steer
            lead = []
        else:
            t = db.q1("SELECT * FROM tasks WHERE business_id=? AND list='question' AND status='answered' AND title=? "
                      "ORDER BY updated_at DESC, id DESC LIMIT 1", (b["id"], WORDS["first_held_title"]))
            if not t or not answer_router.quoted_in(answer_router._norm(steer), t):
                return steer
            _claim_meta(r["id"], retry_asked=True, retry_at=entry,
                        retry_owed=cur["stage"] in flags.RUN_STAGES and not flags.run_on(cur))
            lead = [steer, ""]
        return "\n".join(lead + [WORDS["first_held_fix"].format(rid=r["id"], seq=_seq(r))]
                         + _fix_context(r, FIRST_MENU_RULES))
    except Exception as e:
        _error((b or {}).get("id"), "the held first menu's answer", e)
        return steer


def _resolve(b: dict, fit_id: Any) -> tuple[str | None, str | None]:
    from . import menus
    bid = b["id"]
    fr = db.q1("SELECT id, menu_id FROM fits WHERE id=? AND business_id=?", (str(fit_id), bid)) \
        if fit_id not in (None, "") else None
    m = menus.get(fr["menu_id"]) if fr and fr["menu_id"] else None
    cur = menus.current(bid)
    if not (m and m["business_id"] == bid):
        m = cur or menus.latest(bid)
    if fr:
        fid = fr["id"]
    elif cur:
        fid = cur.get("fit_id")
    elif m:
        last = db.q1("SELECT id FROM fits WHERE business_id=? AND menu_id=? AND status='done' ORDER BY submitted_at "
                     "DESC LIMIT 1", (bid, m["id"]))
        fid = (last or {}).get("id") or m.get("fit_id")
    else:
        fid = None
    return fid, (m or {}).get("id")


def _rows_of(b: dict, fit_id: Any) -> list[dict]:
    """The gate reviews a proposal of `fit_id` answers to: its resolved fit's, and its resolved menu's newest."""
    from . import menus, p34
    bid = b["id"]
    fid, mid = _resolve(b, fit_id)
    rows = [_gate_row(fid), _menu_row(bid, mid)]
    fr = db.q1("SELECT status, result FROM fits WHERE id=?", (fid,)) if fid else None
    top = menus.latest(bid)
    if (top and str(mid) != str(top["id"])) or not (fr and fr["status"] == "done" and p34.selection(fr)["n_selected"]):
        last = db.q1("SELECT mode, menu_id FROM portfolio_reviews WHERE business_id=? ORDER BY id DESC LIMIT 1", (bid,))
        if last and last["mode"] == "gate":
            x = _menu_row(bid, last["menu_id"])
            if x and (_unreleased(x) or (_review_mark(x) or {}).get("verdict") == "critical"):
                rows.append(x)
    rows = [r for r in rows if r]
    return list({r["id"]: r for r in rows}.values())


def proposal_refusal(b: dict, fit_id: Any) -> str | None:
    try:
        bid = b["id"]
        if holds(b):
            g = _gate(db.business(bid)) or {}
            return WORDS["propose_reviewing" if g.get("state") == "reviewing" else "propose_held"].format(
                rid=g.get("review") or "?")
        if enabled() and mode() == "gate":
            from . import menus
            cur = menus.current(bid)
            if menus.result_waits(cur):
                return WORDS["propose_waits"].format(seq=cur["seq"])
            ug = ungated(b)
            if ug and str(ug.get("menu_id")) == str(_resolve(b, fit_id)[1]) and \
                    due(db.business(bid) or b, ug) is not None:
                return WORDS["propose_ungated"].format(seq=(cur or {}).get("seq", "?"))
        for r in _rows_of(b, fit_id):
            if _unreleased(r):
                if r["verdict"] is None:
                    return WORDS["propose_reviewing"].format(rid=r["id"])
                return WORDS["propose_held" if r["action"] == "held" else "propose_critical"].format(rid=r["id"])
            if _late(r) and r["action"] not in RELEASED and not _proposed(bid, r):
                return WORDS["propose_critical"].format(rid=r["id"])
        return None
    except Exception as e:
        _error((b or {}).get("id"), "the proposal's check", e)
        return None


def _review_mark(r: dict | None) -> dict | None:
    if not r:
        return None
    if r["action"] == "released_by_member" and (r["verdict"] == "critical" or _late(r)):
        return {"id": r["id"], "verdict": "critical", "released_by": "member"}
    if _meta(r).get("late_verdict") == "critical":
        return {"id": r["id"], "verdict": "critical", "late": True}
    if r["action"] in ("released", "released_by_member") and r["verdict"] == "concerns":
        return {"id": r["id"], "verdict": "concerns"}
    return None


def trade_review(b: dict, fit_id: Any) -> dict | None:
    try:
        marks = [x for x in (_review_mark(r) for r in _rows_of(b, fit_id)) if x]
        if not marks:
            return None
        return max(marks, key=lambda x: STRICT.get(x["verdict"], 0))
    except Exception as e:
        _error((b or {}).get("id"), "the proposal's review", e)
        return None


def pay_refusal(t: dict | None) -> str | None:
    """Why no robot pays portfolio `t` (sizing.payer_refusal, autopay._risk_members): the member released it against a critical review (its meta.review — trade_review)."""
    try:
        rv = _js((t or {}).get("meta")).get("review")
        if not (isinstance(rv, dict) and rv.get("verdict") == "critical"):
            return None
        return WORDS["pay_refusal_late" if rv.get("late") else "pay_refusal"]
    except Exception:
        return None


def checklist_refusal(t: dict | None) -> str | None:
    try:
        if not pay_refusal(t):
            return None
        rv = _js((t or {}).get("meta")).get("review") or {}
        return WORDS["checklist_late" if rv.get("late") else "checklist_critical"].format(tid=(t or {}).get("id"))
    except Exception:
        return None


def execute_words(b: dict, f: dict | None) -> str:
    """Give Execute the outcome of the review and the app's check names."""
    try:
        r = _gate_row((f or {}).get("id"))
        if not r:
            return ""
        checks_seen = _js(r.get("checks"))
        codes = [c for c in checks_seen.get("failing") or [] if c in ("P1", "P3")]
        summary = ("Review the measured checks " + ", ".join(codes) + "." if codes
                   else "See the member's review report for details.")
        if r["action"] == "released_by_member" and (r["verdict"] == "critical" or _late(r)):
            lines = [WORDS["execute_member"].format(rid=r["id"], summary=summary)]
        elif _late(r):
            lines = [WORDS["execute_late"].format(rid=r["id"], summary=summary)]
        elif r["action"] in ("released", "released_by_member") and r["verdict"] == "concerns":
            lines = [WORDS["execute_concerns"].format(rid=r["id"], summary=summary)]
            lines.append(WORDS["execute_concerns_tail"])
        else:
            return ""
        text = "\n".join(lines)
        if len(text) > EXECUTE_WORDS_MAX:
            text = text[:EXECUTE_WORDS_MAX - 1].rstrip() + "…"
        return text + "\n"
    except Exception as e:
        _error((b or {}).get("id"), "the Execute prompt's words", e)
        return ""


def held_release_why(status: str, kind: str = "release") -> str | None:
    from . import orchestrator
    if status not in orchestrator.HELD:
        return None
    said = orchestrator._HELD_WORDS.get(status, status)
    waits = status in orchestrator.PAUSES and status != "paused"
    if kind == "card":
        return WORDS["card_release_why"]["waits" if waits else "paused"].format(status=said)
    return WORDS["release_waits" if waits else "release_paused"].format(status=said)


def held_cards(bid: str, *, settle: bool = False) -> list[dict]:
    try:
        from . import flags, menus, orchestrator
        b = db.business(bid)
        if not b:
            return []
        if not holds(b, settle=settle):
            return []
        b = db.business(bid) or b
        g = _gate(b) or {}
        r = _get(g.get("review")) if g.get("review") else _gate_row(g.get("fit"))
        m = menus.get(g.get("menu")) if g.get("menu") else None
        n, capital, forecast = _lines_capital(r or {"fit_id": g.get("fit"), "business_id": bid,
                                                    "menu_id": g.get("menu")})
        state = g.get("state")
        waiting = _meta(r).get("waiting") if r and r["status"] == "running" and r["action"] == "reviewing" else None
        done = bool(r and r["status"] != "running")
        verdict_in = ("lowered" if _lowered(r) else _judged(r)) if done and state == "reviewing" else None
        lowered_mode = mode() if state == "reviewing" and not done and not waiting and mode() != "gate" else None
        why = held_release_why(b["status"], "card") if state == "held" or waiting or verdict_in else \
            WORDS["card_release_why"]["reviewing"]
        if why and verdict_in and verdict_in != "critical":
            why = WORDS["card_release_why"]["passed"].format(status=orchestrator._HELD_WORDS.get(b["status"],
                                                                                                 b["status"]))
        if why is None and _instrument_stop(b):
            why = WORDS["card_release_why"]["instrument"]
        if why is None and verdict_in:
            why = WORDS["card_release_why"]["acting"].format(verdict=WORDS["verdict"].get(
                "critical" if verdict_in == "lowered" else verdict_in, verdict_in))
        rid = (r or {}).get("id") or g.get("review")
        found = _findings(r, n=10 ** 6) if done else []
        asked = state == "held" and bool(_fix_park(b, rid, g))
        return [{"review": rid, "state": state, "menu_seq": _seq(r, g), "fit_id": g.get("fit"), "lines": n,
                 "waiting": WORDS["card_waiting"].format(why=waiting) if waiting else None, "verdict_in": verdict_in,
                 "lowered_mode": lowered_mode,
                 "capital": capital, "forecast": forecast, "summary": _summary(r) if done else "",
                 "findings": [{k: x[k] for k in ("area", "severity", "checks", "evidence", "fix")}
                              for x in found[:FINDINGS_SHOWN]],
                 "findings_total": len(found),
                 "report": f"/api/portfolio-review/{rid}" if rid else None,
                 "expires_at": (m or {}).get("expires_at"), "fix_run": g.get("fix_run"), "loop": bool(g.get("loop")),
                 "kind": g.get("kind"), "due_words": _meta(r).get("due_words") if r else None,
                 "can_release": why is None, "release_why": why,
                 "waits": waits(b), "stalled": bool(g.get("stalled")),
                 "asked": asked,
                 "member_waits": state == "held" and bool(g.get("fix_pending")) and b["status"] == "needs_user" and
                 not asked and not waits(b),
                 "run_off": bool(g.get("fix_pending") or g.get("fix_run")) and b["stage"] in flags.RUN_STAGES and
                 not flags.run_on(b)}]
    except Exception as e:
        _error(bid, "the held card", e)
        return []



_RELEASE_CHECK = threading.local()


@contextlib.contextmanager
def release_check(row: dict | None):
    """The checks() run inside it are a release's (checks' `row`, without changing how checks is called): P6 never scans a kept request — the member's click, the sweep's tick."""
    prev = getattr(_RELEASE_CHECK, "row", None)
    _RELEASE_CHECK.row = row
    try:
        yield
    finally:
        _RELEASE_CHECK.row = prev


def checks(b: dict, f: dict, m: dict | None, *, row: dict | None = None) -> dict:
    """P1–P6 and the floor: {p1, p2, p3, p4, p5, p6, failing [check ids], floor}."""
    from . import p34
    row = row if row is not None else getattr(_RELEASE_CHECK, "row", None)
    sel = p34.selection(f, limit=None)
    stored = _js(row.get("checks")) if row else {}
    if row is None:
        _resolve_quotes(b, f, sel, m)
    out: dict[str, Any] = {"n_selected": sel["n_selected"], "forecast": _num(sel["predicted_profit_sum"]),
                           "model": sel.get("model")}
    try:
        out["capital"] = (stored["capital"] if "capital" in stored else
                          portfolio_capital(b, f, m, selected=sel.get("selected")))
    except Exception:
        out["capital"] = None
    for k, fn in (("p1", lambda: stored.get("p1") or p1(b, m, sel)), ("p2", lambda: p2(f, m)),
                  ("p3", lambda: p3(b, out.get("p1"), sel, out["capital"])),
                  ("p4", lambda: p4(b)), ("p5", lambda: p5(b, f, sel)),
                  ("p6", lambda: p6(b, f, m, sel) if row is None else
                   p6(b, f, m, sel, scan=False, stored=_js(row.get("checks")).get("p6")))):
        try:
            out[k] = fn()
        except Exception as e:
            out[k] = {"error": f"{type(e).__name__}: {e}"[:300]}
    failing = []
    if (out.get("p1") or {}).get("critical"):
        failing.append("P1")
    out["failing"] = failing
    concerns = bool((out.get("p3") or {}).get("below_minimum") or (out.get("p3") or {}).get("over")) or bool((out.get("p1") or {}).get("over")) \
        or bool((out.get("p4") or {}).get("warnings")) or bool((out.get("p6") or {}).get("concern"))
    out["floor"] = "critical" if failing else "concerns" if concerns else "ok"
    return out


def portfolio_capital(b: dict | None, f: dict | None, m: dict | None, *, selected=None) -> float | None:
    """All selected costs."""
    if selected is None:
        res = (f or {}).get("result")
        if not res:
            return None
        rows = _js(res).get("menu") or []
        selected = [x for x in rows if isinstance(x, dict) and (_num(x.get("qty")) or 0) > 0]
        if _js(_js(f.get("request")).get("sent")).get("part") == "menu":
            selected = [dict(x, _exact_quote_only=True) for x in selected]
    fr = None
    try:
        fr = _offers(b, m) if b and m else None
    except Exception:
        fr = None
    cmin = fr is not None and len(fr) and "cmin" in fr.columns
    total = 0.0
    for x in selected:
        k = str(x.get("key"))
        c = _line_amount(x, fr.loc[k] if cmin and k in fr.index else None, "unit_cost", "c")
        if c is None:
            return None
        total += float(_num(x.get("qty")) or 0.0) * c
    return round(total, 2)


def _menu_quotes(b: dict, f: dict, m: dict | None, sent: dict, wanted: set) -> dict:
    """Read the selected tiers from this submission's frozen offers."""
    from . import menu_items
    import pyarrow.parquet as pq
    if (not m or m.get("business_id") != b["id"] or m.get("id") != f.get("menu_id")
            or (m.get("fit_id") and m["fit_id"] != f["id"])):
        return {}
    content = menu_items._content(m)
    if (not content.get("file") or not menu_items._mine(m, content) or not sent.get("quote_source")
            or sent["quote_source"] != content.get("source_sig") or sent.get("current_rows") != content.get("rows")):
        return {}

    def read(path, fh):
        pf = pq.ParquetFile(fh, pre_buffer=False)
        money = [c for c in ("unit_cost", "unit_price", "unit_fee") if c in sent.get("quote_columns", [])]
        cols = ["key", "qty", *money]
        if pf.metadata.num_rows != content["rows"] or not set(cols) <= set(pf.schema_arrow.names):
            return {}
        found = {}
        for part in pf.iter_batches(columns=cols, batch_size=P6_BATCH):
            _collect_quotes(part.to_pandas(), money, wanted, found)
        return found

    found, _ = menu_items.read_kept(b, m, content, read)
    return found or {}


def _collect_quotes(frame, money, wanted, found):
    for x in frame.to_dict("records"):
        k = (str(x["key"]), _num(x["qty"]))
        if k in wanted:
            values = {c: _num(x[c]) for c in money}
            found[k] = values if found.get(k, values) == values else None


def _resolve_quotes(b: dict, f: dict, sel: dict, m: dict | None = None) -> None:
    """Resolve missing prices from the selected quantity in the fit's immutable task menu."""
    from . import p34_request
    rows = sel.get("selected") or []
    wanted = {(str(x.get("key")), _num(x.get("qty"))) for x in rows
              if any(_num(x.get(c)) is None for c in ("unit_price", "unit_cost", "unit_fee"))}
    if not wanted or not f.get("id"):
        return
    try:
        import pyarrow.parquet as pq
        sent = _js(_js(f.get("request")).get("sent"))
        if sent.get("part") == "menu":
            for x in rows:
                x["_exact_quote_only"] = True
            found = _menu_quotes(b, f, m, sent, wanted)
        else:
            req = p34_request.for_fit(b["id"], f["id"])
            if not req or req.get("via") != "fit" or not req.get("kept"):
                return
            folder = p34_request.kept(b["id"], req["rid"])
            if folder is None:
                return
            pf = pq.ParquetFile(folder / "menus.parquet", pre_buffer=False)
            names = set(pf.schema_arrow.names)
            cols = ["key", "qty", "T", "menu"]
            if not names.issuperset(cols):
                return
            money = [c for c in ("unit_cost", "unit_price", "unit_fee") if c in names]
            found = {}
            t = pf.schema.names.index("T")
            for i in reversed(range(pf.num_row_groups)):
                st = pf.metadata.row_group(i).column(t).statistics
                if st and st.has_min_max and _num(st.max) is not None and _num(st.max) < 0:
                    continue
                for part in pf.iter_batches(row_groups=[i], columns=cols + money, batch_size=P6_BATCH):
                    frame = part.to_pandas()
                    task = frame[(frame["T"] == 0) & (frame["menu"] == 0)]
                    _collect_quotes(task, money, wanted, found)
        for x in rows:
            values = found.get((str(x.get("key")), _num(x.get("qty")))) or {}
            for c, v in values.items():
                if _num(x.get(c)) is None:
                    x[c] = v
    except Exception as e:
        sel["quote_error"] = f"{type(e).__name__}: {e}"[:200]


def _line_amount(row, offer, field: str, prefix: str) -> float | None:
    """Never splice the cheapest cost and dearest price from different quantity options."""
    value = _num(row.get(field))
    if value is not None or offer is None or row.get("_exact_quote_only"):
        return value
    lo, hi = _num(offer.get(prefix + "min")), _num(offer.get(prefix + "max"))
    return lo if lo == hi else None


def _offers(b: dict, m: dict | None) -> Any:
    if not m:
        return None
    from . import menu_items
    t = (menu_items._source(b, m) or {}).get("table")
    return t.get("frame") if t else None


def _ceiling_words(p: dict) -> str:
    missing = p.get("missing", 0)
    return (f"Positive ceilings on measured lines total {_money(p.get('ceiling_sum'))}. "
            f"{missing} line{'s' if missing != 1 else ''} unmeasured.")


def p1(b: dict, m: dict | None, sel: dict) -> dict:
    """P1 compares the selected option to its gross ask less cost and mandatory fees."""
    from . import profile
    ask = profile.exit_ask(b["id"])
    fr = _offers(b, m)
    if fr is not None and not len(fr):
        fr = None
    fixed = _num((ask or {}).get("asking_price"))
    lines, n_over, f_pos, f_over = [], 0, 0.0, 0.0
    missing = 0
    below_minimum = []
    for row in sel.get("selected") or []:
        k = str(row.get("key"))
        q = _num(row.get("qty")) or 0.0
        fc = _num(row.get("profit"))
        if q <= 0:
            continue
        o = fr.loc[k] if fr is not None and k in fr.index else None
        minimum = _num(o.get("qmin")) if o is not None else None
        if minimum is not None and q < minimum:
            below_minimum.append({"key": k, "qty": q, "minimum": minimum})
        if not ask:
            continue
        c = _line_amount(row, o, "unit_cost", "c")
        a = fixed or _line_amount(row, o, "unit_price", "p")
        if fc is None:
            missing += 1
            continue
        if c is None or a is None:
            missing += 1
            continue
        f_pos += max(fc, 0.0)
        fee = _num(row.get("unit_fee")) or 0.0
        ceil = q * (a - c - fee)
        over = fc > ceil + P1_SLACK * q * a + 1e-9
        ratio = fc / ceil if ceil > 0 else None
        if over:
            n_over += 1
            f_over += max(fc, 0.0)
        lines.append({"key": k, "qty": q, "unit_cost": c, "unit_fee": fee, "ask": a, "forecast": round(fc, 4),
                      "ceiling": round(ceil, 4), "ratio": round(ratio, 3) if ratio is not None else None,
                      "over": bool(over)})
    if not ask:
        return {"applies": False, "why": "no fixed resale ceiling on total profit for this route",
                **({"below_minimum": below_minimum} if below_minimum else {})}
    n = len(lines)
    share = n_over / n if n else None
    dshare = f_over / f_pos if f_pos > 0 else None
    ratios = sorted(x["ratio"] for x in lines if x["ratio"] is not None)
    lines.sort(key=lambda x: -(x["forecast"] or 0))
    return {"applies": True, "ask": "asking_price" if fixed else "unit_price", "lines": n, "missing": missing,
            "below_minimum": below_minimum, "over": n_over, "share": share, "forecast_pos": round(f_pos, 4), "forecast_over": round(f_over, 4),
            "dollar_share": dshare, "ceiling_sum": round(sum(max(0.0, x["ceiling"]) for x in lines), 4),
            "median_ratio": ratios[len(ratios) // 2] if ratios else None,
            "critical": bool(n and ((share or 0) >= P1_CRITICAL or (dshare or 0) >= P1_CRITICAL)),
            "rows": [x for i, x in enumerate(lines) if i < LINES_SHOWN or x["over"]]}


def p2(f: dict, m: dict | None) -> dict:
    res = db.jload(f.get("result"), {}) or {}
    req = db.jload(f.get("request"), {}) if isinstance(f.get("request"), str) else (f.get("request") or {})
    ctx = res.get("context") if isinstance(res.get("context"), dict) else {}
    models = {}
    for k, v in (ctx.get("models") or {}).items():
        inst = (v or {}).get("instant") if isinstance(v, dict) else None
        models[k] = {"state": (v or {}).get("state") if isinstance(v, dict) else None,
                     "instant": (inst or {}).get("kind") if isinstance(inst, dict) else None,
                     "detail": str((inst or {}).get("detail") or "")[:600] if isinstance(inst, dict) else ""}
    steps = [{k: (str(s.get(k))[:400] if k == "error" else s.get(k)) for k in ("step", "state", "model", "update",
                                                                                  "error_code", "error") if k in s}
             for s in (res.get("steps") or []) if isinstance(s, dict)]
    fp = ((m or {}).get("meta") or {}).get("fit_params") if m else None
    return {"final_reason": res.get("final_reason"), "status": res.get("status"), "steps": steps, "models": models,
            "confidence_asked": req.get("confidence_correction") if isinstance(req, dict) else None,
            "confidence_correction": res.get("confidence_correction"),
            "confidence_adjustment": res.get("confidence_adjustment"),
            "updates": res.get("updates") if isinstance(res.get("updates"), (int, float)) else None,
            "step_hold": (req or {}).get("step_hold") if isinstance(req, dict) else None,
            "calc_budget": (req or {}).get("calc_budget") if isinstance(req, dict) else None,
            "fit_params_why": str((fp or {}).get("why") or "")[:600] if isinstance(fp, dict) else ""}


LIMIT_KEYS = re.compile(r"(?i)(limit|max|cap|budget|position|per_menu|per_cycle)")


def p3(b: dict, p1r: dict | None, sel: dict, capital: float | None) -> dict:
    """P3 — the description's numeric limits (the parameters named like a limit) and the member's portfolio budget, beside this portfolio's lines and capital."""
    from . import sizing
    params = b.get("params") or {}
    limits = {k: v for k, v in params.items() if LIMIT_KEYS.search(str(k)) and isinstance(v, (int, float, str))
              and not isinstance(v, bool) and len(str(v)) <= 200}
    cap = 0.0
    for x in ((p1r or {}).get("rows") or [])[:LINES_SHOWN]:
        cap += (x["qty"] or 0) * (x["unit_cost"] or 0)
    budget = sizing.budget_of(b)
    lines = int(sel.get("n_selected") or 0)
    over = []
    if budget and capital is not None and capital > budget * 1.0001:
        over.append(f"capital {capital:,.2f} above the portfolio budget {budget:,.2f}")
    return {"limits": limits, "budget": budget, "lines": lines, "capital": capital,
            "below_minimum": (p1r or {}).get("below_minimum", []),
            "capital_shown": round(cap, 2) if (p1r or {}).get("rows") else None, "over": over}


def counted_facts(b: dict) -> tuple[dict | None, dict]:
    from . import outcome_audit as OA
    from . import profile, unsettled
    f = OA.facts(b)
    info: dict[str, Any] = {"h": None, "state": "none", "labelled": 0, "rows": 0, "until": "", "why": None}
    if not f:
        return f, info
    try:
        blk = profile.block(b["id"], b)
        h = blk.get("horizon")
        info["h"] = h
        pl = f.get("plausibility")
        if not h or not isinstance(pl, dict) or not pl.get("fixed") or pl.get("error"):
            return f, info
        if blk.get("learned"):
            late = (profile.split_totals(profile.totals(b["id"]), blk)["unsettled"] or {}).get("menus")
            info.update(state="learned", until=(profile.until_first(b["id"], blk) or
                                                unsettled.WORDS["until_one"]) if late else "")
            return f, info
        cv = profile.counted_view(pl, blk)
        if cv is None:
            st, sp = pl.get("settle"), pl.get("settled")
            failed = isinstance(st, dict) and st.get("h") == h and isinstance(sp, dict) and bool(sp.get("error"))
            info.update(state="pending", why="failed" if failed else "pending")
            return {**f, "plausibility": None}, info
        if not cv.get("settled_view"):
            return f, info
        st = pl.get("settle") if isinstance(pl.get("settle"), dict) else {}
        info.update(state="settled", labelled=int(st.get("labelled") or 0), rows=int(st.get("rows") or 0),
                    until=profile.until_first(b["id"], blk) or unsettled.WORDS["until_none"])
        return {**f, "plausibility": cv}, info
    except Exception:
        return f, info


def _split_words(info: dict) -> str:
    from . import unsettled
    st = (info or {}).get("state")
    if st == "settled":
        n, r = int(info.get("labelled") or 0), int(info.get("rows") or 0)
        until = unsettled.out_until(info.get("until"))
        return (WORDS["plaus_settled"].format(u=f"{n:,}", until=until) if n else
                WORDS["plaus_settled_rows"].format(r=f"{r:,}", until=until) if r else "")
    if st == "learned" and info.get("until"):
        return WORDS["plaus_learned"].format(until=unsettled.out_until(info["until"], 1).strip())
    return ""


def plaus_text(pl: Any, info: dict) -> str | None:
    if (info or {}).get("state") == "pending":
        return WORDS["plaus_failed" if info.get("why") == "failed" else "plaus_pending"]
    if isinstance(pl, dict):
        from . import outcome_audit as OA
        return OA.plaus_line(pl) + _split_words(info)
    return None


def _checks_clause(info: dict | None) -> str:
    """unsettled_fact's A1–A3 clause by counted_facts' split state."""
    st = (info or {}).get("state")
    return WORDS["checks_settled" if st == "settled" else "checks_pending" if st == "pending" else "checks_whole"]


def unsettled_fact(b: dict, split: dict | None = None) -> str | None:
    try:
        from . import profile
        blk = profile.block(b["id"], b)
        h = blk.get("horizon")
        if not h:
            return None
        part = profile.known(profile.audit_unsettled(b["id"]), blk)
        if part is None:
            return WORDS["unsettled_fact_pending"].format(h=h, checks=_checks_clause(split))
        if not part.get("menus"):
            return None
        from . import unsettled
        n, until = int(part.get("menus") or 0), profile.until_first(b["id"], blk)
        return WORDS["unsettled_fact_learned" if blk.get("learned") else "unsettled_fact"].format(
            h=h, menus=f"{n:,}", deals=f"{int(part.get('deals') or 0):,}",
            labelled=f"{int(part.get('labelled') or 0):,}", checks=_checks_clause(split),
            until=unsettled.out_until(until, 1).strip() if blk.get("learned") else unsettled.out_until(until, n))
    except Exception:
        return None


def _whole_tail(b: dict) -> str:
    from . import outcome_audit as OA
    return OA.whole_tail(b)[0]


def p4(b: dict) -> dict:
    """P4 gives historical context."""
    from . import outcome_audit as OA
    f, split = counted_facts(b)
    fs = OA.findings(b, f) if f else []
    raised = [{"ceiling_breach": "A1", "sale_outlier": "A2"}[x["code"]] for x in fs
              if x["code"] in ("ceiling_breach", "sale_outlier")]
    pl = (f or {}).get("plausibility")

    def whole(x: dict) -> bool:
        return x["code"] in OA.WHOLE_FINDINGS and not x.get("counted")
    tail = _whole_tail(b) if any(whole(x) for x in fs) else ""
    line = plaus_text(pl, split)
    return {"measured": bool(f), "raised": raised,
            "warnings": [x["code"] for x in fs],
            "findings": [{"code": x["code"], "serious": x["serious"],
                          "text": x["text"][:1500] + (tail if whole(x) else "")} for x in fs],
            "plausibility": line if line is not None else
            ("not measured: the exit's ask is not fixed, or no profile since the measure" if f else None),
            "a3": ((pl or {}).get("top") or {}).get("share") if isinstance(pl, dict) else None,
            **({"unsettled": split} if split.get("h") else {}),
            "failed_methods": [m["id"] for m in (f or {}).get("methods") or []
                               if (m.get("check") or {}).get("status") == "failed"]}


def p5(b: dict, f: dict, sel: dict) -> dict:
    """P5 — the selected keys earlier portfolios offered (the last REPEAT_PORTFOLIOS of this business's portfolios other than this fit's), by their status."""
    keys = {str(r.get("key")) for r in sel.get("selected") or []}
    rows = db.q("SELECT t.id, t.status, json_extract(j.value, '$.key') k FROM trades t, json_each(t.lines) j "
                "WHERE t.business_id=? AND COALESCE(t.fit_id, '')!=? AND t.id IN (SELECT id FROM trades WHERE "
                "business_id=? ORDER BY id DESC LIMIT ?) AND json_valid(t.lines)",
                (b["id"], f["id"], b["id"], REPEAT_PORTFOLIOS))
    seen: dict[str, set] = {}
    by_status: dict[str, int] = {}
    for r in rows:
        k = str(r["k"])
        if k in keys:
            seen.setdefault(k, set()).add(r["id"])
            by_status[r["status"]] = by_status.get(r["status"], 0) + 1
    return {"keys": len(keys), "repeated": len(seen), "by_status": by_status,
            "most": sorted(((k, len(v)) for k, v in seen.items()), key=lambda x: -x[1])[:10]}



class _Thin:

    def __init__(self, cap: int, width: int):
        self.cap, self.width, self.step, self.seen, self.kept = max(1, int(cap)), width, 1, 0, 0
        self.parts: list[list] = []

    def add(self, cols: list) -> None:
        n = len(cols[0])
        if not n:
            return
        first = (-self.seen) % self.step
        part = [c[first::self.step] for c in cols]
        self.seen += n
        self.parts.append(part)
        self.kept += len(part[0])
        while self.kept > self.cap:
            joined = self.arrays()
            self.parts = [[c[::2] for c in joined]]
            self.kept = len(self.parts[0][0])
            self.step *= 2

    def arrays(self) -> list:
        import numpy as np
        if not self.parts:
            return [np.zeros(0) for _ in range(self.width)]
        return [np.concatenate([p[j] for p in self.parts]) for j in range(self.width)]


def _p6_groups(md: Any, budget: int) -> list[int]:
    """The row groups of a parquet file P6 reads: all of them when its rows fit `budget`, else evenly spaced ones about that many rows' worth (the scan itself stops at `budget` rows)."""
    n = int(md.num_row_groups)
    if md.num_rows <= budget or n <= 1:
        return list(range(n))
    k = max(1, min(n, int(budget // max(1.0, md.num_rows / n))))
    if k == 1:
        return [n // 2]
    return sorted({int(round(i * (n - 1) / (k - 1))) for i in range(k)})


def _p6_floats(frame: Any, col: str) -> Any:
    import numpy as np
    import pandas as pd
    if col not in frame.columns:
        return None
    return pd.to_numeric(frame[col], errors="coerce").to_numpy(dtype="float64", na_value=np.nan)


def _p6_quant(v: Any) -> dict | None:
    import numpy as np
    v = v[np.isfinite(v)]
    if len(v) < P6_MIN_ROWS:
        return None
    q = np.quantile(v, [P6_CONCERN_Q, P6_TAIL_Q])
    return {"rows": int(len(v)), "p95": float(q[0]), "p99": float(q[1]),
            "above_p99": int(np.sum(v > q[1])), "max": float(v.max())}


def _p6_bands(cost: Any, unit: Any) -> dict | None:
    import numpy as np
    ok = np.isfinite(cost) & np.isfinite(unit)
    cost, unit = cost[ok], unit[ok]
    n = len(cost)
    if n < P6_MIN_ROWS:
        return None
    k = max(1, min(P6_BUCKETS, n // max(1, P6_BUCKET_ROWS)))
    cuts = np.unique(np.quantile(cost, [i / k for i in range(1, k)])) if k > 1 else np.zeros(0)
    counts = np.bincount(np.searchsorted(cuts, cost, side="right"), minlength=len(cuts) + 1)
    kept, run, done = [], 0, 0
    for i, cut in enumerate(cuts):
        run += int(counts[i])
        if run >= P6_BUCKET_ROWS and n - done - run >= P6_BUCKET_ROWS:
            kept.append(float(cut))
            done, run = done + run, 0
    edges = np.asarray(kept, dtype="float64")
    at = np.searchsorted(edges, cost, side="right")
    bands = []
    for i in range(len(edges) + 1):
        c, u = cost[at == i], unit[at == i]
        if not len(c):
            bands.append({"lo": None, "hi": None, "rows": 0, "p95": None, "p99": None})
            continue
        q = np.quantile(u, [P6_CONCERN_Q, P6_TAIL_Q]) if len(u) >= P6_BUCKET_ROWS else (None, None)
        bands.append({"lo": float(c.min()), "hi": float(c.max()), "rows": int(len(c)),
                      "p95": None if q[0] is None else float(q[0]), "p99": None if q[1] is None else float(q[1])})
    return {"rows": int(n), "edges": [float(x) for x in edges], "bands": bands}


def _p6_scan(fold: pathlib.Path, learned: bool) -> dict:
    import numpy as np
    import pyarrow.parquet as pq
    sent, side = pq.ParquetFile(fold / "menus.parquet", pre_buffer=False), \
        pq.ParquetFile(fold / "menus.labels.parquet", pre_buffer=False)
    ma, ms = sent.metadata, side.metadata
    if ma.num_row_groups != ms.num_row_groups or any(ma.row_group(i).num_rows != ms.row_group(i).num_rows
                                                     for i in range(ma.num_row_groups)):
        raise ValueError("the request's codes do not line up with its rows")
    have, codes = set(sent.schema_arrow.names), set(side.schema_arrow.names)
    missing = [c for c in ("unit_price", "profit") if c not in have]
    if missing:
        return {"missing": missing}
    code = "p34_open" if learned and "p34_open" in codes else "p34"
    if code not in codes or "T" not in codes:
        raise ValueError("the request's codes have no p34 or T column")
    cols = [c for c in ("qty", "unit_cost", "unit_price", "profit") if c in have]
    scols = ["T", code] + (["blank"] if "blank" in codes else [])
    thin = _Thin(P6_SAMPLE_MAX, 4)
    read, total, nan = 0, int(ma.num_rows), None
    for g in _p6_groups(ma, P6_SCAN_ROWS):
        for x, y in itertools.zip_longest(sent.iter_batches(batch_size=P6_BATCH, row_groups=[g], columns=cols),
                                          side.iter_batches(batch_size=P6_BATCH, row_groups=[g], columns=scols)):
            if x is None or y is None or x.num_rows != y.num_rows:
                raise ValueError("the request's codes do not line up with its rows")
            fx, fy = x.to_pandas(), y.to_pandas()
            n = len(fx)
            read += n
            if nan is None or len(nan) != n:
                nan = np.full(n, np.nan)
            t = _p6_floats(fy, "T")
            c = np.asarray(fy[code].to_numpy(dtype="float64", na_value=np.nan))
            keep = ~np.isnan(t) & (t != 0) & (c == 0)
            if "blank" in fy.columns:
                keep &= np.asarray(fy["blank"].to_numpy(dtype="float64", na_value=np.nan)) == 0
            profit = _p6_floats(fx, "profit")
            keep &= np.isfinite(profit)
            if keep.any():
                parts = [_p6_floats(fx, k) for k in ("unit_price", "unit_cost", "qty")]
                thin.add([(nan if p is None else p)[keep] for p in parts] + [profit[keep]])
            if read >= P6_SCAN_ROWS:
                break
        if read >= P6_SCAN_ROWS:
            break
    price, cost, qty, profit = thin.arrays()
    with np.errstate(divide="ignore", invalid="ignore"):
        ratio = np.where(np.isfinite(cost) & (cost > 0), price / cost, np.nan)
        unit = np.where(np.isfinite(qty) & (qty > 0), profit / qty, np.nan)
    return {"rows": int(thin.seen), "sampled": int(len(price)), "learned": code == "p34_open", "read": int(read),
            "of": total, "partial": read < total, "ratio": _p6_quant(ratio), "price": _p6_quant(price),
            "profit": _p6_bands(cost, unit)}


_P6_REFS: dict[tuple, dict] = {}
_P6_LOCK = threading.Lock()


def p6_reference(b: dict, f: dict, *, scan: bool = True) -> dict:
    from . import p34_confirm, p34_request
    w = WORDS["p6"]
    req = p34_request.for_fit(b["id"], f["id"]) if f.get("id") else None
    fold = p34_request.kept(b["id"], req["rid"]) if req and req.get("rid") else None
    if fold is None:
        return {"why": w["no_request"]}
    learned = bool(p34_confirm.request_learned(b, req["rid"]))
    st = (fold / "menus.parquet").stat()
    key = (b["id"], req["rid"], learned, st.st_mtime_ns, st.st_size)
    with _P6_LOCK:
        hit = _P6_REFS.get(key)
    if hit is None and not scan:
        return {"why": w["not_remeasured"]}
    if hit is None:
        hit = _p6_scan(fold, learned)
        with _P6_LOCK:
            _P6_REFS[key] = hit
            while len(_P6_REFS) > P6_CACHE:
                _P6_REFS.pop(next(iter(_P6_REFS)))
    ref = {**hit, "rid": req["rid"], "via": req.get("via")}
    if hit.get("missing"):
        return {**ref, "why": w["no_columns"].format(cols=" or ".join(hit["missing"]))}
    if hit["rows"] < P6_MIN_ROWS:
        return {**ref, "why": w["few"].format(n=f"{hit['rows']:,}", min=P6_MIN_ROWS,
                                              which=w["which"]["learned" if hit["learned"] else "settled"])}
    return ref


def _p6_band(bands: dict | None, cost: float | None) -> dict | None:
    """The cost band of a line costing `cost` (below the reference's cheapest: the first; above its dearest: the last) — None without a cost, a band reference, or a band with its quantiles."""
    import bisect
    if not bands or cost is None:
        return None
    bs = bands.get("bands") or []
    i = bisect.bisect_right(bands.get("edges") or [], cost)
    band = bs[i] if 0 <= i < len(bs) else None
    return band if band and band.get("p99") is not None else None


def p6(b: dict, f: dict, m: dict | None, sel: dict, *, scan: bool = True, stored: Any = None) -> dict:
    """Report the selection's price, price/cost and profit per unit against the fit's labelled reference."""
    w = WORDS["p6"]
    if not scan and isinstance(stored, dict) and stored:
        return {**stored, "reused": True}

    def unmeasured(why: str, ref: dict | None = None) -> dict:
        out: dict[str, Any] = {"applies": False, "why": w["not_measured"].format(why=why)}
        if ref and ref.get("rid"):
            out["reference"] = {k: ref.get(k) for k in ("rid", "via", "rows", "learned") if k in ref}
        return out
    try:
        ref = p6_reference(b, f, scan=scan)
    except Exception as e:
        return unmeasured(w["unreadable"].format(err=f"{type(e).__name__}: {e}"[:200]))
    if ref.get("why"):
        return unmeasured(ref["why"], ref)
    try:
        return _p6_judge(b, m, sel, ref)
    except Exception as e:
        return unmeasured(w["unreadable"].format(err=f"{type(e).__name__}: {e}"[:200]), ref)


def _p6_judge(b: dict, m: dict | None, sel: dict, ref: dict) -> dict:
    """p6's arithmetic over a measured reference."""
    w = WORDS["p6"]
    try:
        fr = _offers(b, m)
    except Exception:
        fr = None
    if fr is not None and not len(fr):
        fr = None

    measures = ("ratio", "price", "profit")
    by = {k: {"p95": 0, "p99": 0} for k in measures}
    measured = {k: {"lines": 0, "forecast": 0.0} for k in measures}
    unmeasured_dollars = 0.0
    outside_cost = 0
    rows: list[dict] = []
    lines = missing = n95 = n99 = 0
    f_pos = f_over = f_95 = 0.0
    for row in sel.get("selected") or []:
        q = _num(row.get("qty")) or 0.0
        if q <= 0:
            continue
        k = str(row.get("key"))
        o = fr.loc[k] if fr is not None and k in fr.index else None
        price = _line_amount(row, o, "unit_price", "p")
        cost = _line_amount(row, o, "unit_cost", "c")
        fc = _num(row.get("profit"))
        pos = max(fc or 0.0, 0.0)
        f_pos += pos
        band = _p6_band(ref.get("profit"), cost)
        if band and (cost < band["lo"] or cost > band["hi"]):
            outside_cost += 1
        vals = {"ratio": price / cost if price is not None and cost is not None and cost > 0 else None,
                "price": price, "profit": fc / q if fc is not None else None}
        refs = {"ratio": ref.get("ratio"), "price": ref.get("price"), "profit": band}
        judged = [x for x in measures if vals[x] is not None and refs[x]]
        for x in judged:
            measured[x]["lines"] += 1
            measured[x]["forecast"] += pos
        if not judged:
            unmeasured_dollars += pos
            missing += 1
            continue
        lines += 1
        a95 = [x for x in judged if vals[x] > refs[x]["p95"] + 1e-12]
        a99 = [x for x in judged if vals[x] > refs[x]["p99"] + 1e-12]
        for x in a95:
            by[x]["p95"] += 1
        for x in a99:
            by[x]["p99"] += 1
        if a95:
            n95 += 1
            f_95 += pos
        if a99:
            n99 += 1
            f_over += pos
        if a95:
            rows.append({"key": k, "qty": q, "price": price, "cost": cost,
                         "ratio": round(vals["ratio"], 4) if vals["ratio"] is not None else None,
                         "unit": round(vals["profit"], 4) if vals["profit"] is not None else None,
                         "forecast": round(fc, 4) if fc is not None else None,
                         "band": [band["lo"], band["hi"]] if band else None,
                         "q99": band["p99"] if band else None, "above95": a95, "above99": a99})
    if not lines:
        return {"applies": False, "why": w["not_measured"].format(why=w["no_lines"]),
                "reference": {k: ref.get(k) for k in ("rid", "via", "rows", "learned")}}
    total = lines + missing
    f_meas = f_pos - unmeasured_dollars
    share, share95 = n99 / lines, n95 / lines
    dshare = f_over / f_meas if f_meas > 0 else None
    dshare95 = f_95 / f_meas if f_meas > 0 else None
    coverage = lines / total
    dcoverage = f_meas / f_pos if f_pos > 0 else None
    rows.sort(key=lambda x: (not x["above99"], -(x["forecast"] or 0.0)))
    prof = ref.get("profit") or None
    return {"applies": True, "rid": ref.get("rid"), "via": ref.get("via"), "learned": bool(ref.get("learned")),
            "reference": {"rows": ref.get("rows"), "sampled": ref.get("sampled"), "read": ref.get("read"),
                          "of": ref.get("of"), "partial": bool(ref.get("partial")), "ratio": ref.get("ratio"),
                          "price": ref.get("price"),
                          "profit": {"rows": prof["rows"], "bands": prof["bands"]} if prof else None},
            "total": total, "measured": measured, "outside_cost": outside_cost,
            "coverage": coverage, "dollar_coverage": dcoverage,
            "unknown_forecast": unmeasured_dollars, "forecast_all": round(f_pos, 4),
            "share_lower": n99 / total, "share_upper": (n99 + missing) / total,
            "dollar_share_lower": f_over / f_pos if f_pos > 0 else None,
            "dollar_share_upper": (f_over + unmeasured_dollars) / f_pos if f_pos > 0 else None,
            "lines": lines, "missing": missing, "above_p95": n95, "above_p99": n99, "share": share,
            "forecast_pos": round(f_meas, 4), "forecast_over": round(f_over, 4), "dollar_share": dshare,
            "share95": share95, "forecast_over95": round(f_95, 4), "dollar_share95": dshare95, "by_measure": by,
            "concern": share95 >= P6_CONCERN_SHARE or (dshare95 or 0.0) >= P6_CONCERN_SHARE,
            "critical": False,
            "rows": rows[:P6_ROWS_SHOWN]}


def p6_text(p: dict | None) -> str:
    """Describe the measured exposure and any limits on coverage."""
    w = WORDS["p6"]
    p = p or {}
    if not p.get("applies"):
        return str(p.get("why") or w["not_measured"].format(why=p.get("error") or "—"))
    rows = int((p.get("reference") or {}).get("rows") or 0)
    text = w["line"].format(n99=p["above_p99"], lines=p["lines"], share=_pct(p.get("share")),
                            dshare=_pct(p.get("dollar_share")), rows=f"{rows:,}", n95=p["above_p95"],
                            which=w["which"]["learned" if p.get("learned") else "settled"])
    if p.get("missing"):
        text += (f" {p['missing']} of the {p.get('total', p['lines'] + p['missing'])} lines could not be measured "
                 f"({_money(p.get('unknown_forecast'))} of forecast): the shares are of the measured lines.")
        if p.get("share_lower") is not None and p.get("share_upper") is not None:
            text += (f" Counted inside the history they would be {_pct(p['share_lower'])} of all lines, counted "
                     f"outside {_pct(p['share_upper'])}.")
    if p.get("outside_cost"):
        text += f" {p['outside_cost']} lines use the nearest cost band outside its measured costs."
    ref = p.get("reference") or {}
    if ref.get("sampled") and (ref.get("partial") or ref["sampled"] < rows):
        text += f" Sampled {ref['sampled']:,} rows after reading {ref.get('read'):,} of {ref.get('of'):,}."
    if p.get("above_p99"):
        text += " " + w["unsupported"]
        for metric in ("price", "ratio"):
            hist = ref.get(metric) or {}
            if (p.get("by_measure") or {}).get(metric, {}).get("p99") and "above_p99" in hist:
                text += (f" For {metric}, {hist['above_p99']:,} of {hist['rows']:,} reference observations "
                         f"exceed p99. Maximum {hist['max']:g}.")
    elif not p.get("above_p95"):
        text += " " + w["inside"]
    return text


def p6_reference_lines(p: dict | None) -> list[str]:
    """Each measure's reference quantiles and how many lines are above them (the dossier, the report)."""
    w = WORDS["p6"]
    p = p or {}
    ref, by = p.get("reference") or {}, p.get("by_measure") or {}
    out = []
    for k in ("ratio", "price"):
        r = ref.get(k)
        out.append(w["ref"].format(measure=w["measures"][k], p95=_money(r["p95"]), p99=_money(r["p99"]),
                                   n=f"{r['rows']:,}", a95=(by.get(k) or {}).get("p95", 0),
                                   a99=(by.get(k) or {}).get("p99", 0)) if r else
                   w["ref_none"].format(measure=w["measures"][k], min=P6_MIN_ROWS))
    pr = ref.get("profit")
    q99 = [x["p99"] for x in (pr or {}).get("bands") or [] if x.get("p99") is not None]
    bp = by.get("profit") or {}
    out.append(w["ref_profit"].format(measure=w["measures"]["profit"], k=len(q99), n=f"{pr['rows']:,}",
                                      lo=_money(min(q99)), hi=_money(max(q99)), a95=bp.get("p95", 0),
                                      a99=bp.get("p99", 0)) if q99 else
               w["ref_none"].format(measure=w["measures"]["profit"], min=P6_MIN_ROWS))
    return out


def p6_examples(p: dict | None, n: int = P6_EXAMPLES) -> list[str]:
    w = WORDS["p6"]
    p = p or {}
    ref = p.get("reference") or {}
    r99 = (ref.get("ratio") or {}).get("p99")
    p99 = (ref.get("price") or {}).get("p99")
    out = []
    for x in [x for x in p.get("rows") or [] if x.get("above99")][:n]:
        band = x.get("band") or [None, None]
        out.append(w["example"].format(key=x["key"], price=_money(x.get("price")), p99=_money(p99),
                                       cost=_money(x.get("cost")), ratio=_money(x.get("ratio")), r99=_money(r99),
                                       unit=_money(x.get("unit")), q99=_money(x.get("q99")), lo=_money(band[0]),
                                       hi=_money(band[1])))
    return out



def dossier_md(b: dict, f: dict, m: dict | None, ck: dict) -> str:
    """What the model reads: the business, this fit, the selection against its ceilings, the labels, the last portfolios, the constraints and the earlier review's findings — at most DOSSIER_MAX characters."""
    from . import cost_structure, instrument
    from . import outcome_audit as OA
    parts: list[str] = []
    seq = (m or {}).get("seq", "?")
    parts.append(f"# Portfolio review dossier — “{b['name']}”, Menu #{seq}, fit {f['id']}\n")
    parts.append("## 1. The business\n")
    parts.append(f"Market: {b.get('market_id')} · stage {b.get('stage')} · status {b.get('status')}\n")
    desc = str(b.get("description") or "").strip()
    if desc:
        parts.append("Description (as the member and the robot wrote it):\n\n" + _quote(desc[:DESCRIPTION_MAX]) + "\n")
    params = {k: v for k, v in (b.get("params") or {}).items() if not _secretish(k)}
    parts.append("Parameters: " + json.dumps(params, default=str)[:3000] + "\n")
    try:
        row = instrument.current(b["id"])
    except Exception:
        row = None
    if row:
        pol = row.get("exit_policy") or {}
        parts.append(f"Instrument: route `{row.get('route')}` · family {row.get('family')} · H {row.get('h_days')} days"
                     f" · params {json.dumps(row.get('params') or {}, default=str)[:800]}"
                     + (f" · exit policy {json.dumps(pol, default=str)[:1200]}" if pol else " · no exit policy") + "\n")
    try:
        cs = cost_structure.current(b["id"])
    except Exception:
        cs = None
    for x in ((cs or {}).get("rows") or [])[:12]:
        if isinstance(x, dict):
            parts.append(f"- Cost: {str(x.get('component'))[:120]} — {str(x.get('value'))[:500]}\n")
    p2r = ck.get("p2") or {}
    parts.append("\n## 2. This fit (P2)\n")
    parts.append(f"Selected {ck.get('n_selected')} lines, P34's forecast {_money(ck.get('forecast'))} in all · final "
                 f"reason {p2r.get('final_reason')} · confidence asked {p2r.get('confidence_asked')}, applied "
                 f"{p2r.get('confidence_correction')} (adjustment {p2r.get('confidence_adjustment')})\n")
    for s in p2r.get("steps") or []:
        parts.append(f"- Step {s.get('step')} {s.get('model')}: {s.get('state')}"
                     + (f" — {s.get('error_code')}: {s.get('error')}" if s.get("error_code") else "") + "\n")
    for k, v in (p2r.get("models") or {}).items():
        if v.get("instant") or v.get("detail"):
            parts.append(f"- Model {k}: {v.get('state')}, instant answer {v.get('instant')}"
                         + (f" — {v['detail']}" if v.get("detail") else "") + "\n")
    if p2r.get("fit_params_why"):
        parts.append(f"- Why the robot sent it so: {p2r['fit_params_why']}\n")
    p1r = ck.get("p1") or {}
    parts.append("\n## 3. The selection against the exit's own ask (P1)\n")
    if p1r.get("applies"):
        verdict = "FAILS" if p1r.get("critical") else ("passes" if p1r["lines"] else "is unmeasured")
        parts.append(f"{p1r['over']} of {p1r['lines']} measured lines forecast more than qty × (ask − unit_cost − unit_fee) by over "
                     f"{P1_SLACK:.0%} of qty × ask ({_pct(p1r.get('share'))} of the lines, {_pct(p1r.get('dollar_share'))} of the "
                     f"measured forecast dollars). {_ceiling_words(p1r)} "
                     f"median forecast/ceiling {p1r.get('median_ratio')}. P1 {verdict}"
                     f" (critical at {P1_CRITICAL:.0%}).\n\n")
        parts.append("| key | qty | unit_cost | ask | forecast | ceiling | forecast/ceiling |\n|---|---|---|---|---|---|---|\n")
        for x in (p1r.get("rows") or [])[:LINES_SHOWN]:
            parts.append(f"| {x['key']} | {_tn(x['qty'])} | {_money(x['unit_cost'])} | {_money(x['ask'])} | "
                         f"{_money(x['forecast'])} | {_money(x['ceiling'])} | {x['ratio'] if x['ratio'] is not None else '—'} |\n")
    else:
        parts.append(f"Not checked: {p1r.get('why') or p1r.get('error')}\n")
    if "p6" in ck:
        p6r = ck.get("p6") or {}
        w6 = WORDS["p6"]
        parts.append("\n## 3b. The selection against the labelled history P34 learned from (P6)\n")
        parts.append(p6_text(p6r) + "\n")
        if p6r.get("applies"):
            for x in p6_reference_lines(p6r):
                parts.append(f"- {x}\n")
            said = "concern" if p6r.get("concern") else "ok"
            parts.append(w6["verdict"][said].format(concern=_pct(P6_CONCERN_SHARE))
                         + ". Tail exposure is advisory at every level.\n")
            if p6r.get("rows"):
                parts.append("\n| key | unit_price | unit_cost | price ÷ cost | forecast/unit | p99 at its cost | "
                             "forecast | above p99 |\n|---|---|---|---|---|---|---|---|\n")
                for x in p6r["rows"]:
                    parts.append(f"| {x['key']} | {_money(x.get('price'))} | {_money(x.get('cost'))} | "
                                 f"{_money(x.get('ratio'))} | {_money(x.get('unit'))} | {_money(x.get('q99'))} | "
                                 f"{_money(x.get('forecast'))} | {', '.join(x.get('above99') or []) or '—'} |\n")
    parts.append("\n## 4. The labels (the outcome audit — P4)\n")
    try:
        cf, split = counted_facts(b)
        tail = _split_words(split)
        lines = OA.fact_lines(b, cf)
        if split.get("state") == "pending":
            at = next((i + 1 for i, (k, _) in enumerate(lines) if k == OA.WORDS_UI["fact_only"]), len(lines))
            lines.insert(at, (OA.WORDS_UI["fact_plaus"], plaus_text(None, split)))
        said = unsettled_fact(b, split)
        lines = [(k, v) for k, v in lines if k != OA.WORDS_UI["fact_unsettled"]]
        for k, v in lines:
            parts.append(f"- {k}: {v}{tail if k == OA.WORDS_UI['fact_plaus'] else ''}\n")
        if said:
            parts.append(f"- {WORDS['fact_unsettled']}: {said}\n")
    except Exception as e:
        parts.append(f"- (the audit's facts could not be read: {type(e).__name__})\n")
    p4r = ck.get("p4") or {}
    for x in p4r.get("findings") or []:
        parts.append(f"- Finding [{x['code']}{', serious' if x['serious'] else ''}]: {x['text']}\n")
    if not p4r.get("findings"):
        parts.append("- Findings: none\n")
    parts.append("\n## 5. The last portfolios (P5)\n")
    for t in db.q("SELECT id, status, capital, expected_profit, realized_pnl, created_at, "
                  "CASE WHEN json_valid(lines) THEN json_array_length(lines) END n FROM trades WHERE business_id=? "
                  "ORDER BY id DESC LIMIT ?", (b["id"], HISTORY_PORTFOLIOS)):
        parts.append(f"- Portfolio #{t['id']} ({_day(t['created_at'])}): {t['status']}, {t['n']} lines, capital "
                     f"{_money(t['capital'])}, forecast {_money(t['expected_profit'])}, realised "
                     f"{_money(t['realized_pnl'])}\n")
    p5r = ck.get("p5") or {}
    parts.append(f"- This selection's keys in earlier portfolios: {p5r.get('repeated')} of {p5r.get('keys')} "
                 f"(by the earlier portfolio's status: {p5r.get('by_status')})\n")
    p3r = ck.get("p3") or {}
    parts.append("\n## 6. Constraints (P3 — verify minimum quantities separately from discretionary sizing)\n")
    parts.append(f"Limits in the parameters: {json.dumps(p3r.get('limits') or {}, default=str)[:1500]} · portfolio "
                 f"budget {_money(p3r.get('budget'))} · full capital {_money(ck.get('capital'))}"
                 f" · {'; '.join(p3r.get('over') or []) or ('capital unknown' if ck.get('capital') is None else 'nothing over')}\n")
    if p3r.get("below_minimum"):
        parts.append(_floor_evidence(ck, "P3") + "\n")
    parts.append(f"\n## 7. The app's checks\nFailing: {', '.join(ck.get('failing') or []) or 'none'} · the app's floor: "
                 f"{ck.get('floor')}\n")
    try:
        prev = db.q1("SELECT id, verdict FROM portfolio_reviews WHERE business_id=? AND status='done' AND "
                     "fit_id!=? ORDER BY id DESC LIMIT 1", (b["id"], f["id"]))
        if prev:
            parts.append(f"\n## 8. The previous review (#{prev['id']}: {prev['verdict']})\n"
                         "Re-evaluate this selection using its own evidence. No previous remedy carries over.\n")
    except Exception as e:
        parts.append(f"- (the previous review could not be read: {type(e).__name__})\n")
    text = "".join(parts)
    return text[:DOSSIER_MAX]



INSTRUCTIONS = """You review ONE portfolio that P34 (a prediction engine) selected for a business, before it is \
traded. The business app measured the facts in the dossier. Decide whether the portfolio's expected profit is \
POSSIBLE under the business's own terms, and whether the data P34 learned from has defects.

Rules:
- Judge impossibilities and data defects only: a forecast above what a line can earn at its own exit ask, labels \
above that ask, implausible sales, a selection that breaks the business's own hard limits, P34's deeper steps never \
answering. NEVER judge by averages or win rates: a market whose average deal loses money is normal, and a few big \
winners are how such businesses earn.
- Name the app's check ids each finding rests on (A1 labels above the ask, A2 implausible sales, A3 profit \
concentration, P1 forecasts above the ceiling, P2 P34's steps, P3 constraints, P4 the outcome audit, P5 repeats, P6 \
lines outside the labelled history P34 learned from) and quote the dossier's numbers.
- P6 measures tail exposure. P4 reports historical warnings that can include rows excluded from this fit. \
Treat both as advisory. Investigate without imposing a target mix.
- A hypothetical buy leaves the archive intact. A later disappearance of the same or equivalent listing on a \
working source can itself evidence a resale at the then-active ask up to the last reliable price. No owner \
trace, second listing or calibrated probability is required. Allow eligible sales as independent openings.
- A reconstructed allocation stays speculated. A proposal that expired unplaced has no realized result. Never \
require our fills, a share of observed labels, a loss quota, or removal of repeats without a specific conflict.
- Label POLICY — the write-off rule, the horizon, the liquidation rule — is the member's decision: raise it as a \
note in the area "approach", never as a fix.
- Reserve "critical" for the app's failing P1 or a measured breach on a specific selected line. \
Give the exact key and quantity for a line. Use the app's tolerance. Use "concerns" for other risks.
- Say what you could not check.
- The fix names exactly what the business's robot changes (a file, a rule, a table), and the acceptance is a \
condition the app can measure again.

Write at most 600 words of Markdown for the member and the robot, then end with exactly one fenced block:

```hcb-portfolio-review
{"verdict": "ok | concerns | critical",
 "summary": "three sentences",
 "findings": [{"id": "F1", "key": "affected line if applicable", "qty": "its quantity if applicable", "area": "outcomes | menu | selection | constraints | approach",
               "severity": "critical | concern | note", "checks": ["A1", "P1"],
               "evidence": "numbers from the dossier", "fix": "what exactly the robot changes",
               "acceptance": "a measurable condition"}],
 "commentary_for_robot": "the rework instruction, at most 3,000 characters",
 "note_for_member": "one paragraph"}
```"""


def _ask_model(b: dict, dossier: str, *, timeout: float, stop: Any = None) -> dict:
    """One llm.responses call: {model, effort, text, usage {in, cached, out}}."""
    from . import llm, robot_models
    from .websearch import _parse_ds
    model = str(setting("portfolio_review_model") or "") or robot_models.small_model()
    effort = robot_models.effort_for(model, str(setting("portfolio_review_effort") or "xhigh"))
    body: dict[str, Any] = {"model": model, "instructions": INSTRUCTIONS, "input": dossier,
                            "max_output_tokens": MAX_OUTPUT_TOKENS}
    if effort:
        body["reasoning"] = {"effort": effort}
    data = llm.responses(body, source=SOURCE, business_id=b["id"], timeout=min(float(timeout), float(DEADLINE_MAX_S)),
                         stop=stop)
    _q, _o, text = _parse_ds(data)
    u = data.get("usage") or {}
    return {"model": model, "effort": effort, "text": text or "",
            "usage": {"in": int(u.get("input_tokens") or 0),
                      "cached": int((u.get("input_tokens_details") or {}).get("cached_tokens") or 0),
                      "out": int(u.get("output_tokens") or 0)}}


_BLOCK = re.compile(r"```\s*" + re.escape(FENCE) + r"\s*\n(.*?)\n\s*```", re.S)


def validate(text: str, ck: dict, dossier: str) -> tuple[str | None, dict, str]:
    """Bind each critical finding to a measurement on this fit."""
    mm = _BLOCK.findall(text or "")
    if not mm:
        return None, {}, WORDS["no_block"]
    try:
        ans = json.loads(mm[-1])
    except ValueError as e:
        return None, {}, WORDS["bad_json"].format(err=str(e)[:200])
    if not isinstance(ans, dict):
        return None, {}, WORDS["bad_json"].format(err="not an object")
    ans["findings"] = [{**x, "checks": _checks_of(x.get("checks"))} for x in _findings_of(ans)]
    v = str(ans.get("verdict") or "").strip().lower()
    if v not in VERDICTS:
        return None, ans, WORDS["bad_verdict"].format(v=ans.get("verdict"))
    supported = False
    for x in ans["findings"]:
        if str(x.get("severity") or "").lower() != "critical":
            continue
        grounded = _grounded(x, ck)
        if grounded:
            x["checks"] = grounded
            supported = True
        else:
            x["severity"] = "concern"
    if v == "critical" and not supported:
        ans["verdict"] = "concerns"
        return "concerns", ans, WORDS["unsupported"]
    return v, ans, ""


def _grounded(finding: dict, ck: dict) -> list[str]:
    """Only a measured failure can support a critical verdict."""
    key = finding.get("key")
    if not key:
        allowed = {"P1"}.intersection(ck.get("failing") or [])
    else:
        qty = _num(finding.get("qty"))

        def matches(line):
            return line.get("key") == key and (qty is None or _num(line.get("qty")) == qty)

        allowed = set()
        if any(r.get("over") and matches(r) for r in (ck.get("p1") or {}).get("rows") or []):
            allowed.add("P1")
        if any(matches(r) for r in (ck.get("p3") or {}).get("below_minimum") or []):
            allowed.add("P3")
    return [c.upper() for c in _checks_of(finding.get("checks")) if c.upper() in allowed]


def stricter(a: str | None, b: str | None) -> str:
    a, b = a or "ok", b or "ok"
    return a if STRICT.get(a, 0) >= STRICT.get(b, 0) else b


def _refusal_words(e: Exception) -> str:
    from . import llm
    if isinstance(e, llm.Paced):
        return f"the robot allowance's pace held the call: {e}"[:400]
    if isinstance(e, llm.PlanRequired):
        return "the account's plan does not cover the review model"
    if isinstance(e, llm.BudgetExhausted):
        return f"the budget is used up: {e}"[:400]
    return f"{type(e).__name__}: {e}"[:400]


def spent_today(bid: str) -> float:
    r = db.q1("SELECT COALESCE(SUM(cost_usd), 0) s FROM usage WHERE source=? AND business_id=? AND ts>=?",
              (SOURCE, bid, time.time() - 86400))
    return float((r or {}).get("s") or 0)


def _cost_since(bid: str, since: float) -> float:
    r = db.q1("SELECT COALESCE(SUM(cost_usd), 0) s FROM usage WHERE source=? AND business_id=? AND ts>=?",
              (SOURCE, bid, since - 1))
    return float((r or {}).get("s") or 0)



def report(b: dict, m: dict | None, r: dict, ck: dict, final: str, floor: str, model_v: str | None, why: str,
           model_md: str, model: str, effort: str, usage: dict, cost: float, now: float, *,
           said: tuple[str, dict] | None = None) -> str:
    seq = (m or {}).get("seq", "?")
    p1r = ck.get("p1") or {}
    lines = [f"# Portfolio review — “{b['name']}”, Menu #{seq}",
             "",
             f"Written by the app {_utc(now)} (review #{r['id']}, fit {r['fit_id']}, {r['mode']} mode — "
             + ("nothing was held" if r["mode"] == "check" else "the gate") + ").",
             "",
             f"- **Verdict: {WORDS['verdict'][final]}** — the app's floor {WORDS['verdict'][floor]}, the model "
             + (WORDS["verdict"][model_v] if model_v else f"not reviewed ({why})")
             + (f" ({why})" if model_v and why else "") + ".",
             (f"- In `gate` mode: {WORDS['would']['held' if final == 'critical' else 'released']}."
              if r["mode"] != "gate" else
              f"- The gate ({_meta(r).get('due_words') or 'due'}): "
              + (_gate_words("report_gate", said) if said else
                 WORDS['report_gate']['held' if final == 'critical' else 'released'])),
             f"- Failing checks: {', '.join(ck.get('failing') or []) or 'none'}.",
             f"- P1: " + (f"{p1r['over']} of {p1r['lines']} measured lines above qty × (ask − cost − fees), "
                          f"{_pct(p1r.get('dollar_share'))} of measured forecast dollars. {_ceiling_words(p1r)}"
                          if p1r.get("applies") else f"not checked — {p1r.get('why') or p1r.get('error')}."),
             "- " + WORDS["p6"]["report"].format(name=WORDS["p6"]["name"], text=p6_text(ck.get("p6")))
             + (" " + WORDS["p6"]["examples"].format(examples="; ".join(p6_examples(ck.get("p6"))))
                if p6_examples(ck.get("p6")) else ""),
             f"- Labels: {(ck.get('p4') or {}).get('plausibility') or '—'}.",
             f"- Model {model or '—'}" + (f" at {effort}" if effort else "") + f" · tokens in "
             f"{int(usage.get('in') or 0):,} ({int(usage.get('cached') or 0):,} cached), out "
             f"{int(usage.get('out') or 0):,} · cost {cost:.4f} · {_dur(now - r['started_at'])}.",
             ""]
    if model_md.strip():
        lines += ["## The model's review", "", model_md.strip()[:REPORT_MAX], ""]
    return "\n".join(lines)


def _write(b: dict, m: dict | None, r: dict, text: str) -> str | None:
    try:
        folder = pathlib.Path(b["folder"])
        d = folder / REVIEWS_DIR
        d.mkdir(parents=True, exist_ok=True)
        stamp = dt.datetime.fromtimestamp(r["started_at"], dt.timezone.utc).strftime("%Y%m%dT%H%M%SZ")
        name = f"portfolio-{stamp}-menu{(m or {}).get('seq', 'x')}.md"
        p = d / name
        if p.is_symlink():
            return None
        p.write_text(text)
        return f"{REVIEWS_DIR}/{name}"
    except OSError:
        return None



def view(limit: int = 20) -> dict:
    rows = db.q("SELECT r.id, r.business_id, b.name business_name, r.menu_seq, r.fit_id, r.mode, r.status, r.verdict, "
                "r.floor, r.model_verdict, r.why, r.would, r.action, r.model, r.effort, r.cost, r.tokens_in, "
                "r.tokens_out, "
                "r.started_at, r.ended_at, r.file, "
                "CASE WHEN json_valid(r.meta) THEN json_extract(r.meta, '$.late_verdict') END late_verdict, "
                "CASE WHEN json_valid(r.meta) THEN json_extract(r.meta, '$.lowered') END lowered, "
                "CASE WHEN json_valid(r.meta) THEN json_extract(r.meta, '$.held_at') END held_at "
                "FROM portfolio_reviews r LEFT JOIN businesses b ON b.id=r.business_id "
                "ORDER BY r.id DESC LIMIT ?", (int(limit),))
    for x in rows:
        x["seconds"] = round(x["ended_at"] - x["started_at"], 1) if x.get("ended_at") else None
    day = db.q1("SELECT COUNT(*) n, COALESCE(SUM(cost), 0) c, "
                "SUM(CASE WHEN would='held' AND mode!='gate' THEN 1 ELSE 0 END) held, "
                "SUM(CASE WHEN mode='gate' AND json_valid(meta) AND json_extract(meta, '$.held_at') IS NOT NULL "
                "THEN 1 ELSE 0 END) holding "
                "FROM portfolio_reviews WHERE started_at>=?", (time.time() - 86400,))
    cad, held = [], []
    try:
        for x in db.q("SELECT DISTINCT r.business_id, b.name FROM portfolio_reviews r JOIN businesses b ON "
                      "b.id=r.business_id WHERE r.mode='gate' AND b.status!='archived' ORDER BY b.name LIMIT 100"):
            cad.append({"business_id": x["business_id"], "business_name": x["name"], **cadence(x["business_id"])})
            for c in held_cards(x["business_id"]):
                held.append({"business_id": x["business_id"], "business_name": x["name"], **c})
    except Exception as e:
        events.emit("error", f"the portfolio review's gate could not be read: {type(e).__name__}: {e}"[:300])
    return {"settings": {k: setting(k) for k in DEFAULTS}, "modes": list(MODES), "efforts": list(EFFORTS),
            "effective_mode": mode() if enabled() else "off",
            "daily_range": list(DAILY_RANGE), "reviews": rows, "cadence": cad, "held": held,
            "words": {"modes": WORDS["modes"]},
            "today": {"reviews": int(day["n"] or 0), "cost": round(float(day["c"] or 0), 4),
                      "would_hold": int(day["held"] or 0), "held": int(day["holding"] or 0)}}


@router.get("/api/portfolio-review")
def page():
    return view()


@router.get("/api/portfolio-review/{rid}")
def one(rid: int):
    r = db.q1("SELECT * FROM portfolio_reviews WHERE id=?", (int(rid),))
    if not r:
        raise HTTPException(404, "no such portfolio review")
    for k in ("checks", "answer", "meta"):
        r[k] = db.jload(r[k], {})
    return r


@router.post("/api/portfolio-review/settings")
def settings(body: dict = Body(...), request: Request = None):
    from . import caller
    new = {k: setting(k) for k in DEFAULTS}
    body = dict(body)
    lower = body.pop("lower_gate", None) is True
    for k in body:
        if k not in DEFAULTS:
            raise HTTPException(422, f"unknown setting {k}")
    if "portfolio_review" in body and body["portfolio_review"] not in MODES:
        raise HTTPException(422, WORDS["mode_unknown"])
    if "portfolio_review_effort" in body and body["portfolio_review_effort"] not in EFFORTS:
        raise HTTPException(422, "portfolio_review_effort: " + ", ".join(EFFORTS))
    if "portfolio_review_model" in body:
        v = str(body["portfolio_review_model"] or "").strip()
        if v and not re.fullmatch(r"[A-Za-z0-9._:/\-\[\]]{1,80}", v):
            raise HTTPException(422, "portfolio_review_model: letters, digits and . _ - : / [ ] only")
        body = {**body, "portfolio_review_model": v}
    if "portfolio_review_daily_credits" in body:
        try:
            v = float(body["portfolio_review_daily_credits"])
            if isinstance(body["portfolio_review_daily_credits"], bool) or not math.isfinite(v) \
                    or not DAILY_RANGE[0] <= v <= DAILY_RANGE[1]:
                raise ValueError
        except (TypeError, ValueError):
            raise HTTPException(422, "portfolio_review_daily_credits: between %g and %g credits" % DAILY_RANGE)
        body = {**body, "portfolio_review_daily_credits": round(v, 2)}
    who = caller.label(request)
    if not caller.is_member(who):
        gated = str(new.get("portfolio_review") or "") == "gate"
        for k, v in body.items():
            if gated and k in ("portfolio_review", "portfolio_review_daily_credits") and v != new[k]:
                raise HTTPException(403, WORDS["settings_gate_agent"].format(who=who))
            stricter_ok = (k == "portfolio_review" and v == "off") or \
                (k == "portfolio_review_daily_credits" and float(v) <= float(new[k])) or v == new[k]
            if not stricter_ok:
                raise HTTPException(403, WORDS["settings_agent"].format(who=who))
    elif str(new.get("portfolio_review") or "") == "gate" and body.get("portfolio_review") not in (None, "gate") \
            and not lower:
        raise HTTPException(409, WORDS["stale_page"])
    new.update(body)
    with db._write_lock:
        if str(setting("portfolio_review") or "") == "gate" and body.get("portfolio_review") not in (None, "gate"):
            db.set_setting(LOWERED_AT, time.time())
        for k in body:
            db.set_setting(k, new[k])
    events.state(None, "portfolio_review")
    if "portfolio_review" in body:
        for x in db.q("SELECT DISTINCT business_id FROM portfolio_reviews WHERE mode='gate' AND action IN "
                      "('reviewing','held')"):
            _told(x["business_id"])
    return view()


class _Refused(Exception):

    def __init__(self, words: str, holds: bool):
        super().__init__(words)
        self.words, self.holds = words, holds


def _release_refusal(r: dict | None, b: dict | None = None) -> _Refused:
    r = r or {}
    a = r.get("action") or ""
    if a == "superseded":
        return _Refused(WORDS["release_superseded"], False)
    if a == "expired":
        return _Refused(WORDS["release_expired"], False)
    if a == "reviewing":
        if r.get("status") == "running":
            return _Refused(WORDS["release_reviewing"], True)
        from . import orchestrator
        v = "lowered" if _lowered(r) else _judged(r)
        why = held_release_why(b["status"]) if b else None
        stop = why is None and bool(b) and _instrument_stop(b)
        if v != "critical":
            now = WORDS["release_passed_now"]["status"].format(status=orchestrator._HELD_WORDS.get(
                b["status"], b["status"])) if why else WORDS["release_passed_now"]["instrument"] if stop else \
                WORDS["release_passed_now"]["acting"] if b else ""
            return _Refused(WORDS["release_passed"][v] + now, True)
        if stop:
            why = WORDS["release_instrument"]
        return _Refused(why or WORDS["release_acting"].format(verdict=WORDS["verdict"][v]), True)
    if a == "held" and b and holds(b, settle=False) and (_gate(db.business(b["id"]) or b) or {}).get("review") == \
            r.get("id"):
        return _Refused(WORDS["release_held_now"], True)
    if _late(r) and a == "released_unreviewed":
        return _Refused(WORDS["release_not_held"]["late"], False)
    return _Refused(WORDS["release_not_held"].get(a, WORDS["release_not_held"][""]), False)


@router.post("/api/portfolio-review/{rid}/release")
def release(rid: int, request: Request = None, body: dict | None = Body(default=None)):
    try:
        return _release(rid, request, body if isinstance(body, dict) else {})
    except _Refused as e:
        return JSONResponse({"detail": e.words, "holds": e.holds}, status_code=409)


def _release(rid: int, request: Request | None, body: dict) -> dict:
    from . import caller, codex_runner, menus, orchestrator
    who = caller.label(request)
    if not caller.is_member(who):
        raise HTTPException(403, WORDS["release_agent"].format(who=who))
    r = _get(rid)
    if not r or r["mode"] != "gate":
        raise HTTPException(404, "no such portfolio review")
    bid = r["business_id"]
    b = db.business(bid)
    if not b:
        raise HTTPException(404, "no such business")
    expect = body.get("expect") if body.get("expect") in ("held", "waiting") else None
    held = holds(b)
    r = _get(rid) or r
    b = db.business(bid) or b
    g = _gate(b) or {}
    waiting = _meta(r).get("waiting") if r["action"] == "reviewing" and r["status"] == "running" else None
    if (r["action"] != "held" and not waiting) or not held or g.get("review") != r["id"]:
        raise _release_refusal(r, b)
    if expect == "waiting" and not waiting:
        raise _Refused(WORDS["release_judged_since" if r.get("model_verdict") == "critical" else
                             "release_floor_critical"], True)
    if expect == "held" and waiting:
        raise _Refused(WORDS["release_waiting_since"], True)
    if b["status"] in orchestrator.HELD:
        raise _Refused(held_release_why(b["status"]), True)
    if _instrument_stop(b):
        raise _Refused(WORDS["release_instrument"], True)
    f = db.q1("SELECT * FROM fits WHERE id=?", (r["fit_id"],)) or {"id": r["fit_id"]}
    m = menus.get(r["menu_id"]) if r["menu_id"] else None
    if waiting:
        try:
            with release_check(r):
                ck = checks(b, f, m)
        except Exception:
            ck = None
        if ck and ck.get("floor") == "critical":
            if not _finalize_floor(r["id"], "interrupted", WORDS["waiting_floor_critical"].format(why=waiting),
                                   ck=ck, only_waiting=True):
                raise _release_refusal(_get(rid), db.business(bid) or b)
            try:
                act(r["id"])
            except Exception as e:
                _error(bid, f"the hold of review #{r['id']}", e)
            raise _Refused(WORDS["release_floor_critical"], True)
        if not _claim(r["id"], "released_by_member", ("reviewing",), where="status='running' AND json_valid(meta) "
                      "AND json_extract(meta, '$.waiting') IS NOT NULL", released_by=who, released_at=time.time()):
            raise _release_refusal(_get(rid), db.business(bid) or b)
        _finalize_floor(r["id"], "interrupted", WORDS["released_waiting"].format(why=waiting), quiet=True, ck=ck)
        r = _get(rid) or r
    elif not _claim(r["id"], "released_by_member", ("held",), released_by=who, released_at=time.time()):
        raise _release_refusal(_get(rid), db.business(bid) or b)
    cur = db.business(bid) or b
    g = _gate(cur) or g
    stale = _stale(cur, g)
    if stale:
        _claim(r["id"], stale[0], ("released_by_member",), released_by=None, released_at=None)
        _end(cur, g, *stale)
        raise _release_refusal(_get(rid), db.business(bid) or cur)
    critical = r["verdict"] == "critical"
    _set_gate(bid, state="handing_off", review=r["id"])
    _reason_clear(bid, g)
    cur = db.business(bid) or b
    _release_cleanup(bid, r, g)
    seq = _seq(r, g)
    events.emit("supervisor", (WORDS["released_by_event"].format(rid=r["id"], who=who, seq=seq) if critical or
                               not waiting else
                               WORDS["released_by_waiting_event"].format(rid=r["id"], who=who, seq=seq, why=waiting)),
                business_id=bid, data={"portfolio_review": r["id"], "action": "released_by_member",
                                       "verdict": r["verdict"], "waiting": waiting})
    orchestrator.handoff_selection(db.business(bid) or cur, f, m, released_critical=critical, counted=_counted(r))
    _clear_gate(bid, g)
    for _ in range(2):
        run = orchestrator.main_active(bid)
        if not run or run.get("stage") == "execute":
            break
        codex_runner.stop(run["id"], WORDS["fix_stopped"])
        orchestrator.start_stage(db.business(bid))
    _tell_released(bid, r["id"], cur["name"], seq, critical or not waiting)
    words = WORDS["release_words" if critical or not waiting else "release_words_waiting"].format(seq=seq)
    _told(bid)
    return {"ok": True, "words": words}


def _tell_released(bid: str, rid: Any, name: str, seq: Any, critical: bool) -> None:
    if _meta(_get(rid)).get("release_told"):
        return
    if critical:
        db.notify(bid, "warn", WORDS["notify_released"].format(name=name, seq=seq))
    else:
        db.notify(bid, "info", WORDS["notify_released_waiting"].format(name=name, seq=seq))
    _claim_meta(rid, release_told=True)


def _release_cleanup(bid: str, r: dict, g: dict) -> None:
    """What Release anyway ends of the hold it decided — the release's own steps before its hand-off, and the sweep's for a release a restart or an error cut after its claim (_finish_handoff): idempotent."""
    from . import codex_runner, orchestrator
    cur = db.business(bid) or {}
    also = bool(g.get("loop")) or cur.get("status_reason") == orchestrator.reason_words(WORDS["loop_reason"])
    _end_fix_park(bid, r, g)
    _lift_wait(bid, g, also=also)
    _dismiss_loop(bid)
    _dismiss_fix_questions(bid, r, g)
    for _ in range(3):
        runs = orchestrator.active_runs(bid, ("main",))
        if not runs:
            break
        for x in runs:
            codex_runner.stop(x["id"], WORDS["fix_stopped"])


def _dismiss_fix_questions(bid: str, r: dict, g: dict) -> None:
    try:
        from . import codex_runner
        held = _num(g.get("held_at")) or _num(_meta(r).get("held_at"))
        if not held:
            return
        since = held - 1
        ids = [t["task_id"] for t in db.q(
            "SELECT t.id AS task_id, x.id, x.title, x.meta, x.created_at FROM tasks t JOIN runs x ON x.id=t.run_id "
            "WHERE t.business_id=? AND t.list='question' AND t.status='open' AND t.created_at>=? AND x.kind='main'",
            (bid, since))
            if _fix_line(bid, t, r["id"], since)]
        if ids and codex_runner.claim(
                f"UPDATE tasks SET status='dismissed', answer=COALESCE(answer, ?), updated_at=? WHERE status='open' "
                f"AND id IN ({','.join('?' for _ in ids)})", (WORDS["fix_question_released"], time.time(), *ids)):
            events.state(bid, "tasks")
    except Exception as e:
        _error(bid, "putting away the fix robot's questions", e)


def _end_fix_park(bid: str, r: dict, g: dict) -> None:
    try:
        from . import codex_runner, orchestrator, runtimes
        cur = db.business(bid)
        last = _fix_park(cur, r["id"], g)
        if not last:
            return
        meta = _js(last.get("meta"))
        if (last.get("runtime") or "") not in runtimes.SENIOR and (
                meta.get("agent_problem") or meta.get("plan_error") or
                (last.get("status") == "failed" and not last.get("started_at"))):
            return
        stop = _stop_words(cur)
        if stop:
            orchestrator.set_status(bid, "needs_user", stop)
        else:
            orchestrator.set_status(bid, "running")
        local = tuple(orchestrator.LOCAL_QUESTION_CATEGORIES)
        marks = ",".join("?" for _ in local)
        if codex_runner.claim(
                "UPDATE tasks SET status='dismissed', answer=COALESCE(answer, ?), updated_at=? WHERE business_id=? AND "
                "list='question' AND status='open' AND (run_id=? OR (created_by='supervisor' AND created_at>=? AND "
                f"COALESCE(ref,'')='' AND COALESCE(category,'') NOT IN ({marks})))",
                (WORDS["fix_question_released"], time.time(), bid, last["id"], float(last.get("created_at") or 0),
                 *local)):
            events.state(bid, "tasks")
    except Exception as e:
        _error(bid, "ending the fix robot's wait for the member", e)



def _num(v: Any) -> float | None:
    try:
        f = float(v)
    except (TypeError, ValueError):
        return None
    return f if math.isfinite(f) else None


def _int(v: Any) -> int | None:
    try:
        return int(v)
    except (TypeError, ValueError):
        return None


def _money(v: Any) -> str:
    x = _num(v)
    return "—" if x is None else f"{x:,.2f}"


def _tn(v: Any) -> str:
    x = _num(v)
    return "—" if x is None else (str(int(x)) if x.is_integer() else f"{x:g}")


def _pct(v: Any) -> str:
    x = _num(v)
    return "—" if x is None else f"{100 * x:.0f}%"


def _dur(s: float) -> str:
    s = max(0.0, float(s))
    return f"{s:.0f} s" if s < 120 else f"{s / 60:.1f} min"


def _utc(ts: float) -> str:
    return dt.datetime.fromtimestamp(ts, dt.timezone.utc).strftime("%Y-%m-%d %H:%M UTC")


def _day(ts: Any) -> str:
    x = _num(ts)
    return dt.datetime.fromtimestamp(x, dt.timezone.utc).strftime("%Y-%m-%d %H:%M") if x else "—"


def _quote(s: str) -> str:
    return "\n".join("> " + ln for ln in s.splitlines())


_SECRETISH = re.compile(r"(?i)(key|token|secret|pass|oauth|vault|cookie|session)")


def _secretish(k: Any) -> bool:
    return bool(_SECRETISH.search(str(k)))
